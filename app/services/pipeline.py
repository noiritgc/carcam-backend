"""Orchestration service for the 4-step CarCam analysis lifecycle."""

from __future__ import annotations

import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks

from app.config import Settings
from app.db.repository import AnalysisRepository
from app.services.ai_analyzer import AIAnalysisError, AIAnalyzer, GeminiDisabledError
from app.services.media import (
    extract_video_frames,
    prepare_photo_for_ai,
    stream_upload_to_temp,
    validate_media_file,
)
from app.services.storage import StorageError, StorageService
from app.schemas.analysis import (
    AnalysisResultsResponse,
    CreateAnalysisRequest,
    CreateAnalysisResponse,
    ProcessAnalysisResponse,
    UploadMediaResponse,
)

logger = logging.getLogger("carcam.pipeline")


class AnalysisService:
    """Coordinates analysis creation, media ingestion, async processing, and results retrieval."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: AnalysisRepository,
        storage: StorageService,
        ai_analyzer: AIAnalyzer,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._storage = storage
        self._ai = ai_analyzer

    async def create_analysis(
        self, payload: CreateAnalysisRequest | None, *, user_id: str | None
    ) -> CreateAnalysisResponse:
        req = payload or CreateAnalysisRequest()
        record = await self._repo.create_analysis(
            user_id=user_id,
            vehicle_year=req.vehicle_year,
            vehicle_make=req.vehicle_make,
            vehicle_model=req.vehicle_model,
            user_description=req.user_description,
        )
        aid = record.analysis_id
        return CreateAnalysisResponse(
            analysisId=aid,
            status="created",
            media_upload_url=f"/v1/analysis/{aid}/media",
            process_url=f"/v1/analysis/{aid}/process",
            results_url=f"/v1/analysis/{aid}/results",
        )

    async def upload_media(
        self, analysis_id: str, upload_file: Any, *, user_id: str | None
    ) -> UploadMediaResponse:
        # Verify existence, ownership, and pre-process state before reading large stream.
        record = await self._repo.get_analysis(analysis_id, user_id=user_id)
        if record.status not in ("created", "uploading"):
            from app.errors import ConflictError

            raise ConflictError(
                f"Uploads are locked because analysis is '{record.status}'."
            )

        hard_limit = max(
            self._settings.max_photo_size_bytes,
            self._settings.max_video_size_bytes,
        )
        media_id = f"med_{uuid.uuid4().hex[:12]}"

        with tempfile.TemporaryDirectory(prefix="carcam_up_") as tmp_dir:
            tmp_path = Path(tmp_dir) / f"{media_id}.upload"
            size_bytes, header = await stream_upload_to_temp(
                upload_file, tmp_path, hard_limit_bytes=hard_limit
            )
            detected, duration = await validate_media_file(
                tmp_path,
                header=header,
                size_bytes=size_bytes,
                max_photo_bytes=self._settings.max_photo_size_bytes,
                max_video_bytes=self._settings.max_video_size_bytes,
                max_video_duration_seconds=self._settings.max_video_duration_seconds,
            )

            # Unique server-generated storage key (Spec Section 7: never use client filename).
            storage_path = f"analyses/{analysis_id}/{media_id}{detected.extension}"
            await self._storage.upload_file(tmp_path, storage_path, detected.mime_type)

            try:
                _, media_count = await self._repo.add_media_item(
                    analysis_id=analysis_id,
                    user_id=user_id,
                    media_id=media_id,
                    media_type=detected.media_type,
                    mime_type=detected.mime_type,
                    file_size_bytes=size_bytes,
                    duration_seconds=duration,
                    storage_path=storage_path,
                    max_media_per_analysis=self._settings.max_media_per_analysis,
                )
            except Exception:
                # Best-effort cleanup of orphaned storage object if DB commit rejects it.
                try:
                    await self._storage.delete_file(storage_path)
                except Exception:
                    pass
                raise

        logger.info(
            "Stored media_id=%s analysisId=%s type=%s bytes=%d",
            media_id,
            analysis_id,
            detected.media_type,
            size_bytes,
        )
        return UploadMediaResponse(
            analysisId=analysis_id,
            media_id=media_id,
            media_type=detected.media_type,
            status="uploading",
            media_count=media_count,
        )

    async def start_processing(
        self,
        analysis_id: str,
        background_tasks: BackgroundTasks,
        *,
        user_id: str | None,
    ) -> ProcessAnalysisResponse:
        await self._repo.try_start_processing(analysis_id, user_id=user_id)
        background_tasks.add_task(self.run_processing_job, analysis_id)
        return ProcessAnalysisResponse(
            analysisId=analysis_id,
            status="processing",
            results_url=f"/v1/analysis/{analysis_id}/results",
        )

    async def run_processing_job(self, analysis_id: str) -> None:
        """Background pipeline: fetch media, extract video frames, call AI, persist outcome."""
        try:
            analysis = await self._repo.get_analysis(analysis_id)
            media_items = await self._repo.list_media_items(analysis_id)
            if not media_items:
                await self._repo.mark_failed(analysis_id, "No media files found for analysis.")
                return

            visual_inputs: list[bytes] = []
            with tempfile.TemporaryDirectory(prefix="carcam_proc_") as tmp_dir:
                work_dir = Path(tmp_dir)
                for item in media_items:
                    ext = Path(item.storage_path).suffix or (
                        ".mp4" if item.media_type == "video" else ".jpg"
                    )
                    local_file = work_dir / f"{item.media_id}{ext}"
                    await self._storage.download_file(item.storage_path, local_file)

                    if item.media_type == "photo":
                        visual_inputs.append(prepare_photo_for_ai(local_file))
                    else:
                        duration = item.duration_seconds or 10.0
                        frames = extract_video_frames(
                            local_file,
                            duration_seconds=duration,
                            frame_count=self._settings.video_frame_count,
                            work_dir=work_dir,
                        )
                        visual_inputs.extend(frames)

                result = await self._ai.analyze(
                    analysis=analysis, image_bytes_list=visual_inputs
                )

            await self._repo.mark_done(analysis_id, result)
            logger.info("Analysis completed analysisId=%s", analysis_id)

        except GeminiDisabledError as exc:
            logger.warning("Analysis stopped (Gemini disabled) analysisId=%s", analysis_id)
            await self._repo.mark_failed(analysis_id, str(exc))
        except (AIAnalysisError, StorageError) as exc:
            logger.error("Analysis failed analysisId=%s reason=%s", analysis_id, exc)
            await self._repo.mark_failed(analysis_id, str(exc))
        except Exception as exc:
            logger.exception("Unexpected error during analysisId=%s", analysis_id)
            await self._repo.mark_failed(
                analysis_id, f"Unexpected processing failure: {type(exc).__name__}"
            )

    async def get_results(
        self, analysis_id: str, *, user_id: str | None
    ) -> AnalysisResultsResponse:
        record = await self._repo.get_analysis(analysis_id, user_id=user_id)
        if record.status == "done" and record.result_json is not None:
            payload = record.result_json
            return AnalysisResultsResponse(
                analysisId=record.analysis_id,
                status="done",
                vehicle=payload.vehicle,
                observations=payload.observations,
                recommended_next_steps=payload.recommended_next_steps,
                repair_estimate=payload.repair_estimate,
                limitations=payload.limitations,
            )
        if record.status == "failed":
            return AnalysisResultsResponse(
                analysisId=record.analysis_id,
                status="failed",
                error=record.error_message or "Analysis failed. Retry via /process.",
            )
        return AnalysisResultsResponse(
            analysisId=record.analysis_id,
            status=record.status,
        )
