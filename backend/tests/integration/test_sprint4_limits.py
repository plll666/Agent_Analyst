"""Project capacity counts new work, not HTTP replay or cache joins."""

import uuid

import httpx
import pytest

from app.api import analysis
from app.config import get_settings

pytestmark = pytest.mark.integration


async def test_project_limit_replay_join_and_cancel(
    registered: httpx.AsyncClient, monkeypatch
) -> None:
    monkeypatch.setenv("PROJECT_MAX_ACTIVE_RUNS", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(analysis, "_assert_llm_configured", lambda: None)
    project = (await registered.post("/api/projects", json={"name": "Limits"})).json()
    base = f"/api/projects/{project['id']}"
    assert (
        await registered.post(f"{base}/requirements", json={"raw_text": "Rule"})
    ).status_code == 201
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    first = await registered.post(
        f"{base}/analyses", json={"force_recompute": True}, headers=headers
    )
    assert first.status_code == 201, first.text
    replay = await registered.post(
        f"{base}/analyses", json={"force_recompute": True}, headers=headers
    )
    assert replay.status_code == 201 and replay.json()["id"] == first.json()["id"]
    joined = await registered.post(f"{base}/analyses", json={})
    assert joined.status_code == 200 and joined.json()["submission"]["mode"] == "IN_PROGRESS"
    limited = await registered.post(f"{base}/analyses", json={"force_recompute": True})
    assert limited.status_code == 429, limited.text
    assert limited.headers["retry-after"] == "5"
    assert limited.json()["detail"]["context"] == {"limit": 1, "active": 1}
    assert (
        await registered.post(f"{base}/analyses/{first.json()['id']}/cancel")
    ).status_code == 200
    assert (
        await registered.post(f"{base}/analyses", json={"force_recompute": True})
    ).status_code == 201


async def test_limited_clarification_rolls_back_new_requirement(
    registered, session, monkeypatch
) -> None:
    from app.database.models import Verification

    monkeypatch.setenv("PROJECT_MAX_ACTIVE_RUNS", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(analysis, "_assert_llm_configured", lambda: None)
    project = (await registered.post("/api/projects", json={"name": "Clarification limit"})).json()
    base = f"/api/projects/{project['id']}"
    requirement = (await registered.post(f"{base}/requirements", json={"raw_text": "Rule"})).json()
    first = (await registered.post(f"{base}/analyses", json={})).json()
    row = await session.get(Verification, uuid.UUID(first["id"]))
    row.status = "PROPERTY_VIOLATED"
    row.execution_status = "COMPLETED"
    row.property_id = "P1"
    row.business_summary = "Fixture"
    row.counterexample = {"steps": [{"number": 0, "state": {"flag": True}}]}
    row.question = "Clarify?"
    row.root_cause = "REQUIREMENT_ERROR"
    await session.commit()
    blocker = await registered.post(f"{base}/analyses", json={"force_recompute": True})
    assert blocker.status_code == 201
    rejected = await registered.post(
        f"{base}/analyses/{first['id']}/answer",
        json={"answer": "Clarified", "base_requirement_id": requirement["id"]},
    )
    assert rejected.status_code == 429, rejected.text
    versions = (await registered.get(f"{base}/requirements")).json()["items"]
    assert len(versions) == 1
    assert versions[0]["id"] == requirement["id"] and versions[0]["is_current"]
