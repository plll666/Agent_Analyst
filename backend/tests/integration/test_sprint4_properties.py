"""Per-property history keeps model order, artifact links and exact selection."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import Artifact, ModelVersion, PropertyResult, Verification
from app.domain.verification import VerificationResult
from app.worker.repository import save_property_result
from tests.domain.test_process_graph import model

pytestmark = pytest.mark.integration


async def test_property_history_order_and_selection(registered, session, database_url) -> None:
    project = (await registered.post("/api/projects", json={"name": "Properties"})).json()
    project_id, model_id, run_id = uuid.UUID(project["id"]), uuid.uuid4(), uuid.uuid4()
    document = model().model_dump(mode="json")
    document["properties"].insert(0, {**document["properties"][0], "id": "P10"})
    session.add(
        ModelVersion(
            id=model_id,
            project_id=project_id,
            version=1,
            source="agent",
            document=document,
            schema_hash="a" * 64,
            validation_status="VALID",
        )
    )
    await session.flush()
    session.add(
        Verification(
            id=run_id,
            project_id=project_id,
            model_version_id=model_id,
            status="PROPERTY_HOLDS",
            execution_status="COMPLETED",
            engine="TLC",
            business_summary="Fixture",
        )
    )
    await session.commit()
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    context = SimpleNamespace(
        verification_id=run_id, project_id=project_id, model_version_id=model_id
    )
    try:
        for property_id in ("P1", "P10", "P1"):
            await save_property_result(
                sessions,
                context,
                0,
                property_id,
                property_id,
                VerificationResult(status="PROPERTY_HOLDS", engine="TLC", property_id=property_id),
            )
        artifact_id = uuid.uuid4()
        session.add(
            Artifact(
                id=artifact_id,
                project_id=project_id,
                model_version_id=model_id,
                verification_id=run_id,
                kind="tla_spec",
                build_index=0,
                property_id="P1",
                storage_uri="intentionally-unavailable.tla",
                sha256="0" * 64,
                size_bytes=0,
            )
        )
        await session.commit()
        base = f"/api/projects/{project_id}/verifications/{run_id}"
        response = await registered.get(f"{base}/property-results")
        assert response.status_code == 200, response.text
        rows = response.json()["items"]
        assert [row["property_id"] for row in rows] == ["P10", "P1"]
        assert rows[1]["artifact_ids"] == [str(artifact_id)]
        assert all(row["model_version_id"] == str(model_id) for row in rows)
        assert len(rows) == 2
        ambiguous = await registered.get(f"{base}/counterexample-graph")
        assert ambiguous.status_code == 422
        chosen = await registered.get(
            f"{base}/counterexample-graph?property_result_id={rows[0]['id']}"
        )
        assert chosen.status_code == 200
        assert chosen.json()["property_id"] == "P10" and chosen.json()["nodes"] == []
        assert (
            await registered.get(f"{base}/counterexample-graph?property_result_id={uuid.uuid4()}")
        ).status_code == 404
        assert (
            await registered.get(
                f"/api/projects/{project_id}/verifications/{uuid.uuid4()}/property-results"
            )
        ).status_code == 404
        assert (
            len(
                list(
                    await session.scalars(
                        select(PropertyResult).where(PropertyResult.verification_id == run_id)
                    )
                )
            )
            == 2
        )
    finally:
        await engine.dispose()
