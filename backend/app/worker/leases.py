"""Lease fencing for every worker database transaction."""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy import select

from app.database.models import Verification
from app.database.session import session_scope as database_session_scope

ownership: ContextVar[tuple | None] = ContextVar("worker_ownership", default=None)


class LeaseLost(RuntimeError):
    """A stale worker must stop without publishing a result."""


@asynccontextmanager
async def session_scope(sessions):
    """Lock and validate the current attempt around a worker DB transaction."""
    async with database_session_scope(sessions) as session:
        terminal_at_start = False
        if owner := ownership.get():
            identifier, token = owner
            row = await session.scalar(
                select(Verification).where(Verification.id == identifier).with_for_update()
            )
            if (
                row is None
                or row.lease_token != token
                or row.lease_until is None
                or row.lease_until <= datetime.now(UTC)
            ):
                raise LeaseLost("Worker lease expired or superseded")
            terminal_at_start = row.execution_status in {"COMPLETED", "FAILED", "CANCELLED"}
        yield session
        if terminal_at_start and (session.new or session.dirty or session.deleted):
            raise LeaseLost("Run is already terminal")
