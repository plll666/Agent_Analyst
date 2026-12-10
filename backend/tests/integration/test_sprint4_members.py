"""Team authorization including direct IDs and role revocation."""

import uuid

import httpx
import pytest

from app.main import app

pytestmark = pytest.mark.integration


async def test_team_roles_and_revocation(registered: httpx.AsyncClient) -> None:
    project = (await registered.post("/api/projects", json={"name": "Team"})).json()
    path = f"/api/projects/{project['id']}"
    assert project["my_role"] == "OWNER"
    assert project["permissions"]["manage_members"]
    first = (await registered.post(f"{path}/requirements", json={"raw_text": "Base"})).json()
    email = f"editor-{uuid.uuid4()}@example.com"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as teammate:
        signup = await teammate.post(
            "/api/auth/register",
            json={"email": email, "password": "correct-horse", "display_name": "Editor"},
        )
        assert signup.status_code == 201, signup.text
        assert (await teammate.get(path)).status_code == 403
        added = await registered.post(
            f"{path}/members", json={"email": email.upper(), "role": "EDITOR"}
        )
        assert added.status_code == 201, added.text
        target = added.json()["user_id"]
        assert (await teammate.get(path)).json()["my_role"] == "EDITOR"
        assert len((await teammate.get("/api/projects")).json()["items"]) == 1
        assert (await teammate.get(f"/api/requirements/{first['id']}")).status_code == 200
        saved = await teammate.post(
            f"{path}/requirements", json={"raw_text": "Edited", "base_requirement_id": first["id"]}
        )
        assert saved.status_code == 201, saved.text
        assert saved.json()["created_by"]["id"] == target
        assert (await teammate.patch(path, json={"name": "Forbidden"})).status_code == 403
        assert (
            await teammate.post(f"{path}/members", json={"email": email, "role": "VIEWER"})
        ).status_code == 403
        changed = await registered.patch(f"{path}/members/{target}", json={"role": "VIEWER"})
        assert changed.status_code == 200
        assert (await teammate.get(f"{path}/requirements")).status_code == 200
        for suffix, body in (
            ("requirements", {"raw_text": "No"}),
            ("analyses", {}),
            ("verifications", {}),
            (f"analyses/{uuid.uuid4()}/cancel", {}),
        ):
            denied = await teammate.post(f"{path}/{suffix}", json=body)
            assert denied.status_code == 403, denied.text
        denied_import = await teammate.post(
            f"{path}/requirement-imports", files={"file": ("a.txt", b"Text", "text/plain")}
        )
        assert denied_import.status_code == 403
        removed = await registered.delete(f"{path}/members/{target}")
        assert removed.status_code == 204
        assert (await teammate.get(path)).status_code == 403
        assert (await teammate.get(f"/api/requirements/{first['id']}")).status_code == 403
        assert not (await teammate.get("/api/projects")).json()["items"]
    owner = (await registered.get(f"{path}/members")).json()["items"][0]
    assert (await registered.delete(f"{path}/members/{owner['user_id']}")).status_code == 409
