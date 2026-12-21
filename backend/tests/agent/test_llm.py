"""Клиент LLM: официальный SDK OpenAI плюс Instructor для структуры ответа.

Тесты гоняют настоящий SDK по подставному транспорту: проверяется не наш разбор
JSON, а то, что реально уходит в провайдер и что возвращается из клиента.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.agent.llm import (
    LLMConfigurationError,
    LLMError,
    LLMResponseError,
    LLMSettings,
    OpenAILLMClient,
    ReasoningUnsupportedError,
    client_from_env,
    llm_config_id,
)
from app.agent.reasoning import (
    ReasoningCapabilityState,
    ReasoningConfirmation,
    collect_reasoning_confirmations,
    resolve_reasoning_plan,
)
from tests.agent.support import settings


class Answer(BaseModel):
    """Модель ответа для тестов: одно целое поле."""

    value: int


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    **overrides: Any,
) -> OpenAILLMClient:
    return OpenAILLMClient(
        settings(**overrides),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _completion(content: str, usage: dict[str, int] | None = None) -> httpx.Response:
    """Конверт ``chat/completions`` с текстовым ответом модели."""
    body: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _tool_completion(arguments: str, name: str = "Answer") -> httpx.Response:
    """Конверт с вызовом инструмента — так отвечает режим ``tools``."""
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-2",
            "object": "chat.completion",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        },
    )


async def test_returns_the_model_and_asks_for_json_object() -> None:
    """Ответ приходит разобранной моделью, запрос — в формате json_object."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _completion('{"value": 42}')

    client = _client(handler)

    answer = await client.parse(
        Answer, system="система", user="данные", prompt_version="v1", attempts=1
    )

    assert answer.value == 42
    body = json.loads(captured[0].content)
    assert captured[0].url == "https://llm.example/v1/chat/completions"
    assert body["model"] == "test-model"
    assert body["response_format"] == {"type": "json_object"}
    assert captured[0].headers["authorization"] == "Bearer key"
    # Схема ответа уходит модели в системном сообщении: json_object её не проверяет.
    system = body["messages"][0]
    assert system["role"] == "system"
    assert "json_schema" in system["content"]
    assert '"value"' in system["content"]
    assert body["messages"][1] == {"role": "user", "content": "данные"}


async def test_logs_model_prompt_version_and_token_usage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """В лог попадают модель, версия промпта и токены — по ним считается стоимость."""
    usage = {"prompt_tokens": 120, "completion_tokens": 34, "total_tokens": 154}
    client = _client(lambda _request: _completion('{"value": 1}', usage=usage))

    with caplog.at_level(logging.INFO, logger="app.agent.llm"):
        await client.parse(Answer, system="s", user="u", prompt_version="modeling-1", attempts=1)

    message = next(item.getMessage() for item in caplog.records if item.name == "app.agent.llm")
    assert "model=test-model" in message
    assert "prompt_version=modeling-1" in message
    assert "prompt_tokens=120" in message
    assert "total_tokens=154" in message


async def test_repeats_with_the_error_text_when_the_document_is_invalid() -> None:
    """Негодный документ не выбрасывается: модель получает текст ошибки и чинит его."""
    bodies: list[dict[str, Any]] = []
    answers = ['{"nope": 1}', '{"value": 7}']

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _completion(answers[len(bodies) - 1])

    client = _client(handler)

    answer = await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=2)

    assert answer.value == 7
    assert len(bodies) == 2
    repair = bodies[1]["messages"][-1]
    assert repair["role"] == "user"
    assert "value" in repair["content"]


async def test_exhausted_attempts_become_a_response_error() -> None:
    """Если пригодного ответа нет за все попытки — это LLMResponseError с причинами."""
    client = _client(lambda _request: _completion('{"nope": 1}'))

    with pytest.raises(LLMResponseError) as raised:
        await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=2)

    assert len(raised.value.problems) == 2
    assert "missing" in raised.value.problems[-1]


async def test_non_retryable_http_error_becomes_llm_error() -> None:
    """Ошибка запроса не повторяется: повтор не исправит неверный запрос."""
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    client = _client(handler, transport_retries=2, transport_backoff_seconds=0)

    with pytest.raises(LLMError, match="запрос к LLM не удался"):
        await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert len(calls) == 1


async def test_tools_mode_asks_for_a_tool_call() -> None:
    """Режим ``tools`` передаёт схему вызовом инструмента — для провайдеров с tools."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _tool_completion('{"value": 5}')

    client = _client(handler, structured_mode="tools")

    answer = await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert answer.value == 5
    body = json.loads(captured[0].content)
    assert body["tools"][0]["function"]["name"] == "Answer"
    assert body["tools"][0]["function"]["parameters"]["properties"]["value"]["type"] == "integer"
    assert "response_format" not in body


def test_unconfigured_provider_is_reported_before_request() -> None:
    """Без ключа клиент не создаётся: понятная ошибка вместо 401 от провайдера."""
    with pytest.raises(LLMConfigurationError, match="LLM_API_KEY"):
        client_from_env({"LLM_BASE_URL": "https://llm.example/v1", "LLM_MODEL": "m"})


def test_unknown_structured_mode_is_rejected() -> None:
    """Опечатка в режиме — ошибка настройки, а не тихий откат в json_object."""
    with pytest.raises(LLMConfigurationError, match="LLM_STRUCTURED_MODE"):
        OpenAILLMClient(settings(structured_mode="yaml"))


def test_settings_accept_a_full_endpoint_and_normalise_it() -> None:
    """В окружении может оказаться полный адрес — клиенту нужен корень API."""
    configured = LLMSettings.from_env(
        {
            "LLM_BASE_URL": "https://llm.example/v1/chat/completions",
            "LLM_API_KEY": "key",
            "LLM_MODEL": "m",
        }
    )

    assert configured.base_url == "https://llm.example/v1"
    assert configured.structured_mode == "json"


async def test_reasoning_choice_is_sent_as_effort() -> None:
    """Галочка превращается в ``reasoning_effort``: включено — усилие, выключено — none."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _completion('{"value": 1}')

    client = _client(handler)

    await client.parse(
        Answer, system="s", user="u", prompt_version="v1", attempts=1, reasoning=False
    )
    await client.parse(
        Answer, system="s", user="u", prompt_version="v1", attempts=1, reasoning=True
    )
    await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert bodies[0]["reasoning_effort"] == "none"
    assert bodies[1]["reasoning_effort"] == "high"
    # Без выбора режима параметр не передаётся: работает умолчание провайдера.
    assert "reasoning_effort" not in bodies[2]


async def test_transport_error_is_retried() -> None:
    """Обрыв соединения повторяется с паузой, а не превращается в AGENT_ERROR сразу."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return _completion('{"value": 5}')

    client = _client(handler, transport_retries=2, transport_backoff_seconds=0)

    answer = await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert answer.value == 5
    assert len(calls) == 2


async def test_rate_limit_is_retried() -> None:
    """429 от шлюза — временный отказ: запрос повторяется, а не падает в AGENT_ERROR."""
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(
                429,
                json={"error": {"message": "rate limited", "type": "rate_limit_error"}},
            )
        return _completion('{"value": 5}')

    client = _client(handler, transport_retries=1, transport_backoff_seconds=0)

    answer = await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert answer.value == 5
    assert len(calls) == 2


async def test_server_error_is_retried() -> None:
    """5xx — временный отказ провайдера, его тоже нужно повторить."""
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, json={"error": {"message": "boom"}})
        return _completion('{"value": 5}')

    client = _client(handler, transport_retries=1, transport_backoff_seconds=0)

    answer = await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert answer.value == 5
    assert len(calls) == 2


async def test_transport_retries_are_limited() -> None:
    """Когда повторы исчерпаны, отказ провайдера остаётся ошибкой провайдера."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("connection refused", request=request)

    client = _client(handler, transport_retries=1, transport_backoff_seconds=0)

    with pytest.raises(LLMError, match="запрос к LLM не удался"):
        await client.parse(Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert len(calls) == 2


async def test_reasoning_plan_supports_deepseek_thinking_and_none_adapter() -> None:
    """Адаптер ``deepseek_thinking`` шлёт ``thinking``, а ``none`` не добавляет параметров."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _completion('{"value": 11}')

    plan_deepseek = resolve_reasoning_plan(
        requested=True,
        capability_state=ReasoningCapabilityState.SUPPORTED,
        adapter_name="deepseek_thinking",
    )
    plan_none = resolve_reasoning_plan(
        requested=True,
        capability_state=ReasoningCapabilityState.SUPPORTED,
        adapter_name="none",
    )
    client = _client(handler, reasoning_adapter="deepseek_thinking")

    await client.parse(
        Answer,
        system="s",
        user="u",
        prompt_version="v1",
        attempts=1,
        reasoning_plan=plan_deepseek,
    )
    await client.parse(
        Answer,
        system="s",
        user="u",
        prompt_version="v1",
        attempts=1,
        reasoning_plan=plan_none,
    )

    assert bodies[0]["thinking"] == {"type": "enabled"}
    assert "reasoning_effort" not in bodies[0]
    assert "thinking" not in bodies[1]
    assert "reasoning_effort" not in bodies[1]


async def test_reasoning_rejection_raises_without_retry_or_fallback() -> None:
    """Отказ 400 на параметр рассуждений не повторяется и не откатывается молча."""
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(
            400, json={"error": {"message": "unknown parameter reasoning_effort"}}
        )

    client = _client(handler, transport_retries=3, transport_backoff_seconds=0)

    with pytest.raises(ReasoningUnsupportedError, match="отклонил параметр рассуждений"):
        await client.parse(
            Answer,
            system="s",
            user="u",
            prompt_version="v1",
            attempts=1,
            reasoning=True,
        )

    assert len(calls) == 1
    assert calls[0]["reasoning_effort"] == "high"


async def test_confirm_reasoning_and_no_cot_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Подтверждение рассуждений фиксируется без записи сырого текста CoT в логи."""
    secret_cot = "SECRET_STEP_BY_STEP_COT_SHOULD_NOT_BE_LOGGED"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-cot",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": '{"value": 7}',
                            "reasoning_content": secret_cot,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 15,
                    "total_tokens": 20,
                    "completion_tokens_details": {"reasoning_tokens": 9},
                },
            },
        )

    client = _client(handler)
    with (
        caplog.at_level(logging.INFO, logger="app.agent.llm"),
        collect_reasoning_confirmations() as confirmations,
    ):
        answer = await client.parse(
            Answer,
            system="s",
            user="u",
            prompt_version="v1",
            attempts=1,
            reasoning=True,
        )

    assert answer.value == 7
    assert client.last_reasoning_confirmation is ReasoningConfirmation.CONFIRMED
    assert confirmations == [ReasoningConfirmation.CONFIRMED]
    assert secret_cot not in caplog.text
    assert "reasoning_confirmation=CONFIRMED" in caplog.text


def test_llm_config_id_ignores_api_key_and_changes_on_version() -> None:
    """Ротация ключа API сохраняет ``llm_config_id``, а смена версии/адаптера — меняет."""
    base = llm_config_id(settings(api_key="secret-a"))
    rotated = llm_config_id(settings(api_key="secret-b"))
    re_versioned = llm_config_id(settings(api_key="secret-a", configuration_version="2"))
    changed_adapter = llm_config_id(
        settings(api_key="secret-a", reasoning_adapter="deepseek_thinking")
    )

    assert base == rotated
    assert base != re_versioned
    assert base != changed_adapter


async def test_explicit_output_token_limit_is_sent() -> None:
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return _completion('{"value": 42}')

    client = _client(handler, max_output_tokens=123, token_limit_parameter="max_tokens")
    try:
        answer = await client.parse(
            Answer, system="Test", user="Test", prompt_version="test", attempts=1
        )
        assert answer.value == 42
        assert captured[0]["max_tokens"] == 123
    finally:
        await client.aclose()


async def test_each_provider_retry_has_safe_correlated_call_id(caplog) -> None:
    import uuid

    from app.services.diagnostics import context as diagnostic_context

    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _completion("invalid-json" if len(sent) == 1 else '{"value": 42}')

    client = _client(handler)
    run_id = str(uuid.uuid4())
    marker = diagnostic_context.set({"verification_id": run_id, "request_id": str(uuid.uuid4())})
    try:
        with caplog.at_level(logging.INFO, logger="app.diagnostics"):
            answer = await client.parse(
                Answer,
                system="private-system-marker",
                user="private-text-marker",
                prompt_version="fixture-version",
                attempts=2,
            )
        assert answer.value == 42
        records = [
            json.loads(record.message)
            for record in caplog.records
            if record.name == "app.diagnostics"
        ]
        started = [record for record in records if record["event"] == "llm.started"]
        assert len(started) == len(sent) == 2
        assert len({record["call_id"] for record in started}) == 2
        assert all(record["verification_id"] == run_id for record in records)
        assert all(record["prompt_version"] == "fixture-version" for record in records)
        assert any(
            record["event"] == "llm.invalid_response" and record["call_id"] == started[0]["call_id"]
            for record in records
        )
        serialized = json.dumps(records)
        assert "private-system-marker" not in serialized and "private-text-marker" not in serialized
        assert "call_id" not in diagnostic_context.get()
    finally:
        diagnostic_context.reset(marker)
        await client.aclose()


async def test_actual_attempt_metrics_preserve_unknown_usage() -> None:
    from app.agent.telemetry import CallTrace, active_trace
    from app.services.diagnostics import context as diagnostic_context

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion("invalid-json" if len(requests) == 1 else '{"value": 42}')

    trace = CallTrace(
        "sha256:fixture",
        {
            "requested": True,
            "effective_mode": "ON",
            "capability_state": "SUPPORTED",
            "confirmation": "UNKNOWN",
            "provider_parameters": {},
        },
    )
    marker = active_trace.set(trace)
    diagnostic_marker = diagnostic_context.set({"stage": "build", "build_index": "2"})
    client = _client(handler)
    try:
        await client.parse(
            Answer,
            system="private-prompt",
            user="private-requirement",
            prompt_version="fixture",
            attempts=2,
            reasoning=True,
        )
        rows = trace.public_rows()
        assert len(rows) == len(requests) == 2
        assert [row["attempt"] for row in rows] == [1, 2]
        assert [row["outcome"] for row in rows] == ["FAILED", "SUCCEEDED"]
        assert rows[0]["retry_reason"] == "RESPONSE_INVALID"
        assert len({row["call_id"] for row in rows}) == 2
        assert all(row["build_index"] == 2 and row["stage"] == "build" for row in rows)
        assert all(row["input_tokens"] is None and row["reasoning_tokens"] is None for row in rows)
        assert all(row["reasoning_info"]["confirmation"] == "UNKNOWN" for row in rows)
        assert all(
            row["reasoning_info"]["provider_parameters"] == {"reasoning_effort": "high"}
            for row in rows
        )
        data = json.dumps(rows)
        assert "private-prompt" not in data and "private-requirement" not in data
        assert "_started" not in data
    finally:
        active_trace.reset(marker)
        diagnostic_context.reset(diagnostic_marker)
        await client.aclose()
