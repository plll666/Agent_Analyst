"""Provider bodies must not reach public exceptions, stages or iteration results."""

import json
from dataclasses import asdict
from typing import Any

import httpx
import pytest

from app.agent.errors import LLMError, LLMResponseError, ReasoningUnsupportedError
from app.agent.graph import CycleLimits, run_iteration
from tests.agent.test_llm import Answer, _client, _completion

CANARY = "SECURITY_CANARY_MUST_STAY_PRIVATE"


@pytest.mark.parametrize("status", [400, 401, 429, 500])
async def test_http_provider_errors_do_not_expose_the_body(status, caplog) -> None:
    client = _client(
        lambda _request: httpx.Response(status, json={"error": {"message": CANARY}}),
        transport_retries=0,
    )
    try:
        with pytest.raises(LLMError) as raised:
            await client.parse(Answer, system="s", user="u", prompt_version="privacy", attempts=1)
        assert CANARY not in str(raised.value)
        assert CANARY not in caplog.text
    finally:
        await client.aclose()


async def test_invalid_response_values_are_not_exported_as_validation_problems(caplog) -> None:
    client = _client(lambda _request: _completion(json.dumps({"value": CANARY})))
    try:
        with pytest.raises(LLMResponseError) as raised:
            await client.parse(Answer, system="s", user="u", prompt_version="privacy", attempts=1)
        assert raised.value.problems
        assert CANARY not in str(raised.value.problems)
        assert CANARY not in caplog.text
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "error",
    [LLMError(CANARY), ReasoningUnsupportedError(CANARY), LLMResponseError(CANARY, [CANARY])],
)
async def test_stage_events_and_iteration_reports_hide_raw_errors(error) -> None:
    class Failing:
        async def parse(self, *_args: Any, **_kwargs: Any) -> Any:
            raise error

        async def aclose(self) -> None:
            pass

    async def check(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("A failed build must not reach the checker")

    events = []

    async def emit(event):
        events.append(event)

    result = await run_iteration(
        client=Failing(),
        requirement_text="Проверяемое требование",
        check_property=check,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
        emit_stage=emit,
    )
    assert result.result is not None
    assert CANARY not in json.dumps(asdict(result), default=str, ensure_ascii=False)
    assert events and CANARY not in str(events)
