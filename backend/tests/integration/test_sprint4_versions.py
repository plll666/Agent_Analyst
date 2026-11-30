"""Sprint 4 version conflicts and immutable history."""

import hashlib

import httpx
import pytest

pytestmark = pytest.mark.integration


async def test_version_conflict_repeat_and_restore(registered: httpx.AsyncClient) -> None:
    project = await registered.post("/api/projects", json={"name": "Versions"})
    path = f"/api/projects/{project.json()['id']}/requirements"
    first = await registered.post(path, json={"raw_text": "Первый 😀"})
    assert first.status_code == 201, first.text
    initial = first.json()
    assert initial["text_sha256"] == hashlib.sha256("Первый 😀".encode()).hexdigest()
    assert initial["parent_requirement_id"] is None
    repeat = await registered.post(
        path, json={"raw_text": "Первый 😀", "base_requirement_id": initial["id"]}
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["id"] == initial["id"]
    conflict = await registered.post(path, json={"raw_text": "Первый 😀"})
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["context"]["current_requirement_id"] == initial["id"]
    second = await registered.post(
        path, json={"raw_text": "Второй", "base_requirement_id": initial["id"]}
    )
    assert second.status_code == 201, second.text
    assert second.json()["parent_requirement_id"] == initial["id"]
    stale = await registered.post(
        path, json={"raw_text": "Третий", "base_requirement_id": initial["id"]}
    )
    assert stale.status_code == 409
    restored = await registered.post(
        f"{path}/{initial['id']}/restore", json={"base_requirement_id": second.json()["id"]}
    )
    assert restored.status_code == 201, restored.text
    assert restored.json()["origin"] == "RESTORE"
    assert restored.json()["restored_from_id"] == initial["id"]
    history = (await registered.get(path)).json()["items"]
    assert len(history) == 3
    assert [item["version"] for item in history] == [3, 2, 1]
    assert history[-1]["raw_text"] == "Первый 😀"


async def test_concurrent_saves_have_one_winner(database_url: str) -> None:
    import asyncio
    import uuid

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.errors import ApiError
    from app.repositories import projects, users

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as session:
            owner = await users.create(
                session, email=f"race-{uuid.uuid4()}@example.com", password_hash="test"
            )
            project = await projects.create(session, owner_id=owner.id, name="Race")
            first = await projects.add_requirement_version(session, project.id, raw_text="Base")
            await session.commit()

        async def save(text: str) -> int:
            async with sessions() as session:
                try:
                    await projects.add_requirement_version(
                        session, project.id, raw_text=text, base_requirement_id=first.id
                    )
                    await session.commit()
                    return 201
                except ApiError as error:
                    await session.rollback()
                    return error.status_code

        assert sorted(await asyncio.gather(save("A"), save("B"))) == [201, 409]
    finally:
        await engine.dispose()
