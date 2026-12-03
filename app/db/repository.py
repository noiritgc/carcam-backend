"""Database persistence layer for analyses and media items."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from app.errors import BadRequestError, ConflictError, NotFoundError
from app.schemas.analysis import (
    AnalysisRecord,
    AnalysisResultPayload,
    AnalysisStatus,
    MediaRecord,
    MediaType,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AnalysisRepository(Protocol):
    """Persistence contract for analyses and their attached media items."""

    async def create_analysis(
        self,
        *,
        user_id: str | None,
        vehicle_year: int | None,
        vehicle_make: str | None,
        vehicle_model: str | None,
        user_description: str | None,
    ) -> AnalysisRecord: ...

    async def get_analysis(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord: ...

    async def count_media(self, analysis_id: str) -> int: ...

    async def add_media_item(
        self,
        *,
        analysis_id: str,
        user_id: str | None,
        media_id: str,
        media_type: MediaType,
        mime_type: str,
        file_size_bytes: int,
        duration_seconds: float | None,
        storage_path: str,
        max_media_per_analysis: int,
    ) -> tuple[MediaRecord, int]: ...

    async def list_media_items(self, analysis_id: str) -> list[MediaRecord]: ...

    async def try_start_processing(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord: ...

    async def mark_done(
        self, analysis_id: str, result: AnalysisResultPayload
    ) -> AnalysisRecord: ...

    async def mark_failed(self, analysis_id: str, error_message: str) -> AnalysisRecord: ...


def _check_owner(record_user_id: str | None, request_user_id: str | None) -> None:
    """Enforce per-user access when a user identity is present on the request."""
    if request_user_id is not None and record_user_id != request_user_id:
        # Return 404 per Spec Section 10 ("Analysis ID does not exist or is not accessible").
        raise NotFoundError("Analysis not found.")


class InMemoryAnalysisRepository:
    """Thread/async-safe in-memory repository for unit and CI contract tests."""

    def __init__(self) -> None:
        self._analyses: dict[str, AnalysisRecord] = {}
        self._media: dict[str, list[MediaRecord]] = {}
        self._lock = asyncio.Lock()

    async def create_analysis(
        self,
        *,
        user_id: str | None,
        vehicle_year: int | None,
        vehicle_make: str | None,
        vehicle_model: str | None,
        user_description: str | None,
    ) -> AnalysisRecord:
        now = _utcnow()
        record = AnalysisRecord(
            analysis_id=_new_id("an"),
            user_id=user_id,
            vehicle_year=vehicle_year,
            vehicle_make=vehicle_make,
            vehicle_model=vehicle_model,
            user_description=user_description,
            status="created",
            created_at=now,
            updated_at=now,
        )
        async with self._lock:
            self._analyses[record.analysis_id] = record
            self._media[record.analysis_id] = []
        return record

    async def get_analysis(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord:
        async with self._lock:
            record = self._analyses.get(analysis_id)
            if record is None:
                raise NotFoundError("Analysis not found.")
            _check_owner(record.user_id, user_id)
            return record.model_copy(deep=True)

    async def count_media(self, analysis_id: str) -> int:
        async with self._lock:
            return len(self._media.get(analysis_id, []))

    async def add_media_item(
        self,
        *,
        analysis_id: str,
        user_id: str | None,
        media_id: str,
        media_type: MediaType,
        mime_type: str,
        file_size_bytes: int,
        duration_seconds: float | None,
        storage_path: str,
        max_media_per_analysis: int,
    ) -> tuple[MediaRecord, int]:
        async with self._lock:
            record = self._analyses.get(analysis_id)
            if record is None:
                raise NotFoundError("Analysis not found.")
            _check_owner(record.user_id, user_id)
            if record.status not in ("created", "uploading"):
                raise ConflictError(
                    f"Uploads are locked because analysis is '{record.status}'."
                )
            items = self._media[analysis_id]
            if len(items) >= max_media_per_analysis:
                raise BadRequestError(
                    f"Maximum of {max_media_per_analysis} media items per analysis reached."
                )

            now = _utcnow()
            media = MediaRecord(
                media_id=media_id,
                analysis_id=analysis_id,
                media_type=media_type,
                mime_type=mime_type,
                file_size_bytes=file_size_bytes,
                duration_seconds=duration_seconds,
                storage_path=storage_path,
                created_at=now,
            )
            items.append(media)
            self._analyses[analysis_id] = record.model_copy(
                update={"status": "uploading", "updated_at": now}
            )
            return media.model_copy(deep=True), len(items)

    async def list_media_items(self, analysis_id: str) -> list[MediaRecord]:
        async with self._lock:
            if analysis_id not in self._analyses:
                raise NotFoundError("Analysis not found.")
            return [m.model_copy(deep=True) for m in self._media[analysis_id]]

    async def try_start_processing(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord:
        async with self._lock:
            record = self._analyses.get(analysis_id)
            if record is None:
                raise NotFoundError("Analysis not found.")
            _check_owner(record.user_id, user_id)
            if record.status in ("processing", "done"):
                raise ConflictError(
                    f"Cannot start processing while analysis status is '{record.status}'."
                )
            if len(self._media.get(analysis_id, [])) == 0:
                raise BadRequestError(
                    "Cannot start processing: upload at least one photo or video first."
                )
            updated = record.model_copy(
                update={"status": "processing", "error_message": None, "updated_at": _utcnow()}
            )
            self._analyses[analysis_id] = updated
            return updated.model_copy(deep=True)

    async def mark_done(
        self, analysis_id: str, result: AnalysisResultPayload
    ) -> AnalysisRecord:
        async with self._lock:
            record = self._analyses.get(analysis_id)
            if record is None:
                raise NotFoundError("Analysis not found.")
            updated = record.model_copy(
                update={
                    "status": "done",
                    "error_message": None,
                    "result_json": result,
                    "updated_at": _utcnow(),
                }
            )
            self._analyses[analysis_id] = updated
            return updated.model_copy(deep=True)

    async def mark_failed(self, analysis_id: str, error_message: str) -> AnalysisRecord:
        async with self._lock:
            record = self._analyses.get(analysis_id)
            if record is None:
                raise NotFoundError("Analysis not found.")
            updated = record.model_copy(
                update={
                    "status": "failed",
                    "error_message": error_message,
                    "updated_at": _utcnow(),
                }
            )
            self._analyses[analysis_id] = updated
            return updated.model_copy(deep=True)


class PostgresAnalysisRepository:
    """Supabase/Postgres-backed repository using psycopg async connection pool."""

    def __init__(self, database_url: str) -> None:
        from psycopg_pool import AsyncConnectionPool

        # prepare_threshold=None supports PgBouncer transaction pooling (Supabase port 6543).
        self._pool = AsyncConnectionPool(
            conninfo=database_url,
            open=False,
            min_size=1,
            max_size=10,
            kwargs={"prepare_threshold": None},
        )

    async def open(self) -> None:
        await self._pool.open()

    async def close(self) -> None:
        await self._pool.close()

    @staticmethod
    def _row_to_analysis(row: tuple[Any, ...]) -> AnalysisRecord:
        (
            analysis_id,
            user_id,
            vehicle_year,
            vehicle_make,
            vehicle_model,
            user_description,
            status,
            error_message,
            result_raw,
            created_at,
            updated_at,
        ) = row
        parsed_result: AnalysisResultPayload | None = None
        if result_raw is not None:
            data = json.loads(result_raw) if isinstance(result_raw, str) else result_raw
            parsed_result = AnalysisResultPayload.model_validate(data)
        return AnalysisRecord(
            analysis_id=analysis_id,
            user_id=user_id,
            vehicle_year=vehicle_year,
            vehicle_make=vehicle_make,
            vehicle_model=vehicle_model,
            user_description=user_description,
            status=status,
            error_message=error_message,
            result_json=parsed_result,
            created_at=created_at,
            updated_at=updated_at,
        )

    async def create_analysis(
        self,
        *,
        user_id: str | None,
        vehicle_year: int | None,
        vehicle_make: str | None,
        vehicle_model: str | None,
        user_description: str | None,
    ) -> AnalysisRecord:
        analysis_id = _new_id("an")
        sql = """
            INSERT INTO analyses (
                analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                user_description, status
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'created')
            RETURNING analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                      user_description, status, error_message, result_json, created_at, updated_at
        """
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    sql,
                    (
                        analysis_id,
                        user_id,
                        vehicle_year,
                        vehicle_make,
                        vehicle_model,
                        user_description,
                    ),
                )
                row = await cur.fetchone()
        assert row is not None
        return self._row_to_analysis(row)

    async def get_analysis(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord:
        sql = """
            SELECT analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                   user_description, status, error_message, result_json, created_at, updated_at
            FROM analyses
            WHERE analysis_id = %s
        """
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (analysis_id,))
                row = await cur.fetchone()
        if row is None:
            raise NotFoundError("Analysis not found.")
        record = self._row_to_analysis(row)
        _check_owner(record.user_id, user_id)
        return record

    async def count_media(self, analysis_id: str) -> int:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*) FROM media_items WHERE analysis_id = %s",
                    (analysis_id,),
                )
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def add_media_item(
        self,
        *,
        analysis_id: str,
        user_id: str | None,
        media_id: str,
        media_type: MediaType,
        mime_type: str,
        file_size_bytes: int,
        duration_seconds: float | None,
        storage_path: str,
        max_media_per_analysis: int,
    ) -> tuple[MediaRecord, int]:
        async with self._pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT user_id, status FROM analyses WHERE analysis_id = %s FOR UPDATE",
                        (analysis_id,),
                    )
                    row = await cur.fetchone()
                    if row is None:
                        raise NotFoundError("Analysis not found.")
                    owner_id, status = row
                    _check_owner(owner_id, user_id)
                    if status not in ("created", "uploading"):
                        raise ConflictError(
                            f"Uploads are locked because analysis is '{status}'."
                        )

                    await cur.execute(
                        "SELECT COUNT(*) FROM media_items WHERE analysis_id = %s",
                        (analysis_id,),
                    )
                    count_row = await cur.fetchone()
                    existing_count = int(count_row[0]) if count_row else 0
                    if existing_count >= max_media_per_analysis:
                        raise BadRequestError(
                            f"Maximum of {max_media_per_analysis} media items per analysis reached."
                        )

                    await cur.execute(
                        """
                        INSERT INTO media_items (
                            media_id, analysis_id, media_type, mime_type,
                            file_size_bytes, duration_seconds, storage_path
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING media_id, analysis_id, media_type, mime_type,
                                  file_size_bytes, duration_seconds, storage_path, created_at
                        """,
                        (
                            media_id,
                            analysis_id,
                            media_type,
                            mime_type,
                            file_size_bytes,
                            duration_seconds,
                            storage_path,
                        ),
                    )
                    media_row = await cur.fetchone()
                    await cur.execute(
                        """
                        UPDATE analyses
                        SET status = 'uploading', updated_at = NOW()
                        WHERE analysis_id = %s
                        """,
                        (analysis_id,),
                    )

        assert media_row is not None
        media = MediaRecord(
            media_id=media_row[0],
            analysis_id=media_row[1],
            media_type=media_row[2],
            mime_type=media_row[3],
            file_size_bytes=media_row[4],
            duration_seconds=media_row[5],
            storage_path=media_row[6],
            created_at=media_row[7],
        )
        return media, existing_count + 1

    async def list_media_items(self, analysis_id: str) -> list[MediaRecord]:
        sql = """
            SELECT media_id, analysis_id, media_type, mime_type,
                   file_size_bytes, duration_seconds, storage_path, created_at
            FROM media_items
            WHERE analysis_id = %s
            ORDER BY created_at ASC
        """
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (analysis_id,))
                rows = await cur.fetchall()
        return [
            MediaRecord(
                media_id=r[0],
                analysis_id=r[1],
                media_type=r[2],
                mime_type=r[3],
                file_size_bytes=r[4],
                duration_seconds=r[5],
                storage_path=r[6],
                created_at=r[7],
            )
            for r in rows
        ]

    async def try_start_processing(
        self, analysis_id: str, *, user_id: str | None = None
    ) -> AnalysisRecord:
        async with self._pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT user_id, status FROM analyses WHERE analysis_id = %s FOR UPDATE",
                        (analysis_id,),
                    )
                    row = await cur.fetchone()
                    if row is None:
                        raise NotFoundError("Analysis not found.")
                    owner_id, status = row
                    _check_owner(owner_id, user_id)
                    if status in ("processing", "done"):
                        raise ConflictError(
                            f"Cannot start processing while analysis status is '{status}'."
                        )

                    await cur.execute(
                        "SELECT COUNT(*) FROM media_items WHERE analysis_id = %s",
                        (analysis_id,),
                    )
                    count_row = await cur.fetchone()
                    if not count_row or int(count_row[0]) == 0:
                        raise BadRequestError(
                            "Cannot start processing: upload at least one photo or video first."
                        )

                    await cur.execute(
                        """
                        UPDATE analyses
                        SET status = 'processing', error_message = NULL, updated_at = NOW()
                        WHERE analysis_id = %s
                        RETURNING analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                                  user_description, status, error_message, result_json, created_at, updated_at
                        """,
                        (analysis_id,),
                    )
                    updated_row = await cur.fetchone()
        assert updated_row is not None
        return self._row_to_analysis(updated_row)

    async def mark_done(
        self, analysis_id: str, result: AnalysisResultPayload
    ) -> AnalysisRecord:
        sql = """
            UPDATE analyses
            SET status = 'done', error_message = NULL, result_json = %s::jsonb, updated_at = NOW()
            WHERE analysis_id = %s
            RETURNING analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                      user_description, status, error_message, result_json, created_at, updated_at
        """
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (result.model_dump_json(), analysis_id))
                row = await cur.fetchone()
        if row is None:
            raise NotFoundError("Analysis not found.")
        return self._row_to_analysis(row)

    async def mark_failed(self, analysis_id: str, error_message: str) -> AnalysisRecord:
        sql = """
            UPDATE analyses
            SET status = 'failed', error_message = %s, updated_at = NOW()
            WHERE analysis_id = %s
            RETURNING analysis_id, user_id, vehicle_year, vehicle_make, vehicle_model,
                      user_description, status, error_message, result_json, created_at, updated_at
        """
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (error_message, analysis_id))
                row = await cur.fetchone()
        if row is None:
            raise NotFoundError("Analysis not found.")
        return self._row_to_analysis(row)
