"""Persist actual SDK observations and expose only safe metrics through run-scoped API."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.telemetry import CallTrace, active_trace
from app.database.models import Verification
from app.services.diagnostics import context as diagnostic_context
from app.worker.repository import save_llm_metrics
from tests.agent.test_llm import Answer, _client, _completion

pytestmark = pytest.mark.integration


async def test_real_sdk_metrics_roundtrip(registered, session, database_url) -> None:
    project = (await registered.post("/api/projects", json={"name": "Metrics"})).json()
    project_id, run_id = uuid.UUID(project["id"]), uuid.uuid4()
    session.add(
        Verification(
            id=run_id,
            project_id=project_id,
            status="ENGINE_ERROR",
            execution_status="FAILED",
            engine="TLC",
            business_summary="Fixture",
        )
    )
    await session.commit()
    trace = CallTrace("sha256:fixture", None)
    marker = active_trace.set(trace)
    diagnostic_marker = diagnostic_context.set({"stage": "explain", "build_index": "1"})
    client = _client(
        lambda request: _completion(
            '{"value": 42}',
            usage={
                "prompt_tokens": 10,
                "completion_tokens": 12,
                "total_tokens": 22,
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        )
    )
    try:
        await client.parse(
            Answer,
            system="private-system",
            user="private-requirement",
            prompt_version="fixture",
            attempts=1,
        )
    finally:
        active_trace.reset(marker)
        diagnostic_context.reset(diagnostic_marker)
        await client.aclose()
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    context = SimpleNamespace(verification_id=run_id)
    try:
        await save_llm_metrics(sessions, context, trace.public_rows())
        await save_llm_metrics(sessions, context, trace.public_rows())
        path = f"/api/projects/{project_id}/verifications/{run_id}/llm-metrics"
        response = await registered.get(path)
        assert response.status_code == 200, response.text
        rows = response.json()["items"]
        assert len(rows) == 1
        row = rows[0]
        assert row["stage"] == "explain" and row["build_index"] == 1 and row["attempt"] == 1
        assert row["input_tokens"] == 10 and row["output_tokens"] == 12
        assert row["reasoning_tokens"] == 5 and row["total_tokens"] == 22
        assert row["outcome"] == "SUCCEEDED" and row["duration_ms"] >= 0
        assert "private-system" not in response.text and "private-requirement" not in response.text
        assert "_started" not in response.text
        other = (await registered.post("/api/projects", json={"name": "Other"})).json()
        assert (
            await registered.get(f"/api/projects/{other['id']}/verifications/{run_id}/llm-metrics")
        ).status_code == 404
    finally:
        await engine.dispose()
