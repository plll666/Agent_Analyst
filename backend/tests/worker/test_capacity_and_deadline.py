"""Deployment-wide slots expire safely and deadlines stop work before/while running."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from app.config import get_settings
from app.database.models import LLMSlot, Verification
from app.database.session import session_scope
from app.repositories.runs import verification_to_domain
from app.services.llm_capacity import CapacityLLMClient, acquire_slot, release_slot
from app.worker.leases import ownership
from app.worker.main import _run_cancellable

pytestmark = pytest.mark.integration


async def test_expired_queue_deadline_never_executes(sessions, seeded_run) -> None:
    async with session_scope(sessions) as session:
        row = await session.get(Verification, seeded_run.verification_id)
        row.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    called = []

    async def work():
        called.append(True)
        return "BAD"

    assert await _run_cancellable(sessions, seeded_run.verification_id, work()) == "TIMEOUT"
    assert not called
    async with session_scope(sessions) as session:
        row = await session.get(Verification, seeded_run.verification_id)
        assert row.reason_code == "ANALYSIS_BUDGET_EXCEEDED"
        assert verification_to_domain(row).result.property_id is None


async def test_running_deadline_cancels_local_work(sessions, seeded_run) -> None:
    async with session_scope(sessions) as session:
        row = await session.get(Verification, seeded_run.verification_id)
        row.deadline_at = datetime.now(UTC) + timedelta(seconds=0.2)
    cancelled = []

    async def work():
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.append(True)
        return "BAD"

    try:
        assert await _run_cancellable(sessions, seeded_run.verification_id, work()) == "TIMEOUT"
        assert cancelled
    finally:
        ownership.set(None)


async def test_global_capacity_and_stale_release(sessions, monkeypatch) -> None:
    monkeypatch.setenv("LLM_MAX_CONCURRENCY", "1")
    get_settings.cache_clear()
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    first = await acquire_slot(sessions, deadline)
    waiting = asyncio.create_task(acquire_slot(sessions, deadline))
    await asyncio.sleep(0.15)
    assert not waiting.done()
    await release_slot(sessions, *first)
    second = await asyncio.wait_for(waiting, 3)
    assert second[1] != first[1]
    await release_slot(sessions, *first)
    async with session_scope(sessions) as session:
        row = await session.get(LLMSlot, second[0])
        assert row.token == second[1]
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    third = await acquire_slot(sessions, deadline)
    assert third[1] != second[1]
    await release_slot(sessions, *third)
    get_settings.cache_clear()


async def test_cancelled_llm_call_releases_capacity(sessions) -> None:
    entered = asyncio.Event()

    class Answer(BaseModel):
        value: int

    class WaitingClient:
        async def parse(self, *args, **kwargs):
            entered.set()
            await asyncio.sleep(30)

        async def aclose(self):
            pass

    client = CapacityLLMClient(WaitingClient(), sessions, datetime.now(UTC) + timedelta(seconds=10))
    task = asyncio.create_task(
        client.parse(Answer, system="Test", user="Test", prompt_version="test", attempts=1)
    )
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with session_scope(sessions) as session:
        assert not list(await session.scalars(select(LLMSlot).where(LLMSlot.token.is_not(None))))
