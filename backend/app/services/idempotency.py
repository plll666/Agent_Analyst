"""HTTP replay records committed atomically with the affected resource."""

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.database.models import HttpOperation
from app.errors import ApiError


class Operation:
    """Caller holds the project lock before checking and storing an operation."""

    def __init__(
        self, request: Request, project_id: uuid.UUID, actor_id: uuid.UUID, body: dict[str, Any]
    ):
        self.identity = None
        if value := request.headers.get("idempotency-key"):
            try:
                key = uuid.UUID(value)
            except ValueError as error:
                raise ApiError(
                    422, "VALIDATION_ERROR", "Idempotency-Key должен быть UUID"
                ) from error
            self.identity = (project_id, actor_id, request.url.path, key)
        self.fingerprint = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    async def replay(self, session: AsyncSession) -> JSONResponse | None:
        """Recheck rights before calling; reject reuse with a different request."""
        if self.identity is None:
            return None
        record = await session.get(HttpOperation, self.identity)
        if record is None:
            return None
        if record.fingerprint != self.fingerprint:
            raise ApiError(
                409, "IDEMPOTENCY_KEY_CONFLICT", "Ключ уже использован для другого запроса"
            )
        return JSONResponse(record.response, status_code=record.status_code)

    def save(self, session: AsyncSession, response: dict[str, Any], status_code: int) -> None:
        """Store the original response before committing the resource transaction."""
        if self.identity is not None:
            project_id, actor_id, operation, key = self.identity
            session.add(
                HttpOperation(
                    project_id=project_id,
                    actor_id=actor_id,
                    operation=operation,
                    key=key,
                    fingerprint=self.fingerprint,
                    response=response,
                    status_code=status_code,
                )
            )

    @asynccontextmanager
    async def execution_lock(
        self, session: AsyncSession, timeout_seconds: int
    ) -> AsyncIterator[None]:
        """Serialize legacy synchronous generation without keeping a database transaction open."""
        if self.identity is None:
            yield
            return
        engine = session.bind
        if not isinstance(engine, AsyncEngine):
            raise RuntimeError("Synchronous generation requires an engine-bound session")
        key = "/".join(str(part) for part in self.identity)
        async with engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            try:
                async with asyncio.timeout(timeout_seconds):
                    await connection.execute(
                        text("SELECT pg_advisory_lock(hashtextextended(:key, 73))"), {"key": key}
                    )
                    yield
            except BaseException:
                # Closing the physical connection also releases a lock acquired during cancellation.
                await connection.invalidate()
                raise
            else:
                await connection.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key, 73))"), {"key": key}
                )
