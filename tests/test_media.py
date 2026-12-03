"""Unit tests for media header inspection, validation, size limits, and frame sampling."""

from __future__ import annotations

import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

from app.errors import BadRequestError, PayloadTooLargeError, UnsupportedMediaTypeError
from app.services.media import (
    compute_sample_timestamps,
    inspect_media_header,
    prepare_photo_for_ai,
    stream_upload_to_temp,
    validate_media_file,
)


class _FakeUploadFile:
    def __init__(self, data: bytes, chunk_size: int = 1024) -> None:
        self._buf = BytesIO(data)
        self._chunk_size = chunk_size

    async def read(self, size: int = -1) -> bytes:
        return self._buf.read(size if size > 0 else self._chunk_size)


def _make_jpeg_bytes(width: int = 64, height: int = 48) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), color=(120, 40, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_png_bytes(width: int = 32, height: int = 32) -> bytes:
    buf = BytesIO()
    Image.new("RGBA", (width, height), color=(10, 200, 90, 255)).save(buf, format="PNG")
    return buf.getvalue()


class MediaValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_inspect_magic_bytes_for_supported_formats(self) -> None:
        self.assertEqual(inspect_media_header(_make_jpeg_bytes()[:32]).mime_type, "image/jpeg")
        self.assertEqual(inspect_media_header(_make_png_bytes()[:32]).mime_type, "image/png")
        self.assertEqual(
            inspect_media_header(b"RIFF\x00\x00\x00\x00WEBPVP8 ").mime_type, "image/webp"
        )
        self.assertEqual(
            inspect_media_header(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00").mime_type,
            "image/heic",
        )
        self.assertEqual(
            inspect_media_header(b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00").mime_type,
            "video/mp4",
        )
        self.assertEqual(
            inspect_media_header(b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00").mime_type,
            "video/quicktime",
        )

    def test_rejects_unsupported_magic_bytes(self) -> None:
        with self.assertRaises(UnsupportedMediaTypeError):
            inspect_media_header(b"%PDF-1.7\n%fake-pdf-payload")

    async def test_stream_rejects_empty_and_oversized_uploads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "empty.bin"
            with self.assertRaises(BadRequestError):
                await stream_upload_to_temp(_FakeUploadFile(b""), dest, hard_limit_bytes=1024)

            oversized = Path(tmp) / "big.bin"
            with self.assertRaises(PayloadTooLargeError):
                await stream_upload_to_temp(
                    _FakeUploadFile(b"x" * 2048), oversized, hard_limit_bytes=1024
                )

    async def test_validates_and_normalizes_photo(self) -> None:
        jpeg = _make_jpeg_bytes(400, 300)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "photo.jpg"
            size_bytes, header = await stream_upload_to_temp(
                _FakeUploadFile(jpeg), path, hard_limit_bytes=1024 * 1024
            )
            detected, duration = await validate_media_file(
                path,
                header=header,
                size_bytes=size_bytes,
                max_photo_bytes=1024 * 1024,
                max_video_bytes=10 * 1024 * 1024,
                max_video_duration_seconds=120.0,
            )
            self.assertEqual(detected.media_type, "photo")
            self.assertIsNone(duration)
            normalized = prepare_photo_for_ai(path, max_dim=200)
            with Image.open(BytesIO(normalized)) as img:
                self.assertLessEqual(max(img.size), 200)

    async def test_rejects_corrupted_jpeg(self) -> None:
        corrupted = b"\xff\xd8\xff\xe0" + b"\x00" * 100
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jpg"
            path.write_bytes(corrupted)
            with self.assertRaises(BadRequestError):
                await validate_media_file(
                    path,
                    header=corrupted[:64],
                    size_bytes=len(corrupted),
                    max_photo_bytes=1024 * 1024,
                    max_video_bytes=10 * 1024 * 1024,
                    max_video_duration_seconds=120.0,
                )

    def test_compute_sample_timestamps(self) -> None:
        self.assertEqual(compute_sample_timestamps(10.0, 1), [5.0])
        self.assertEqual(compute_sample_timestamps(12.0, 3), [3.0, 6.0, 9.0])
        self.assertEqual(compute_sample_timestamps(0.0, 5), [])
