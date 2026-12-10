"""Deployment-wide LLM concurrency leases in the shared PostgreSQL database."""

import asyncio
import contextlib
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.llm import LLMClient, LLMError, ModelT
from app.agent.reasoning import ReasoningPlan
from app.config import get_settings
from app.database.models import LLMSlot
from app.database.session import session_scope


async def acquire_slot(
    sessions: async_sessionmaker[AsyncSession], deadline: datetime
) -> tuple[int, uuid.UUID]:
    """Atomically claim a free or expired global slot, bounded by the run deadline."""
    settings = get_settings()
    while datetime.now(UTC) < deadline:
        async with session_scope(sessions) as session:
            await session.execute(
                insert(LLMSlot)
                .values([{"slot": number} for number in range(settings.llm_max_concurrency)])
                .on_conflict_do_nothing()
            )
            now = datetime.now(UTC)
            slot = await session.scalar(
                select(LLMSlot)
                .where(
                    LLMSlot.slot < settings.llm_max_concurrency,
                    or_(LLMSlot.token.is_(None), LLMSlot.expires_at <= now),
                )
                .order_by(LLMSlot.slot)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if slot is not None:
                token = uuid.uuid4()
                slot.token = token
                slot.expires_at = now + timedelta(seconds=settings.worker_lease_seconds)
                return slot.slot, token
        await asyncio.sleep(0.1)
    raise LLMError("Analysis budget exceeded while waiting for LLM capacity")


async def release_slot(
    sessions: async_sessionmaker[AsyncSession], slot_id: int, token: uuid.UUID
) -> None:
    """Only the current slot owner may release it; crashed callers expire automatically."""
    async with session_scope(sessions) as session:
        slot = await session.get(LLMSlot, slot_id, with_for_update=True)
        if slot is not None and slot.token == token:
            slot.token = None
            slot.expires_at = None


class CapacityLLMClient:
    """Apply the global semaphore and remaining time to every logical adapter call."""

    def __init__(
        self, delegate: LLMClient, sessions: async_sessionmaker[AsyncSession], deadline: datetime
    ):
        self.delegate = delegate
        self.sessions = sessions
        self.deadline = deadline

    async def parse(
        self,
        response_model: type[ModelT],
        *,
        system: str,
        user: str,
        prompt_version: str,
        attempts: int,
        context: Mapping[str, Any] | None = None,
        reasoning: bool | None = None,
        reasoning_plan: ReasoningPlan | None = None,
    ) -> ModelT:
        """Cancellation propagates to the provider task and releases deployment capacity."""
        slot_id, token = await acquire_slot(self.sessions, self.deadline)
        call = asyncio.create_task(
            self.delegate.parse(
                response_model,
                system=system,
                user=user,
                prompt_version=prompt_version,
                attempts=attempts,
                context=context,
                reasoning=reasoning,
                **({"reasoning_plan": reasoning_plan} if reasoning_plan is not None else {}),
            )
        )
        try:
            remaining = max(0, (self.deadline - datetime.now(UTC)).total_seconds())
            async with asyncio.timeout(remaining):
                while not call.done():
                    await asyncio.wait({call}, timeout=get_settings().worker_heartbeat_seconds)
                    if call.done():
                        break
                    async with session_scope(self.sessions) as session:
                        slot = await session.get(LLMSlot, slot_id, with_for_update=True)
                        now = datetime.now(UTC)
                        if (
                            slot is None
                            or slot.token != token
                            or slot.expires_at is None
                            or slot.expires_at <= now
                        ):
                            raise LLMError("LLM capacity lease lost")
                        slot.expires_at = now + timedelta(
                            seconds=get_settings().worker_lease_seconds
                        )
                return await call
        except TimeoutError as error:
            raise LLMError("Analysis budget exceeded during LLM call") from error
        finally:
            if not call.done():
                call.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await call
            await release_slot(self.sessions, slot_id, token)

    async def aclose(self) -> None:
        """Close the delegated client's network resources."""
        await self.delegate.aclose()
