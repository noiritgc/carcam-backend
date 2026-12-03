"""Media validation, video metadata inspection, and frame extraction (Spec Section 7)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.errors import BadRequestError, PayloadTooLargeError, UnsupportedMediaTypeError
from app.schemas.analysis import MediaType

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:  # Optional in minimal local test environments
    pass

_CHUNK_SIZE = 1024 * 256

_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}
_VIDEO_BRANDS = {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"qt  ", b"dash"}


@dataclass(frozen=True)
class DetectedMedia:
    """Validated media format determined from actual file header bytes."""

    media_type: MediaType
    mime_type: str
    extension: str


def inspect_media_header(header: bytes) -> DetectedMedia:
    """Detect supported photo/video formats from magic bytes, never trusting filenames."""
    if len(header) < 12:
        raise UnsupportedMediaTypeError("File is too small or unrecognized.")

    if header.startswith(b"\xff\xd8\xff"):
        return DetectedMedia("photo", "image/jpeg", ".jpg")

    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return DetectedMedia("photo", "image/png", ".png")

    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return DetectedMedia("photo", "image/webp", ".webp")

    if header[4:8] == b"ftyp":
        major_brand = header[8:12]
        if major_brand in _HEIC_BRANDS:
            return DetectedMedia("photo", "image/heic", ".heic")
        if major_brand in _VIDEO_BRANDS:
            ext = ".mov" if major_brand == b"qt  " else ".mp4"
            mime = "video/quicktime" if ext == ".mov" else "video/mp4"
            return DetectedMedia("video", mime, ext)
        # Fallback: scan compatible brands in the ftyp box (bytes 16..min(len, 64))
        for offset in range(16, min(len(header) - 3, 64), 4):
            brand = header[offset : offset + 4]
            if brand in _HEIC_BRANDS:
                return DetectedMedia("photo", "image/heic", ".heic")
            if brand in _VIDEO_BRANDS:
                ext = ".mov" if brand == b"qt  " else ".mp4"
                mime = "video/quicktime" if ext == ".mov" else "video/mp4"
                return DetectedMedia("video", mime, ext)

    raise UnsupportedMediaTypeError(
        "Unsupported media format. Supported photos: JPEG, PNG, WebP, HEIC. Supported videos: MP4, MOV."
    )


async def stream_upload_to_temp(
    upload_file: Any,
    destination: Path,
    *,
    hard_limit_bytes: int,
) -> tuple[int, bytes]:
    """Stream an UploadFile to disk while enforcing a strict upper size limit."""
    total_bytes = 0
    header_buf = bytearray()
    with destination.open("wb") as out:
        while True:
            chunk = await upload_file.read(_CHUNK_SIZE)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > hard_limit_bytes:
                raise PayloadTooLargeError(
                    f"Upload exceeds maximum allowed size ({hard_limit_bytes} bytes)."
                )
            if len(header_buf) < 64:
                needed = 64 - len(header_buf)
                header_buf.extend(chunk[:needed])
            out.write(chunk)

    if total_bytes == 0:
        raise BadRequestError("Uploaded file is empty.")

    return total_bytes, bytes(header_buf)


def validate_image_file(path: Path) -> None:
    """Verify the image file can be decoded without corruption."""
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise BadRequestError("Uploaded photo is corrupted or unreadable.") from exc


def probe_video_duration(path: Path) -> float:
    """Use ffprobe to verify a valid video stream and return its duration in seconds."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_type,duration:format=duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
    except FileNotFoundError as exc:
        raise RuntimeError("ffprobe binary is required for video processing.") from exc
    except subprocess.TimeoutExpired as exc:
        raise BadRequestError("Video inspection timed out; file may be corrupted.") from exc

    if proc.returncode != 0:
        raise BadRequestError("Uploaded video is corrupted or unreadable.")

    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise BadRequestError("Unable to inspect uploaded video metadata.") from exc

    streams = info.get("streams") or []
    if not streams:
        raise BadRequestError("Uploaded video does not contain a valid video stream.")

    raw_duration = streams[0].get("duration") or (info.get("format") or {}).get("duration")
    if raw_duration is None:
        raise BadRequestError("Could not determine video duration.")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("Invalid video duration metadata.") from exc

    if duration <= 0:
        raise BadRequestError("Uploaded video has zero duration.")
    return duration


async def validate_media_file(
    path: Path,
    *,
    header: bytes,
    size_bytes: int,
    max_photo_bytes: int,
    max_video_bytes: int,
    max_video_duration_seconds: float,
) -> tuple[DetectedMedia, float | None]:
    """Validate media magic bytes, type-specific size caps, integrity, and video duration."""
    detected = inspect_media_header(header)

    if detected.media_type == "photo":
        if size_bytes > max_photo_bytes:
            raise PayloadTooLargeError(
                f"Photo exceeds maximum allowed size of {max_photo_bytes} bytes."
            )
        await asyncio.to_thread(validate_image_file, path)
        return detected, None

    if size_bytes > max_video_bytes:
        raise PayloadTooLargeError(
            f"Video exceeds maximum allowed size of {max_video_bytes} bytes."
        )
    duration = await asyncio.to_thread(probe_video_duration, path)
    if duration > max_video_duration_seconds:
        raise PayloadTooLargeError(
            f"Video duration ({duration:.1f}s) exceeds limit of {max_video_duration_seconds:.0f}s."
        )
    return detected, duration


def compute_sample_timestamps(duration_seconds: float, frame_count: int) -> list[float]:
    """Pick evenly spaced representative timestamps avoiding exact 0.0 and EOF."""
    if frame_count <= 0 or duration_seconds <= 0:
        return []
    if frame_count == 1:
        return [round(duration_seconds * 0.5, 3)]
    step = duration_seconds / (frame_count + 1)
    return [round(step * (i + 1), 3) for i in range(frame_count)]


def prepare_photo_for_ai(path: Path, *, max_dim: int = 1280) -> bytes:
    """Normalize any supported photo into an oriented, bounded JPEG payload."""
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((max_dim, max_dim))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()


def extract_video_frames(
    video_path: Path,
    *,
    duration_seconds: float,
    frame_count: int,
    work_dir: Path,
    max_dim: int = 1280,
) -> list[bytes]:
    """Extract a small set of representative JPEG frames from a video using ffmpeg."""
    timestamps = compute_sample_timestamps(duration_seconds, frame_count)
    frames: list[bytes] = []
    for idx, ts in enumerate(timestamps):
        out_path = work_dir / f"{video_path.stem}_frame_{idx}.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({max_dim},iw)':-2",
            "-q:v",
            "3",
            str(out_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
        if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
            frames.append(out_path.read_bytes())
    return frames
