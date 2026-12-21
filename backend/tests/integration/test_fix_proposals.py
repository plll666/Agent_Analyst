"""Suggested edits cross HTTP, durable jobs, TLC and revision acceptance."""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from arq import Worker
from arq.connections import RedisSettings, create_pool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import queue
from app.agent.fake_provider import DeterministicFakeProvider
from app.api import analysis, fix_proposals
from app.database.models import FixProposal, ModelVersion, Requirement, Verification
from app.repositories import runs
from app.worker import main as worker_main
from app.worker.artifacts import LocalArtifactStore
from app.worker.model_checker import EngineSettings, ModelChecker
from app.worker.proposals import automatically_request, generate_proposal, sweep_proposals
from tests.worker.support import requires_java

pytestmark = pytest.mark.integration
TEXT = (
    "Заявка после согласования может быть исполнена. "
    "Пользователь может отменить заявку до исполнения."
)


@requires_java
async def test_automatic_fix_full_lifecycle(
    registered, session, database_url, monkeypatch, tmp_path
):
    redis_url = os.environ.get("TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Set TEST_REDIS_URL")
    monkeypatch.setenv("LLM_BASE_URL", "https://fake-llm.local/v1")
    monkeypatch.setenv("LLM_MODEL", "fake-analyst-1")
    monkeypatch.setenv("LLM_API_KEY", "test-only")
    monkeypatch.setenv("LLM_REASONING_ADAPTER", "auto")
    provider = DeterministicFakeProvider()
    monkeypatch.setattr(
        worker_main, "OpenAILLMClient", lambda settings: provider.llm_client(settings=settings)
    )
    pool = await create_pool(
        RedisSettings.from_dsn(redis_url), default_queue_name=f"fix-test:{uuid.uuid4()}"
    )
    monkeypatch.setattr(queue, "_pool", pool)
    monkeypatch.setattr(analysis, "enqueue_analysis", queue.enqueue_analysis)
    monkeypatch.setattr(fix_proposals, "enqueue_analysis", queue.enqueue_analysis)
    monkeypatch.setattr(fix_proposals, "enqueue_proposal", queue.enqueue_proposal)
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    ctx = {
        "db_sessionmaker": sessions,
        "llm_client": provider.llm_client(),
        "model_checker": ModelChecker(EngineSettings.from_env()),
        "artifact_store": LocalArtifactStore(tmp_path / "tlc"),
        "proposal_client_factory": lambda settings: provider.llm_client(settings=settings),
    }
    workers = []

    async def drain(count):
        worker = Worker(
            functions=[worker_main.run_analysis, generate_proposal],
            redis_pool=pool,
            queue_name=pool.default_queue_name,
            ctx=ctx,
            burst=True,
            max_burst_jobs=count,
            max_jobs=1,
            handle_signals=False,
            poll_delay=0.05,
        )
        workers.append(worker)
        await asyncio.wait_for(worker.async_run(), timeout=100)
        assert worker.jobs_failed == 0
        assert 1 <= worker.jobs_complete <= count

    try:
        project = (await registered.post("/api/projects", json={"name": "Fix lifecycle"})).json()
        pid = uuid.UUID(project["id"])
        base = f"/api/projects/{pid}"
        requirement = (
            await registered.post(f"{base}/requirements", json={"raw_text": TEXT})
        ).json()
        response = await registered.post(f"{base}/analyses", json={"force_recompute": True})
        assert response.status_code == 201, response.text
        source_id = response.json()["id"]
        await drain(1)
        await drain(1)
        source = (await registered.get(f"{base}/verifications/{source_id}")).json()
        assert source["status"] == "PROPERTY_VIOLATED", source
        assert source["root_cause"] == "REQUIREMENT_ERROR"
        items = (
            await registered.get(f"{base}/fix-proposals?source_verification_id={source_id}")
        ).json()["items"]
        assert len(items) == 1
        proposal = items[0]
        assert proposal["status"] == "READY", proposal
        assert proposal["edits"] and "сбрасывать согласование" in proposal["candidate_text"]
        assert proposal["can_accept"] is False
        assert (await registered.get(f"{base}/requirements")).json()["items"][0][
            "id"
        ] == requirement["id"]
        path = f"{base}/fix-proposals/{proposal['id']}"
        premature = await registered.post(
            path + "/accept", json={"base_requirement_id": requirement["id"]}
        )
        assert premature.status_code == 409
        headers = {"Idempotency-Key": str(uuid.uuid4())}
        validation = await registered.post(
            path + "/validate", json={"reasoning": None}, headers=headers
        )
        assert validation.status_code == 201, validation.text
        assert validation.json()["input_kind"] == "FIX_CANDIDATE"
        assert validation.json()["fix_proposal_id"] == proposal["id"]
        replay = await registered.post(
            path + "/validate", json={"reasoning": None}, headers=headers
        )
        assert replay.json() == validation.json()
        repeated = await registered.post(path + "/validate", json={"reasoning": True})
        assert repeated.json()["id"] == validation.json()["id"]
        await drain(1)
        checked = (await registered.get(path)).json()
        assert checked["status"] == "VALIDATED", checked
        assert checked["can_accept"] is True, checked
        assert checked["intent_review"]["status"] == "PRESERVED"
        revision_headers = {"Idempotency-Key": str(uuid.uuid4())}
        revision_body = {
            "candidate_text": proposal["candidate_text"] + " Уточнение пользователя.",
            "base_candidate_sha256": proposal["candidate_sha256"],
        }
        revision = await registered.post(
            path + "/revisions", json=revision_body, headers=revision_headers
        )
        assert revision.status_code == 201, revision.text
        child = revision.json()
        assert child["id"] != proposal["id"]
        assert child["parent_proposal_id"] == proposal["id"]
        assert child["status"] == "READY"
        assert child["validation_verification_id"] is None
        assert child["can_accept"] is False and child["intent_review"] is None
        replay = await registered.post(
            path + "/revisions", json=revision_body, headers=revision_headers
        )
        assert replay.json() == child
        parent_after = (await registered.get(path)).json()
        assert parent_after["can_accept"] is True
        assert parent_after["candidate_text"] == proposal["candidate_text"]
        assert parent_after["validation_verification_id"] == validation.json()["id"]
        child_path = f"{base}/fix-proposals/{child['id']}"
        assert (
            await registered.post(
                child_path + "/accept", json={"base_requirement_id": requirement["id"]}
            )
        ).status_code == 409
        checked_child = await registered.post(child_path + "/validate", json={})
        assert checked_child.status_code == 201, checked_child.text
        assert checked_child.json()["fix_proposal_id"] == child["id"]
        await drain(1)
        child_out = (await registered.get(child_path)).json()
        assert child_out["status"] == "VALIDATED" and child_out["can_accept"] is True, child_out
        assert (await registered.get(path)).json()["candidate_text"] == proposal["candidate_text"]
        vid = validation.json()["id"]
        candidate_run = (await registered.get(f"{base}/verifications/{vid}")).json()
        assert candidate_run["status"] == "PROPERTY_HOLDS", candidate_run
        await session.rollback()
        latest = await runs.latest_model_version(session, pid, uuid.UUID(project["owner_id"]))
        assert str(latest.id) == source["model_version_id"]
        candidate_model = await session.get(
            ModelVersion, uuid.UUID(candidate_run["model_version_id"])
        )
        assert str(candidate_model.fix_proposal_id) == proposal["id"]
        record = await session.get(FixProposal, uuid.UUID(proposal["id"]))
        original_outcome = record.validation_outcome
        record.validation_outcome = {
            **original_outcome,
            "intent_review": {"status": "CHANGED", "explanation": "Rule weakened"},
        }
        await session.commit()
        blocked = await registered.post(
            path + "/accept", json={"base_requirement_id": requirement["id"]}
        )
        assert blocked.status_code == 409
        record.validation_outcome = original_outcome
        await session.commit()
        accepted = await registered.post(
            path + "/accept", json={"base_requirement_id": requirement["id"]}
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["raw_text"] == proposal["candidate_text"]
        assert accepted.json()["version"] == 2
        assert accepted.json()["origin"] == "FIX_ACCEPTED"
        again = await registered.post(
            path + "/accept", json={"base_requirement_id": requirement["id"]}
        )
        assert again.json()["id"] == accepted.json()["id"]
        versions = (await registered.get(f"{base}/requirements")).json()["items"]
        assert len(versions) == 2
        assert (
            next(item for item in versions if item["id"] == requirement["id"])["raw_text"] == TEXT
        )
        assert (await registered.get(f"{base}/verifications/{source_id}")).json()[
            "status"
        ] == "PROPERTY_VIOLATED"
    finally:
        for worker in workers:
            await worker.close()
        await ctx["llm_client"].aclose()
        await pool.aclose()
        await engine.dispose()


async def test_proposal_permissions_stale_and_recovery(
    registered, session, database_url, monkeypatch
):
    from app.agent.fix_proposals import FixProposalDraft, TextEdit, apply_text_edits
    from tests.domain.case_examples import CASE_RESULT_VIOLATED
    from tests.worker.support import acceptance_model

    monkeypatch.setenv("LLM_API_KEY", "test-only")
    monkeypatch.setenv("LLM_BASE_URL", "https://fake-llm.local/v1")
    monkeypatch.setenv("LLM_MODEL", "fake-analyst-1")

    async def no_delivery(*_args, **_kwargs):
        raise ConnectionError("Queue unavailable")

    monkeypatch.setattr(fix_proposals, "enqueue_proposal", no_delivery)
    project = (await registered.post("/api/projects", json={"name": "Fix permissions"})).json()
    pid = uuid.UUID(project["id"])
    base = f"/api/projects/{pid}"
    requirement = (await registered.post(f"{base}/requirements", json={"raw_text": TEXT})).json()
    mid, vid = uuid.uuid4(), uuid.uuid4()
    session.add(
        ModelVersion(
            id=mid,
            project_id=pid,
            version=1,
            source="agent",
            requirement_id=uuid.UUID(requirement["id"]),
            document=acceptance_model(False),
            schema_hash="a" * 64,
            validation_status="VALID",
        )
    )
    await session.flush()
    session.add(
        Verification(
            id=vid,
            project_id=pid,
            requirement_id=uuid.UUID(requirement["id"]),
            model_version_id=mid,
            status="PROPERTY_VIOLATED",
            execution_status="COMPLETED",
            engine="TLC",
            property_id="P2",
            counterexample=CASE_RESULT_VIOLATED["counterexample"],
            root_cause="MISSING_RULE",
            business_summary="Violation",
        )
    )
    await session.commit()
    create_path = f"{base}/verifications/{vid}/fix-proposals"
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    response = await registered.post(create_path, json={}, headers=headers)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "GENERATING"
    assert (await registered.post(create_path, json={}, headers=headers)).json() == response.json()
    identifier = uuid.UUID(response.json()["id"])
    record = await session.get(FixProposal, identifier)
    record.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    record.updated_at = datetime.now(UTC) - timedelta(seconds=15)
    await session.commit()
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    class MissingJobPool:
        async def exists(self, *_args):
            return False

        async def zscore(self, *_args):
            return None

    try:
        await sweep_proposals({"db_sessionmaker": sessions, "redis": MissingJobPool()})
        await session.refresh(record)
        assert record.status == "GENERATION_FAILED"
        await automatically_request({"db_sessionmaker": sessions}, vid)
        await session.refresh(record)
        assert record.status == "GENERATION_FAILED"
        edits = (
            TextEdit(
                start=len(TEXT), end=len(TEXT), original_text="", replacement_text=" Новое правило."
            ),
        )
        text, digest = apply_text_edits(TEXT, edits)
        record.payload = FixProposalDraft(
            status="READY",
            edits=edits,
            candidate_text=text,
            candidate_sha256=digest,
            explanation="Fix",
        ).as_dict()
        record.status = "READY"
        await session.commit()
        path = f"{base}/fix-proposals/{identifier}"
        different_project = (await registered.post("/api/projects", json={"name": "Other"})).json()[
            "id"
        ]
        assert (
            await registered.get(f"/api/projects/{different_project}/fix-proposals/{identifier}")
        ).status_code == 404
        assert (
            await registered.post(
                f"/api/projects/{different_project}/fix-proposals/{identifier}/reject", json={}
            )
        ).status_code == 404
        changed = await registered.post(
            f"{base}/requirements",
            json={"raw_text": TEXT + " Другая версия.", "base_requirement_id": requirement["id"]},
        )
        assert changed.status_code == 201
        assert (await registered.get(path)).json()["is_stale"] is True
        assert (await registered.post(path + "/validate", json={})).status_code == 409
        assert (await registered.post(path + "/reject", json={})).json()["status"] == "REJECTED"
        assert (await generate_proposal({"db_sessionmaker": sessions}, str(identifier))).startswith(
            "SKIPPED"
        )
        record.status = "READY"
        record.payload = {**record.payload, "candidate_text": "tampered"}
        await session.commit()
        source = await session.get(Requirement, uuid.UUID(requirement["id"]))
        from app.errors import ApiError
        from app.services.proposals import verified_candidate

        with pytest.raises(ApiError, match="Кандидат"):
            verified_candidate(record, source)
        rows = list(await session.scalars(select(FixProposal).where(FixProposal.project_id == pid)))
        assert len(rows) == 1
    finally:
        await engine.dispose()
