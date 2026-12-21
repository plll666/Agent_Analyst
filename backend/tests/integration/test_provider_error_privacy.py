"""Public model-building failures must not reflect upstream credentials."""

from typing import Any

import pytest

from app.agent.errors import LLMConfigurationError, LLMError, LLMResponseError
from app.api.analysis import get_llm_factory
from app.main import app

pytestmark = pytest.mark.integration
CANARY = "SECURITY_CANARY_FROM_PROVIDER_ERROR"


@pytest.mark.parametrize("error", [LLMError(CANARY), LLMResponseError(CANARY, [CANARY])])
async def test_model_route_hides_provider_error(registered, monkeypatch, error) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://provider.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    project = (await registered.post("/api/projects", json={"name": "Privacy"})).json()["id"]
    await registered.post(f"/api/projects/{project}/requirements", json={"raw_text": "Правило"})

    class Failing:
        async def parse(self, *_args: Any, **_kwargs: Any) -> Any:
            raise error

        async def aclose(self) -> None:
            pass

    app.dependency_overrides[get_llm_factory] = lambda: Failing
    try:
        response = await registered.post(f"/api/projects/{project}/models", json={})
        assert response.status_code in {422, 503}
        assert CANARY not in response.text
        assert response.json()["detail"]["request_id"] == response.headers["x-request-id"]
    finally:
        app.dependency_overrides.pop(get_llm_factory, None)


async def test_model_route_hides_configuration_values(registered) -> None:
    project = (await registered.post("/api/projects", json={"name": "Privacy"})).json()["id"]
    await registered.post(f"/api/projects/{project}/requirements", json={"raw_text": "Правило"})

    def factory():
        raise LLMConfigurationError(CANARY)

    app.dependency_overrides[get_llm_factory] = lambda: factory
    try:
        response = await registered.post(f"/api/projects/{project}/models", json={})
        assert response.status_code == 503
        assert CANARY not in response.text
    finally:
        app.dependency_overrides.pop(get_llm_factory, None)
