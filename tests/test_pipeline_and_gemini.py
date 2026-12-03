"""Unit tests for the 4-step pipeline, Gemini disabled behavior, retries, and locking."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import BackgroundTasks
from PIL import Image

from app.config import Settings
from app.db.repository import InMemoryAnalysisRepository
from app.errors import BadRequestError, ConflictError, NotFoundError
from app.schemas.analysis import (
    AnalysisResultPayload,
    CreateAnalysisRequest,
    NextStep,
    Observation,
    RepairEstimate,
    VehicleInfo,
)
from app.services.ai_analyzer import GeminiAIAnalyzer
from app.services.pipeline import AnalysisService
from app.services.storage import InMemoryStorageService


class _FakeUploadFile:
    def __init__(self, data: bytes) -> None:
        self._buf = BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._buf.read(size if size > 0 else 4096)


def _sample_jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=(180, 60, 60)).save(buf, format="JPEG")
    return buf.getvalue()


def _sample_payload() -> AnalysisResultPayload:
    return AnalysisResultPayload(
        vehicle=VehicleInfo(year=2018, make="Toyota", model="Camry"),
        observations=[
            Observation(
                area="front bumper",
                issue="visible cracking and surface damage",
                confidence="medium",
            )
        ],
        recommended_next_steps=[
            NextStep(
                priority="high",
                action="Have the front bumper and nearby mounting points inspected.",
                reason="Hidden mounting damage cannot be confirmed visually.",
            )
        ],
        repair_estimate=RepairEstimate(
            currency="USD",
            low=450,
            high=900,
            estimate_type="rough_range",
            assumptions=["Assumes repair or replacement of visible bumper components."],
        ),
        limitations=["Only damage visible in the submitted photos and video can be assessed."],
    )


class _FakeGeminiClient:
    def __init__(self, payload: AnalysisResultPayload) -> None:
        self._payload = payload
        self.calls: list[dict] = []

        class _Models:
            def __init__(self, outer: _FakeGeminiClient) -> None:
                self._outer = outer

            def generate_content(self, **kwargs):
                self._outer.calls.append(kwargs)
                return SimpleNamespace(parsed=self._outer._payload, text=None)

        self.models = _Models(self)


class PipelineAndGeminiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.repo = InMemoryAnalysisRepository()
        self.storage = InMemoryStorageService()
        self.settings = Settings(app_env="test", gemini_enabled=False)

    def _service(self, ai: GeminiAIAnalyzer) -> AnalysisService:
        return AnalysisService(
            settings=self.settings,
            repo=self.repo,
            storage=self.storage,
            ai_analyzer=ai,
        )

    async def test_disabled_gemini_marks_failed_and_allows_retry_when_enabled(self) -> None:
        disabled_ai = GeminiAIAnalyzer(enabled=False, api_key=None)
        service = self._service(disabled_ai)

        # 1. Create analysis
        created = await service.create_analysis(
            CreateAnalysisRequest(
                vehicle_year=2018,
                vehicle_make="Toyota",
                vehicle_model="Camry",
                user_description="Front bumper scuff",
            ),
            user_id="user_1",
        )
        aid = created.analysisId
        self.assertEqual(created.status, "created")

        # Cannot process before uploading media
        with self.assertRaises(BadRequestError):
            await service.start_processing(aid, BackgroundTasks(), user_id="user_1")

        # 2. Upload multiple photos
        up1 = await service.upload_media(aid, _FakeUploadFile(_sample_jpeg()), user_id="user_1")
        up2 = await service.upload_media(aid, _FakeUploadFile(_sample_jpeg()), user_id="user_1")
        self.assertEqual(up1.status, "uploading")
        self.assertEqual(up1.media_count, 1)
        self.assertEqual(up2.media_count, 2)

        # Ownership enforcement
        with self.assertRaises(NotFoundError):
            await service.get_results(aid, user_id="other_user")

        # 3. Stop uploads & start processing
        bg = BackgroundTasks()
        proc = await service.start_processing(aid, bg, user_id="user_1")
        self.assertEqual(proc.status, "processing")

        # Further uploads are locked (409 Conflict)
        with self.assertRaises(ConflictError):
            await service.upload_media(aid, _FakeUploadFile(_sample_jpeg()), user_id="user_1")

        # While processing, GET /results reports processing
        mid = await service.get_results(aid, user_id="user_1")
        self.assertEqual(mid.status, "processing")

        # Run background job with Gemini disabled -> marks failed cleanly
        await service.run_processing_job(aid)
        failed = await service.get_results(aid, user_id="user_1")
        self.assertEqual(failed.status, "failed")
        self.assertIn("GEMINI_ENABLED=false", failed.error or "")

        # 4. Now enable Gemini with fake client and retry via /process without re-uploading
        fake_client = _FakeGeminiClient(_sample_payload())
        enabled_ai = GeminiAIAnalyzer(
            enabled=True, api_key="test-key", model="gemini-2.5-flash", client=fake_client
        )
        enabled_service = self._service(enabled_ai)

        retry_proc = await enabled_service.start_processing(aid, BackgroundTasks(), user_id="user_1")
        self.assertEqual(retry_proc.status, "processing")

        if importlib.util.find_spec("google.genai") is not None:
            await enabled_service.run_processing_job(aid)
        else:
            fake_types = types.SimpleNamespace(
                Part=types.SimpleNamespace(
                    from_bytes=lambda *, data, mime_type: {"data": data, "mime_type": mime_type}
                ),
                GenerateContentConfig=lambda **kwargs: kwargs,
            )
            fake_genai = types.SimpleNamespace(types=fake_types)
            fake_google = types.SimpleNamespace(genai=fake_genai)
            with patch.dict(
                sys.modules,
                {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types},
            ):
                await enabled_service.run_processing_job(aid)
        done = await enabled_service.get_results(aid, user_id="user_1")
        self.assertEqual(done.status, "done")
        self.assertEqual(done.vehicle.make, "Toyota")
        self.assertEqual(done.repair_estimate.low, 450)
        self.assertEqual(len(fake_client.calls), 1)

        # Calling /process again when already done returns 409 Conflict
        with self.assertRaises(ConflictError):
            await enabled_service.start_processing(aid, BackgroundTasks(), user_id="user_1")
