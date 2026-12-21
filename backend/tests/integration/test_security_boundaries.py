"""Session revocation and authorization before consuming uploaded bytes."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import formparsers

from app.auth import read_access_token
from app.config import get_settings
from app.database.models import AuthSession

pytestmark = pytest.mark.integration


async def project(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/projects", json={"name": "Security checks"})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def test_logout_revokes_copied_cookie_without_revoking_another_login(
    registered: httpx.AsyncClient,
) -> None:
    first = registered.cookies.get("session")
    email = (await registered.get("/api/auth/me")).json()["email"]
    login = await registered.post(
        "/api/auth/login", json={"email": email, "password": "correct-horse"}
    )
    assert login.status_code == 200
    second = registered.cookies.get("session")
    assert first != second
    assert (await registered.post("/api/auth/logout")).status_code == 204
    assert (
        await registered.get("/api/auth/me", headers={"Cookie": f"session={second}"})
    ).status_code == 401
    assert (
        await registered.get("/api/auth/me", headers={"Cookie": f"session={first}"})
    ).status_code == 200
    assert (
        await registered.post("/api/auth/logout", headers={"Cookie": f"session={second}"})
    ).status_code == 204


async def test_server_expiry_is_enforced(
    registered: httpx.AsyncClient, session: AsyncSession
) -> None:
    identity = read_access_token(registered.cookies.get("session"))
    assert identity is not None
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == identity.session_id)
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await session.commit()
    assert (await registered.get("/api/auth/me")).status_code == 401


async def test_anonymous_upload_does_not_read_body(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = []
    original = formparsers.MultiPartParser.parse

    async def spy(parser: Any) -> Any:
        parsed.append(True)
        return await original(parser)

    monkeypatch.setattr(formparsers.MultiPartParser, "parse", spy)
    read = []

    async def body():
        read.append(True)
        yield b"unused"

    response = await client.post(
        f"/api/projects/{uuid.uuid4()}/requirement-imports",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=sample"},
    )
    assert response.status_code == 401
    assert not read and not parsed


@pytest.mark.parametrize("viewer", [False, True])
async def test_foreign_or_read_only_upload_does_not_read_body(
    registered: httpx.AsyncClient, viewer: bool
) -> None:
    target = await project(registered)
    owner = registered.cookies.get("session")
    email = f"other-{uuid.uuid4().hex}@example.invalid"
    registration = await registered.post(
        "/api/auth/register", json={"email": email, "password": "correct-horse"}
    )
    assert registration.status_code == 201
    if viewer:
        added = await registered.post(
            f"/api/projects/{target}/members",
            json={"email": email, "role": "VIEWER"},
            headers={"Cookie": f"session={owner}"},
        )
        assert added.status_code == 201, added.text
    read = []

    async def body():
        read.append(True)
        yield b"unused"

    response = await registered.post(
        f"/api/projects/{target}/requirement-imports",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=sample"},
    )
    assert response.status_code == 403
    assert not read


async def test_declared_oversized_upload_is_rejected_without_reading(
    registered: httpx.AsyncClient,
) -> None:
    target = await project(registered)
    settings = get_settings()
    limit = settings.import_max_file_bytes + settings.import_multipart_overhead_bytes
    read = []

    async def body():
        read.append(True)
        yield b"unused"

    response = await registered.post(
        f"/api/projects/{target}/requirement-imports",
        content=body(),
        headers={
            "Content-Type": "multipart/form-data; boundary=sample",
            "Content-Length": str(limit + 1),
        },
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "FILE_TOO_LARGE"
    assert not read


@pytest.mark.parametrize("declared", [None, "1"])
async def test_stream_limit_stops_early_and_closes_partial_files(
    registered: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, declared: str | None
) -> None:
    target = await project(registered)
    monkeypatch.setenv("IMPORT_MAX_FILE_BYTES", "1024")
    monkeypatch.setenv("IMPORT_MULTIPART_OVERHEAD_BYTES", "1024")
    get_settings.cache_clear()
    files = []
    original = formparsers.SpooledTemporaryFile

    def tracked(*args: Any, **kwargs: Any) -> Any:
        file = original(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", tracked)
    monkeypatch.setattr(formparsers.MultiPartParser, "spool_max_size", 32)
    prefix = (
        b'--sample\r\nContent-Disposition: form-data; name="file"; filename="rules.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n"
    )
    read = []

    async def body():
        for chunk in [prefix + b"a" * 128, b"b" * 2048, b"\r\n--sample--\r\n"]:
            read.append(True)
            yield chunk

    headers = {"Content-Type": "multipart/form-data; boundary=sample"}
    if declared is not None:
        headers["Content-Length"] = declared
    response = await registered.post(
        f"/api/projects/{target}/requirement-imports", content=body(), headers=headers
    )
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["code"] == "FILE_TOO_LARGE"
    assert len(read) == 2
    assert files and all(file.closed for file in files)


async def test_per_file_limit_still_applies_inside_request_envelope(
    registered: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = await project(registered)
    monkeypatch.setenv("IMPORT_MAX_FILE_BYTES", "1024")
    get_settings.cache_clear()
    response = await registered.post(
        f"/api/projects/{target}/requirement-imports",
        files={"file": ("rules.txt", b"a" * 1100, "text/plain")},
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "FILE_TOO_LARGE"
