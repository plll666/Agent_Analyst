"""HTTP submission through real Redis/arq and TLC, with PostgreSQL reports."""

import asyncio
import hashlib
import os
import uuid

import pytest
from arq import Worker
from arq.connections import RedisSettings, create_pool
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import queue
from app.agent.explainer import AgentExplanation
from app.api import analysis
from app.database.models import ModelVersion
from app.domain.behavioral_model import BehavioralModel, schema_hash
from app.domain.verification import VerificationExplanation
from app.worker import main as worker_main
from app.worker.artifacts import LocalArtifactStore
from app.worker.main import check_behavior
from app.worker.model_checker import EngineSettings, ModelChecker
from tests.worker.support import acceptance_model, requires_java

pytestmark = pytest.mark.integration


@requires_java
@pytest.mark.parametrize("explanation_enabled", [False, True])
async def test_http_queue_tlc_reports(
    registered, session, database_url, monkeypatch, tmp_path, explanation_enabled
):
    redis_url = os.environ.get("TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Set TEST_REDIS_URL to an isolated test Redis")
    pool = await create_pool(
        RedisSettings.from_dsn(redis_url), default_queue_name=f"sprint4-e2e:{uuid.uuid4()}"
    )
    monkeypatch.setattr(queue, "_pool", pool)
    monkeypatch.setattr(analysis, "enqueue_check", queue.enqueue_check)
    observed = {}
    if explanation_enabled:
        monkeypatch.setenv("LLM_BASE_URL", "https://fixture.invalid/v1")
        monkeypatch.setenv("LLM_MODEL", "fixture-model")
        monkeypatch.setenv("LLM_API_KEY", "test-only")
        monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "17")
        monkeypatch.setenv("LLM_MAX_ATTEMPTS", "2")

        class ExplanationClient:
            def __init__(self, settings):
                observed["settings"] = settings

            async def aclose(self):
                observed["closed"] = True

        async def explain(_client, **kwargs):
            observed["attempts"] = kwargs["attempts"]
            return AgentExplanation(
                explanation=VerificationExplanation(business_summary="Fixture explanation"),
                related_requirements=(),
            )

        monkeypatch.setattr(worker_main, "OpenAILLMClient", ExplanationClient)
        monkeypatch.setattr(worker_main, "explain_result", explain)
    else:
        monkeypatch.delenv("LLM_API_KEY", raising=False)
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    worker = Worker(
        functions=[check_behavior],
        redis_pool=pool,
        queue_name=pool.default_queue_name,
        ctx={
            "db_sessionmaker": sessions,
            "model_checker": ModelChecker(EngineSettings.from_env()),
            "artifact_store": LocalArtifactStore(tmp_path / "tlc"),
        },
        burst=True,
        max_burst_jobs=1,
        max_jobs=1,
        handle_signals=False,
        poll_delay=0.05,
    )
    try:
        project = (await registered.post("/api/projects", json={"name": "Queue TLC"})).json()
        pid, mid = uuid.UUID(project["id"]), uuid.uuid4()
        requirement = (
            await registered.post(
                f"/api/projects/{pid}/requirements",
                json={"raw_text": "Отменённую заявку нельзя исполнять"},
            )
        ).json()
        document = BehavioralModel.model_validate(acceptance_model(False)).model_dump(mode="json")
        session.add(
            ModelVersion(
                id=mid,
                project_id=pid,
                version=1,
                requirement_id=uuid.UUID(requirement["id"]),
                source="agent",
                document=document,
                schema_hash=schema_hash(document),
                validation_status="VALID",
            )
        )
        await session.commit()
        headers = {"Idempotency-Key": str(uuid.uuid4())}
        submitted = await registered.post(f"/api/projects/{pid}/verifications", headers=headers)
        assert submitted.status_code == 201, submitted.text
        vid = submitted.json()["id"]
        assert submitted.json()["execution_status"] == "QUEUED"
        repeated = await registered.post(f"/api/projects/{pid}/verifications", headers=headers)
        assert repeated.json()["id"] == vid
        assert await pool.zcard(pool.default_queue_name) == 1
        monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "99")
        monkeypatch.setenv("LLM_MAX_ATTEMPTS", "9")
        await asyncio.wait_for(worker.async_run(), timeout=60)
        assert worker.jobs_complete == 1 and worker.jobs_failed == 0
        root = f"/api/projects/{pid}/verifications/{vid}"
        finished = (await registered.get(root)).json()
        assert finished["execution_status"] == "COMPLETED", finished
        assert finished["status"] == "PROPERTY_VIOLATED", finished
        assert finished["model_version_id"] == str(mid)
        if explanation_enabled:
            assert observed["settings"].timeout_seconds == 17
            assert observed["settings"].max_attempts == 2
            assert observed["attempts"] == 2 and observed["closed"]
            assert finished["business_summary"] == "Fixture explanation"
        properties = (await registered.get(root + "/property-results")).json()["items"]
        assert len(properties) == 1
        assert properties[0]["result"]["counterexample"]["steps"]
        artifacts = (await registered.get(root + "/artifacts")).json()["items"]
        assert len(artifacts) == 3
        assert set(properties[0]["artifact_ids"]) == {item["id"] for item in artifacts}
        for item in artifacts:
            response = await registered.get(root + f"/artifacts/{item['id']}/file")
            assert response.status_code == 200, response.text
            assert hashlib.sha256(response.content).hexdigest() == item["sha256"]
        events = (await registered.get(root + "/events")).json()["items"]
        assert any(event["type"] == "stage.updated" for event in events)
        assert any(event["type"] == "run.finished" for event in events)
        replay = await registered.post(f"/api/projects/{pid}/verifications", headers=headers)
        assert replay.json() == submitted.json()
        assert await pool.zcard(pool.default_queue_name) == 0
    finally:
        await worker.close()
        await pool.aclose()
        await engine.dispose()
