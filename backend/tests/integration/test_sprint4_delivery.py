"""Commit/enqueue failure and HTTP replay preserve one logical task."""

import uuid

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import analysis
from app.agent.capabilities import ReasoningCapability
from app.database.models import HttpOperation, RunDelivery, Verification

pytestmark = pytest.mark.integration


async def test_redis_failure_and_http_replay(
    registered: httpx.AsyncClient, session: AsyncSession, monkeypatch
) -> None:
    monkeypatch.setattr(analysis, "_assert_llm_configured", lambda: None)

    async def supported(_reasoning):
        return ReasoningCapability(None)

    attempts = []

    async def unavailable(identifier, **kwargs):
        attempts.append(identifier)
        raise ConnectionError("Test Redis outage")

    monkeypatch.setattr(analysis, "_assert_reasoning_supported", supported)
    monkeypatch.setattr(analysis, "enqueue_analysis", unavailable)
    project = (await registered.post("/api/projects", json={"name": "Outbox"})).json()
    base = f"/api/projects/{project['id']}"
    requirement = await registered.post(f"{base}/requirements", json={"raw_text": "Rule"})
    assert requirement.status_code == 201
    key = str(uuid.uuid4())
    headers = {"Idempotency-Key": key}
    body = {"force_recompute": True}
    created = await registered.post(f"{base}/analyses", json=body, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json()["execution_status"] == "QUEUED"
    replay = await registered.post(f"{base}/analyses", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json() == created.json()
    assert len(attempts) == 1
    conflict = await registered.post(
        f"{base}/analyses", json={"force_recompute": False}, headers=headers
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"
    delivery = await session.get(RunDelivery, uuid.UUID(created.json()["id"]))
    assert delivery.task_name == "run_analysis"
    assert delivery.payload == {"reasoning": None}
    assert (
        await session.scalar(
            select(func.count())
            .select_from(HttpOperation)
            .where(HttpOperation.project_id == uuid.UUID(project["id"]))
        )
        == 1
    )
    assert (
        await session.scalar(
            select(func.count())
            .select_from(Verification)
            .where(Verification.project_id == uuid.UUID(project["id"]))
        )
        == 1
    )

    resource_path = f"{base}/verifications/{created.json()['id']}"
    resource = (await registered.get(resource_path)).json()
    assert resource["created_by"]["display_name"] == "Анна"
    assert resource["freshness"]["requirement"] == "CURRENT"
    assert resource["freshness"]["configuration"] == "MATCH"
    changed = await registered.post(
        f"{base}/requirements",
        json={"raw_text": "Changed", "base_requirement_id": requirement.json()["id"]},
    )
    assert changed.status_code == 201
    resource = (await registered.get(resource_path)).json()
    assert resource["freshness"]["requirement"] == "PREVIOUS"
    assert resource["freshness"]["configuration"] == "MATCH"
    monkeypatch.setenv("LLM_CONFIGURATION_VERSION", "new")
    resource = (await registered.get(resource_path)).json()
    assert resource["freshness"]["requirement"] == "PREVIOUS"
    assert resource["freshness"]["configuration"] == "DIFFERENT"
