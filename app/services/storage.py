"""Private cloud object storage service (Supabase Storage + in-memory test double)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class StorageError(Exception):
    """Raised when reading or writing private object storage fails."""


class StorageService(Protocol):
    """Contract for private media object storage."""

    async def upload_file(
        self, local_path: Path, storage_path: str, content_type: str
    ) -> None: ...

    async def download_file(self, storage_path: str, destination: Path) -> None: ...

    async def delete_file(self, storage_path: str) -> None: ...


class InMemoryStorageService:
    """In-memory object store for unit and CI tests."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    async def upload_file(
        self, local_path: Path, storage_path: str, content_type: str
    ) -> None:
        self._objects[storage_path] = local_path.read_bytes()

    async def download_file(self, storage_path: str, destination: Path) -> None:
        data = self._objects.get(storage_path)
        if data is None:
            raise StorageError(f"Object not found in memory storage: {storage_path}")
        destination.write_bytes(data)

    async def delete_file(self, storage_path: str) -> None:
        self._objects.pop(storage_path, None)


class SupabaseStorageService:
    """Private bucket storage backed by Supabase Storage REST API."""

    def __init__(
        self, *, supabase_url: str, service_role_key: str, bucket: str
    ) -> None:
        import httpx

        self._base_url = supabase_url.rstrip("/")
        self._bucket = bucket
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=10.0),
            headers={
                "Authorization": f"Bearer {service_role_key}",
                "apikey": service_role_key,
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _object_url(self, storage_path: str) -> str:
        clean_path = storage_path.lstrip("/")
        return f"{self._base_url}/storage/v1/object/{self._bucket}/{clean_path}"

    async def upload_file(
        self, local_path: Path, storage_path: str, content_type: str
    ) -> None:
        data = local_path.read_bytes()
        resp = await self._client.post(
            self._object_url(storage_path),
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "false"},
        )
        if resp.status_code >= 400:
            raise StorageError(
                f"Supabase Storage upload failed ({resp.status_code}): {resp.text[:200]}"
            )

    async def download_file(self, storage_path: str, destination: Path) -> None:
        async with self._client.stream("GET", self._object_url(storage_path)) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise StorageError(
                    f"Supabase Storage download failed ({resp.status_code}): {body[:200]!r}"
                )
            with destination.open("wb") as out:
                async for chunk in resp.aiter_bytes(chunk_size=1024 * 64):
                    out.write(chunk)

    async def delete_file(self, storage_path: str) -> None:
        resp = await self._client.delete(self._object_url(storage_path))
        if resp.status_code >= 400 and resp.status_code != 404:
            raise StorageError(
                f"Supabase Storage delete failed ({resp.status_code}): {resp.text[:200]}"
            )
