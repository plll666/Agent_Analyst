"""SSE must stop delivering after membership revocation."""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import analysis
from app.auth import read_access_token, set_session_cookie
from app.database.models import AuthSession, ProjectMember, User, Verification, VerificationEvent
from app.database.session import session_scope
from app.repositories import users

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("revocation", ["membership", "session", "account"])
async def test_sse_closes_after_revocation(
    registered: httpx.AsyncClient, session: AsyncSession, database_url: str, monkeypatch,
    revocation: str,
) -> None:
    project = (await registered.post("/api/projects", json={"name": "SSE"})).json()
    project_id, run_id = uuid.UUID(project["id"]), uuid.uuid4()
    member = await users.create(
        session, email=f"sse-{uuid.uuid4()}@test.local", password_hash="test"
    )
    cookie_response = Response()
    await set_session_cookie(cookie_response, member.id, session)
    cookie = cookie_response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    identity = read_access_token(cookie)
    assert identity is not None
    session.add(ProjectMember(project_id=project_id, user_id=member.id, role="VIEWER"))
    session.add(
        Verification(
            id=run_id,
            project_id=project_id,
            status="PENDING",
            execution_status="QUEUED",
            engine="TLC",
            business_summary="",
        )
    )
    await session.flush()
    session.add(
        VerificationEvent(
            id=uuid.uuid4(),
            verification_id=run_id,
            seq=1,
            type="run.updated",
            data={"execution_status": "QUEUED"},
            occurred_at=datetime.now(UTC),
        )
    )
    await session.commit()
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(analysis, "session_scope", lambda: session_scope(sessions))

    class Connected:
        headers = {}
        cookies = {"session": cookie}

        async def is_disconnected(self):
            return False

    stream = await analysis.stream_events(project_id, run_id, Connected(), session, member)
    try:
        first = await asyncio.wait_for(anext(stream.body_iterator), 3)
        assert "id: 1" in first
        async with session_scope(sessions) as changed:
            if revocation == "membership":
                membership = await changed.get(ProjectMember, (project_id, member.id))
                await changed.delete(membership)
            elif revocation == "session":
                login = await changed.get(AuthSession, identity.session_id)
                await changed.delete(login)
            else:
                account = await changed.get(User, member.id)
                account.is_active = False
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream.body_iterator), 3)
    finally:
        await stream.body_iterator.aclose()
        await engine.dispose()
