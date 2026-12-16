"""Operator diagnostics, separate from public liveness and project permissions."""

import asyncio
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.errors import ApiError
from app.services.diagnostics import failure
from app.services.storage import LocalObjectStore, S3ObjectStore, object_store

router = APIRouter(tags=["operator"], include_in_schema=False)


async def redis_status() -> bool:
    """Bounded broker check without changing queue state."""
    client = Redis.from_url(get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1)
    try:
        return bool(await client.ping())
    except Exception:
        return False
    finally:
        await client.aclose()


async def storage_status() -> bool:
    """Check bucket access, never publish endpoints, credentials or file contents."""

    def probe() -> bool:
        store = object_store()
        if isinstance(store, S3ObjectStore):
            store.client.head_bucket(Bucket=store.bucket)
            return True
        return isinstance(store, LocalObjectStore) and store.root.is_dir()

    try:
        return await asyncio.wait_for(asyncio.to_thread(probe), 3)
    except Exception:
        return False


@router.get("/internal/diagnostics")
async def diagnostics(
    session: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str | None, Header(alias="X-Diagnostics-Token")] = None,
) -> dict[str, Any]:
    """Require a separate operator token, not an arbitrary project's membership."""
    expected = get_settings().diagnostics_token
    if not expected:
        raise ApiError(404, "NOT_FOUND", "Ресурс не найден")
    if token is None or not secrets.compare_digest(token.encode(), expected.encode()):
        raise ApiError(403, "FORBIDDEN", "Недостаточно прав")
    queue_check = asyncio.create_task(redis_status())
    storage_check = asyncio.create_task(storage_status())
    result: dict[str, Any] = {
        "dependencies": {"database": False},
        "queue": None,
        "stage_durations": [],
        "workers": [],
        "failures_by_reason": [],
    }
    try:
        async with asyncio.timeout(3):
            counts = (
                await session.execute(
                    text(
                        "SELECT count(*) FILTER (WHERE execution_status='QUEUED') AS queued, "
                        "count(*) FILTER (WHERE execution_status IN "
                        "('RUNNING','CANCELLING')) AS active, "
                        "EXTRACT(EPOCH FROM now()-(min(created_at) FILTER "
                        "(WHERE execution_status='QUEUED'))) AS oldest "
                        "FROM verifications"
                    )
                )
            ).one()
            result["queue"] = {
                "queued": counts.queued,
                "active": counts.active,
                "oldest_queued_seconds": max(0, float(counts.oldest))
                if counts.oldest is not None
                else None,
            }
            stages = (
                await session.execute(
                    text(
                        "SELECT data->'stage'->>'name' AS name, "
                        "avg((data->'stage'->>'duration_ms')::numeric) AS duration_ms, "
                        "count(*) AS samples "
                        "FROM verification_events WHERE type='stage.updated' "
                        "AND data->'stage'->>'duration_ms' IS NOT NULL "
                        "GROUP BY data->'stage'->>'name'"
                    )
                )
            ).all()
            result["stage_durations"] = [
                {"stage": row.name, "mean_ms": float(row.duration_ms), "samples": row.samples}
                for row in stages
            ]
            workers = (
                await session.execute(
                    text("SELECT id, updated_at, capabilities FROM worker_states")
                )
            ).all()
            result["workers"] = [
                {
                    "id": str(row.id),
                    "updated_at": row.updated_at.isoformat(),
                    "stale": (datetime.now(UTC) - row.updated_at).total_seconds() > 120,
                    "capabilities": row.capabilities,
                }
                for row in workers
            ]
            failures = (
                await session.execute(
                    text(
                        "SELECT coalesce(reason_code, 'UNKNOWN') AS reason_code, count(*) AS total "
                        "FROM verifications WHERE execution_status='FAILED' GROUP BY reason_code"
                    )
                )
            ).all()
            result["failures_by_reason"] = [
                {"reason_code": row.reason_code, "total": row.total} for row in failures
            ]
            latency = await session.scalar(
                text(
                    "SELECT avg(EXTRACT(EPOCH FROM started_at-created_at)) FROM verifications "
                    "WHERE started_at IS NOT NULL"
                )
            )
            result["queue"]["submission_to_claim_mean_seconds"] = (
                float(latency) if latency is not None else None
            )
            result["dependencies"]["database"] = True
    except Exception as error:
        failure("diagnostics.database_failed", error)
        await session.rollback()
    result["dependencies"]["redis"] = await queue_check
    result["dependencies"]["storage"] = await storage_check
    return result
