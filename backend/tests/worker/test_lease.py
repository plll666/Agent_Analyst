"""Lease fencing against duplicate and stale workers without Java or LLM."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import Verification
from app.database.session import session_scope as database_scope
from app.worker.leases import LeaseLostError, ownership, session_scope
from app.worker.main import CheckBehaviorError, _run_cancellable

pytestmark = pytest.mark.integration


async def test_duplicate_delivery_has_one_executor(sessions, seeded_run) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def work():
        calls.append(True)
        started.set()
        await release.wait()
        return "DONE"

    first = asyncio.create_task(_run_cancellable(sessions, seeded_run.verification_id, work()))
    await asyncio.wait_for(started.wait(), 5)
    try:
        with pytest.raises(CheckBehaviorError):
            await _run_cancellable(sessions, seeded_run.verification_id, work())
        assert len(calls) == 1
    finally:
        release.set()
        assert await first == "DONE"


async def test_stale_token_and_expired_lease_cannot_write(sessions, seeded_run) -> None:
    token = uuid.uuid4()
    async with database_scope(sessions) as session:
        row = await session.get(Verification, seeded_run.verification_id)
        row.execution_status = "RUNNING"
        row.lease_token = token
        row.lease_until = datetime.now(UTC) + timedelta(seconds=60)
    marker = ownership.set((seeded_run.verification_id, uuid.uuid4()))
    try:
        with pytest.raises(LeaseLostError):
            async with session_scope(sessions) as session:
                row = await session.get(Verification, seeded_run.verification_id)
                row.business_summary = "STALE"
        ownership.set((seeded_run.verification_id, token))
        async with database_scope(sessions) as session:
            row = await session.get(Verification, seeded_run.verification_id)
            row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        with pytest.raises(LeaseLostError):
            async with session_scope(sessions):
                pass
    finally:
        ownership.reset(marker)
    async with database_scope(sessions) as session:
        row = await session.get(Verification, seeded_run.verification_id)
        assert row.business_summary != "STALE"
