"""Durable, fenced generation of requirement edits without mutating source revisions."""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from arq.jobs import Job, JobStatus
from sqlalchemy import select

from app.agent.budget import AnalysisBudget, use_analysis_budget
from app.agent.errors import public_llm_error
from app.agent.fix_proposals import FixProposalDraft, generate_fix_proposal
from app.agent.llm import LLMSettings, OpenAILLMClient
from app.agent.prompts import FIX_PROPOSAL_PROMPT_VERSION, INTENT_REVIEW_PROMPT_VERSION
from app.config import get_settings
from app.database.models import FixProposal, Project, User, Verification
from app.database.session import session_scope
from app.services import proposals
from app.services.access import require_project
from app.services.llm_capacity import CapacityLLMClient
from app.services.run_key import executable_snapshot

logger = logging.getLogger(__name__)


def settings_from_snapshot(snapshot: dict[str, Any]) -> LLMSettings:
    """Restore saved generation limits while retaining current protected credentials."""
    llm = snapshot["llm"]
    return replace(
        LLMSettings.from_env(),
        timeout_seconds=llm["timeout_seconds"],
        max_attempts=snapshot["agent"]["build_attempts"],
        structured_mode=llm["structured_mode"],
        transport_retries=llm["transport_retries"],
        transport_backoff_seconds=llm["transport_backoff_seconds"],
        reasoning_effort=llm["configured_reasoning_effort"],
        reasoning_supported=llm["reasoning_supported"],
        max_output_tokens=llm.get("max_output_tokens"),
        token_limit_parameter=llm.get("token_limit_parameter"),
        reasoning_adapter=llm.get("reasoning_adapter", "auto"),
        configuration_version=llm.get("configuration_version", "1"),
    )


async def deliver(ctx: dict[str, Any], record: FixProposal) -> None:
    """Queue records only after commit; the sweep retries unavailable delivery."""
    pool = ctx.get("redis")
    if pool is not None:
        with contextlib.suppress(Exception):
            await pool.enqueue_job(
                "generate_proposal",
                str(record.id),
                delivery_seq=record.delivery_seq,
                _job_id=f"fix-proposal:{record.id}:{record.delivery_seq}",
            )


async def automatically_request(ctx: dict[str, Any], verification_id: uuid.UUID) -> None:
    """A completed source analysis can create a draft, never accept or validate one."""
    try:
        async with session_scope(ctx["db_sessionmaker"]) as session:
            run = await session.get(Verification, verification_id)
            if run is None or run.fix_proposal_id or run.status != "PROPERTY_VIOLATED":
                return
            project = await session.get(Project, run.project_id)
            if project is None:
                return
            actor = run.created_by or project.owner_id
            user = await session.get(User, actor)
            if user is None or not user.is_active:
                return
            await require_project(session, project.id, actor, "write", lock=True)
            record = await proposals.create_proposal(session, run, actor, retry_failed=False)
        if record.status == "GENERATING":
            await deliver(ctx, record)
    except Exception as error:
        logger.warning(
            "Automatic proposal unavailable for %s (%s)", verification_id, type(error).__name__
        )
        return


async def generate_proposal(ctx: dict[str, Any], proposal_id: str, delivery_seq: int = 0) -> str:
    """Claim a generation lease; stale or duplicated jobs cannot publish edits."""
    identifier = uuid.UUID(proposal_id)
    sessions = ctx["db_sessionmaker"]
    token = uuid.uuid4()
    async with session_scope(sessions) as session:
        record = await session.get(FixProposal, identifier, with_for_update=True)
        now = datetime.now(UTC)
        if record is None or record.status != "GENERATING" or record.delivery_seq != delivery_seq:
            return "SKIPPED"
        if record.lease_until and record.lease_until > now:
            return "ALREADY_RUNNING"
        record.lease_token = token
        record.lease_until = now + timedelta(seconds=get_settings().worker_lease_seconds)
        record.updated_at = now
        deadline = record.deadline_at
        config = record.generation_config
        run_id = record.source_verification_id
        property_result_id = record.source_property_result_id
        actor = record.requested_by
        project_id = record.project_id
    task = asyncio.current_task()
    assert task is not None

    async def renew() -> None:
        while True:
            await asyncio.sleep(get_settings().worker_heartbeat_seconds)
            async with session_scope(sessions) as session:
                current = await session.get(FixProposal, identifier, with_for_update=True)
                if (
                    current is None
                    or current.status != "GENERATING"
                    or current.lease_token != token
                ):
                    task.cancel()
                    return
                user = await session.get(User, actor)
                if user is None or not user.is_active:
                    task.cancel()
                    return
                await require_project(session, project_id, actor, "write")
                current.lease_until = datetime.now(UTC) + timedelta(
                    seconds=get_settings().worker_lease_seconds
                )

    async def heartbeat() -> None:
        try:
            await renew()
        except Exception:
            task.cancel()

    heartbeat_task = asyncio.create_task(heartbeat())
    client = None
    draft = None
    try:
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        async with asyncio.timeout(max(0, remaining)):
            if (
                config["fix_prompt"] != FIX_PROPOSAL_PROMPT_VERSION
                or config["intent_prompt"] != INTENT_REVIEW_PROMPT_VERSION
                or not executable_snapshot(config["analysis"])
            ):
                raise ValueError("Saved proposal configuration is unavailable")
            async with session_scope(sessions) as session:
                user = await session.get(User, actor)
                if user is None or not user.is_active:
                    raise ValueError("Requester is inactive")
                await require_project(session, project_id, actor, "write")
                run = await session.get(Verification, run_id)
                assert run is not None
                source = await proposals.source_for(session, run, property_result_id)
                current = await session.scalar(
                    select(FixProposal).where(FixProposal.id == identifier)
                )
                assert current is not None
            settings = settings_from_snapshot(config["analysis"])
            factory = ctx.get("proposal_client_factory", OpenAILLMClient)
            client = factory(settings)
            limited = CapacityLLMClient(client, sessions, deadline)
            budget = AnalysisBudget.from_deadline(
                deadline, max_output_tokens=settings.max_output_tokens
            )
            with use_analysis_budget(budget):
                draft = await generate_fix_proposal(
                    limited,
                    requirement_text=source.requirement.raw_text,
                    model=source.model,
                    result=source.result,
                    explanation=source.explanation,
                    attempts=settings.max_attempts,
                    reasoning=config["analysis"]["llm"]["reasoning"],
                )
            if draft.candidate_text and len(draft.candidate_text) > min(
                get_settings().import_max_text_chars, get_settings().llm_max_input_chars
            ):
                draft = FixProposalDraft(
                    status="GENERATION_FAILED",
                    explanation="Предложенный текст превышает допустимый размер",
                    reason_code="TEXT_TOO_LARGE",
                )
    except asyncio.CancelledError:
        async with session_scope(sessions) as session:
            current = await session.get(FixProposal, identifier, with_for_update=True)
            if current and current.status == "GENERATING" and current.lease_token == token:
                current.lease_token = None
                current.lease_until = None
        raise
    except Exception as error:
        draft = FixProposalDraft(
            status="GENERATION_FAILED",
            explanation=public_llm_error(error),
            reason_code="FIX_GENERATION_FAILED",
        )
    finally:
        heartbeat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat_task
        if client is not None:
            with contextlib.suppress(Exception):
                await client.aclose()
    assert draft is not None
    async with session_scope(sessions) as session:
        current = await session.get(FixProposal, identifier, with_for_update=True)
        if current is None or current.status != "GENERATING" or current.lease_token != token:
            return "SUPERSEDED"
        current.payload = draft.as_dict()
        current.status = draft.status
        current.lease_token = None
        current.lease_until = None
        current.updated_at = datetime.now(UTC)
    return draft.status


async def sweep_proposals(ctx: dict[str, Any]) -> int:
    """Recover missed deliveries and expire bounded generation attempts after crashes."""
    sessions = ctx["db_sessionmaker"]
    now = datetime.now(UTC)
    async with session_scope(sessions) as session:
        records = list(
            await session.scalars(
                select(FixProposal)
                .where(
                    FixProposal.status.in_(("GENERATING", "VALIDATING")),
                )
                .order_by(FixProposal.updated_at)
                .limit(100)
            )
        )
    handled = 0
    for item in records:
        if item.status == "VALIDATING":
            async with session_scope(sessions) as session:
                current = await session.get(FixProposal, item.id, with_for_update=True)
                if current:
                    await proposals.reconcile_validation(session, current)
            continue
        if item.lease_until and item.lease_until > now and item.deadline_at > now:
            continue
        if (now - item.updated_at).total_seconds() < 10:
            continue
        if item.deadline_at > now:
            pool = ctx.get("redis")
            if pool is None:
                continue
            try:
                status = await Job(
                    f"fix-proposal:{item.id}:{item.delivery_seq}", redis=pool
                ).status()
            except Exception:
                continue
            if status in {JobStatus.queued, JobStatus.in_progress, JobStatus.deferred}:
                continue
        async with session_scope(sessions) as session:
            current = await session.get(FixProposal, item.id, with_for_update=True)
            if (
                current is None
                or current.status != "GENERATING"
                or current.delivery_seq != item.delivery_seq
            ):
                continue
            if current.deadline_at <= now:
                current.status = "GENERATION_FAILED"
                current.payload = FixProposalDraft(
                    status="GENERATION_FAILED",
                    explanation="Истёк срок подготовки предложения. Можно повторить запрос",
                    reason_code="ANALYSIS_BUDGET_EXCEEDED",
                ).as_dict()
                current.lease_token = None
                current.lease_until = None
                handled += 1
                continue
            current.delivery_seq += 1
            current.lease_token = None
            current.lease_until = None
            current.updated_at = now
        await deliver(ctx, current)
        handled += 1
    return handled
