"""Exact model selection and invalid trace handling in graph API."""

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import ModelVersion, Verification
from app.domain.behavioral_model import schema_hash
from tests.domain.test_process_graph import model

pytestmark = pytest.mark.integration


async def test_graph_limits_and_trace_model_identity(
    registered: httpx.AsyncClient, session: AsyncSession
) -> None:
    project = (await registered.post("/api/projects", json={"name": "Graph"})).json()
    assert project["feature_capabilities"]["process_graph"]
    project_id, model_id, run_id = uuid.UUID(project["id"]), uuid.uuid4(), uuid.uuid4()
    document = model().model_dump(mode="json")
    session.add(
        ModelVersion(
            id=model_id,
            project_id=project_id,
            version=1,
            source="agent",
            document=document,
            schema_hash=schema_hash(document),
            validation_status="VALID",
        )
    )
    await session.flush()
    session.add(
        Verification(
            id=run_id,
            project_id=project_id,
            model_version_id=model_id,
            status="PROPERTY_VIOLATED",
            execution_status="COMPLETED",
            engine="TLC",
            business_summary="Fixture",
            property_id="P1",
            counterexample={
                "steps": [
                    {"number": 0, "state": {"status": "Created", "approved": False}},
                    {
                        "number": 1,
                        "transition": "Approve",
                        "state": {"status": "Created", "approved": True},
                    },
                ]
            },
        )
    )
    await session.flush()
    base = f"/api/projects/{project_id}"
    graph = await registered.get(f"{base}/models/{model_id}/process-graph")
    assert graph.status_code == 200, graph.text
    assert len(graph.json()["nodes"]) == 4
    assert graph.json()["model_version_id"] == str(model_id)
    assert (
        await registered.get(f"{base}/models/{model_id}/process-graph?max_nodes=501")
    ).status_code == 422
    limited = await registered.get(f"{base}/models/{model_id}/process-graph?max_nodes=1")
    assert limited.json()["truncated"]
    trace_path = f"{base}/verifications/{run_id}/counterexample-graph"
    trace = await registered.get(trace_path)
    assert trace.status_code == 200, trace.text
    assert trace.json()["model_version_id"] == str(model_id)
    record = await session.get(Verification, run_id)
    record.counterexample = {
        "steps": [
            {"number": 0, "state": {"status": "Created", "approved": False}},
            {"number": 1, "transition": "Finish", "state": {"status": "Created", "approved": True}},
        ]
    }
    await session.flush()
    mismatch = await registered.get(trace_path)
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "TRACE_MODEL_MISMATCH"
