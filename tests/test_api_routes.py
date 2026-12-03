"""Full FastAPI HTTP integration tests (run automatically in Docker / GitHub Actions CI)."""

from __future__ import annotations

import importlib.util
import unittest
from io import BytesIO

from PIL import Image

_HAS_HTTP_TEST_DEPS = (
    importlib.util.find_spec("httpx") is not None
    and importlib.util.find_spec("multipart") is not None
)


def _jpeg_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=(50, 120, 220)).save(buf, format="JPEG")
    return buf.getvalue()


@unittest.skipUnless(_HAS_HTTP_TEST_DEPS, "Requires httpx and python-multipart")
class FastAPIEndpointTests(unittest.TestCase):
    def test_full_four_endpoint_flow_with_gemini_disabled(self) -> None:
        from fastapi.testclient import TestClient

        from app.config import Settings
        from app.db.repository import InMemoryAnalysisRepository
        from app.main import create_app
        from app.services.storage import InMemoryStorageService

        app = create_app(
            settings=Settings(app_env="test", gemini_enabled=False),
            repo=InMemoryAnalysisRepository(),
            storage=InMemoryStorageService(),
        )

        with TestClient(app) as client:
            health = client.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["gemini_enabled"], False)

            created = client.post(
                "/v1/analysis",
                json={"vehicle_year": 2018, "vehicle_make": "Toyota", "vehicle_model": "Camry"},
            )
            self.assertEqual(created.status_code, 201)
            aid = created.json()["analysisId"]

            upload = client.post(
                f"/v1/analysis/{aid}/media",
                files={"file": ("bumper.jpg", _jpeg_bytes(), "image/jpeg")},
            )
            self.assertEqual(upload.status_code, 201)
            self.assertEqual(upload.json()["media_count"], 1)

            bad_upload = client.post(
                f"/v1/analysis/{aid}/media",
                files={"file": ("fake.jpg", b"not-a-real-image", "image/jpeg")},
            )
            self.assertEqual(bad_upload.status_code, 415)

            proc = client.post(f"/v1/analysis/{aid}/process")
            self.assertEqual(proc.status_code, 202)
            self.assertEqual(proc.json()["status"], "processing")

            locked = client.post(
                f"/v1/analysis/{aid}/media",
                files={"file": ("extra.jpg", _jpeg_bytes(), "image/jpeg")},
            )
            self.assertEqual(locked.status_code, 409)

            results = client.get(f"/v1/analysis/{aid}/results")
            self.assertEqual(results.status_code, 200)
            self.assertEqual(results.json()["status"], "failed")
            self.assertIn("GEMINI_ENABLED=false", results.json()["error"])
