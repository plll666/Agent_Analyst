import uuid
from datetime import UTC, datetime

import pytest

from app.repositories import runs

pytestmark = pytest.mark.integration


async def test_history_pages_keep_order_when_new_items_arrive(registered, session):
    project = (await registered.post("/api/projects", json={"name": "History"})).json()
    base = f"/api/projects/{project['id']}"
    parent = None
    versions = []
    for number in range(1, 7):
        response = await registered.post(
            base + "/requirements",
            json={
                "raw_text": f"Правило {number}",
                "base_requirement_id": parent,
            },
        )
        assert response.status_code == 201, response.text
        parent = response.json()["id"]
        versions.append(parent)
    first = (await registered.get(base + "/requirements?limit=2")).json()
    assert [item["version"] for item in first["items"]] == [6, 5]
    assert first["next_cursor"] == "5"
    await registered.post(
        base + "/requirements", json={"raw_text": "Правило 7", "base_requirement_id": parent}
    )
    second = (await registered.get(base + "/requirements?limit=2&before=5")).json()
    assert [item["version"] for item in second["items"]] == [4, 3]
    last = (await registered.get(base + "/requirements?limit=2&before=3")).json()
    assert [item["version"] for item in last["items"]] == [2, 1]
    assert last["next_cursor"] is None
    assert (await registered.get(f"/api/requirements/{versions[0]}")).json()[
        "raw_text"
    ] == "Правило 1"

    pid = uuid.UUID(project["id"])
    models = []
    checks = []
    timestamp = datetime.now(UTC)
    for number in range(1, 6):
        model = await runs.create_model_version(
            session,
            pid,
            version=number,
            source="manual",
            document={},
            schema_hash="test",
            validation_status="VALID",
        )
        models.append(str(model.id))
        run = await runs.create_pending_verification(
            session,
            project_id=pid,
            model_version_id=model.id,
            engine="TLC",
            requirement_id=uuid.UUID(parent),
        )
        run.created_at = timestamp
        run.execution_status = "CANCELLED"
        run.status = "CANCELLED"
        run.business_summary = "Анализ отменён пользователем"
        await session.flush()
        checks.append(str(run.id))
    await session.commit()
    page = (await registered.get(base + "/models?limit=2")).json()
    assert [item["id"] for item in page["items"]] == models[::-1][:2]
    assert page["next_cursor"] == "4"
    page = (await registered.get(base + "/models?limit=2&before=4")).json()
    assert [item["id"] for item in page["items"]] == models[::-1][2:4]
    assert (await registered.get(base + f"/models/{models[0]}")).json()["id"] == models[0]

    collected = []
    cursor = None
    while True:
        params = {"limit": 2}
        if cursor:
            params["before"] = cursor
        response = await registered.get(base + "/verifications", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        collected.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert collected == sorted(checks, reverse=True)
    assert len(set(collected)) == 5
    assert (await registered.get(base + "/verifications?limit=101")).status_code == 422
    assert (await registered.get(base + "/requirements?before=0")).status_code == 422


async def test_history_cursor_cannot_reference_another_project(registered, session):
    projects = [
        (await registered.post("/api/projects", json={"name": name})).json() for name in ["A", "B"]
    ]
    run = await runs.create_pending_verification(
        session, project_id=uuid.UUID(projects[0]["id"]), model_version_id=None, engine="TLC"
    )
    await session.commit()
    response = await registered.get(
        f"/api/projects/{projects[1]['id']}/verifications?before={run.id}"
    )
    assert response.status_code == 422
