"""Correlation IDs, operator-only dependency checks and safe exception logs."""

import json
import logging
import uuid

import httpx
import pytest

from app.api import diagnostics, projects
from app.config import get_settings

pytestmark = pytest.mark.integration


async def test_errors_and_responses_share_request_id(registered: httpx.AsyncClient) -> None:
    response = await registered.get(f"/api/projects/{uuid.uuid4()}")
    assert response.status_code == 404
    request_id = response.headers["x-request-id"]
    assert str(uuid.UUID(request_id)) == request_id
    assert response.json()["detail"]["request_id"] == request_id
    assert (await registered.get("/health")).json() == {"status": "ok"}


async def test_operator_diagnostics_requires_separate_token(registered, monkeypatch) -> None:
    assert (await registered.get("/api/internal/diagnostics")).status_code == 404
    monkeypatch.setenv("DIAGNOSTICS_TOKEN", "test-operator-token")
    get_settings.cache_clear()
    assert (await registered.get("/api/internal/diagnostics")).status_code == 403

    async def broker():
        return False

    monkeypatch.setattr(diagnostics, "redis_status", broker)
    response = await registered.get(
        "/api/internal/diagnostics", headers={"X-Diagnostics-Token": "test-operator-token"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["dependencies"] == {"database": True, "redis": False, "storage": True}
    assert data["queue"]["queued"] >= 0
    assert isinstance(data["stage_durations"], list)
    assert "test-operator-token" not in response.text
    assert "endpoint" not in response.text


async def test_unexpected_exception_does_not_log_message_or_request_body(
    registered, monkeypatch, caplog
) -> None:
    secret = "private-requirement-marker-123"

    async def broken(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(projects.projects, "create", broken)
    with caplog.at_level(logging.INFO, logger="app.diagnostics"):
        response = await registered.post("/api/projects", json={"name": secret})
    assert response.status_code == 500
    assert secret not in response.text
    assert secret not in caplog.text
    identifier = response.headers["x-request-id"]
    assert response.json()["detail"]["request_id"] == identifier
    records = [
        json.loads(record.message) for record in caplog.records if record.name == "app.diagnostics"
    ]
    failure = next(record for record in records if record["event"] == "http.failed")
    assert failure["request_id"] == identifier
    assert failure["error_type"] == "RuntimeError"
    assert failure["frames"]
