"""Тесты результатов свойств до свёртки, метрик LLM, бюджета и лимитов токенов"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.agent.budget import (
    AnalysisBudget,
    AnalysisBudgetExceededError,
    use_analysis_budget,
)
from app.agent.errors import LLMError
from app.agent.fake_provider import (
    DeterministicFakeProvider,
    FaultRule,
    diagnostic_fault_cases,
)
from app.agent.generation import build_run_config_snapshot
from app.agent.graph import CycleLimits, run_iteration
from app.agent.llm import OpenAILLMClient
from app.agent.metrics import collect_llm_metrics, llm_call_context
from app.agent.reasoning import ReasoningCapabilityState, resolve_reasoning_plan
from app.agent.stages import (
    REASON_ANALYSIS_BUDGET_EXCEEDED,
    REASON_CANCEL_REQUESTED,
    REASON_INVALID_JSON,
    REASON_LLM_UNAVAILABLE,
    REASON_RATE_LIMIT,
    REASON_TIMEOUT,
)
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.verification import VerificationResult, VerificationStatus
from tests.agent.support import (
    FakeLLM,
    audit_passed_payload,
    explanation_payload,
    settings,
    to_wire_model,
)
from tests.domain.case_examples import CASE_RESULT_HOLDS, CASE_RESULT_VIOLATED

ORDERS_V1 = (
    "Заявка после согласования может быть исполнена. "
    "Пользователь может отменить заявку до исполнения."
)
QUOTE = "Заявка после согласования может быть исполнена."


class _Answer(BaseModel):
    value: int


def _multi_property_model() -> dict[str, Any]:
    return {
        "variables": [
            {"name": "status", "type": "enum", "values": ["Created", "Approved"]},
            {"name": "approved", "type": "boolean"},
        ],
        "initial": {"status": "Created", "approved": False},
        "transitions": [
            {
                "name": "Approve",
                "guard": {"eq": [{"var": "status"}, "Created"]},
                "effects": [
                    {"set": ["status", "Approved"]},
                    {"set": ["approved", True]},
                ],
                "source_reference": QUOTE,
            }
        ],
        "properties": [
            {
                "id": "P_INV",
                "type": "invariant",
                "expression": {"in": [{"var": "status"}, ["Created", "Approved"]]},
                "description": "Статус допустим.",
                "source_reference": QUOTE,
            },
            {
                "id": "P_NO_CANCEL_EXEC",
                "type": "forbidden_state",
                "expression": {"eq": [{"var": "approved"}, True]},
                "description": "Запрещённое состояние.",
                "source_reference": QUOTE,
            },
        ],
    }


async def test_multi_property_records_keep_build_history_without_mixing_verdicts() -> None:
    """AG-04.4: каждая сборка сохраняет все свойства в порядке модели без смешения."""
    client = FakeLLM(
        to_wire_model(_multi_property_model()),
        audit_passed_payload(
            quote=QUOTE,
            transition_names=["Approve"],
            property_ids=["P_INV", "P_NO_CANCEL_EXEC"],
        ),
        {
            **explanation_payload(),
            "root_cause": "AGENT_ERROR",
            "hypothesis": "Модель неверно описала запрет согласования.",
        },
        to_wire_model(_multi_property_model()),
        audit_passed_payload(
            quote=QUOTE,
            transition_names=["Approve"],
            property_ids=["P_INV", "P_NO_CANCEL_EXEC"],
        ),
        explanation_payload(),
        strict_audit=True,
    )

    async def check_prop(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = model
        if prop.id == "P_INV":
            return VerificationResult.model_validate({**CASE_RESULT_HOLDS, "property_id": prop.id})
        return VerificationResult.model_validate({**CASE_RESULT_VIOLATED, "property_id": prop.id})

    iteration = await run_iteration(
        client=client,
        requirement_text=ORDERS_V1,
        check_property=check_prop,
        limits=CycleLimits(build_attempts=1, max_rebuilds=1, explanation_attempts=1),
    )

    assert iteration.status is VerificationStatus.PROPERTY_VIOLATED
    assert iteration.rebuilds == 1
    assert [(r.build_index, r.property_id) for r in iteration.property_results] == [
        (0, "P_INV"),
        (0, "P_NO_CANCEL_EXEC"),
        (1, "P_INV"),
        (1, "P_NO_CANCEL_EXEC"),
    ]
    assert iteration.property_results[0].explanation is None
    assert iteration.property_results[1].explanation is not None
    assert iteration.property_results[3].explanation is not None
    serialized = iteration.property_results[3].as_dict()
    assert serialized["property_id"] == "P_NO_CANCEL_EXEC"
    assert serialized["result"]["status"] == "PROPERTY_VIOLATED"


async def test_llm_metrics_record_unique_attempts_and_diagnostic_faults() -> None:
    """AG-04.5 / AG-05.5: каждая попытка получает свой ``call_id``, ``retry_reason`` и usage."""
    faults = diagnostic_fault_cases()
    provider = DeterministicFakeProvider(mode="supported")
    provider.add_fault(faults["rate_limit"])
    provider.add_fault(FaultRule(stage="build", on_call=2, malformed_json=True))

    client = provider.llm_client(
        settings=settings(
            base_url="https://fake-llm.local/v1",
            api_key="fake-key",
            model="fake-model",
            max_attempts=3,
            transport_retries=3,
            transport_backoff_seconds=0.0,
        )
    )

    async def check_v1(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_VIOLATED)

    iteration = await run_iteration(
        client=client,
        requirement_text=ORDERS_V1,
        check_property=check_v1,
        limits=CycleLimits(build_attempts=3, max_rebuilds=0, explanation_attempts=2),
        reasoning=True,
    )

    assert iteration.status is VerificationStatus.PROPERTY_VIOLATED
    metrics = iteration.llm_metrics
    assert len(metrics) == 5
    call_ids = {m.call_id for m in metrics}
    assert len(call_ids) == 5

    assert metrics[0].stage == "build"
    assert metrics[0].outcome == "FAILED"
    assert metrics[0].reason_code == REASON_RATE_LIMIT

    assert metrics[1].stage == "build"
    assert metrics[1].outcome == "FAILED"
    assert metrics[1].retry_reason == "rate_limit_429"
    assert metrics[1].reason_code == REASON_INVALID_JSON

    assert metrics[2].stage == "build"
    assert metrics[2].outcome == "SUCCEEDED"
    assert metrics[2].retry_reason == "validation_retry"
    assert metrics[2].reasoning_tokens == 14
    assert metrics[3].stage == "audit" and metrics[3].outcome == "SUCCEEDED"
    assert metrics[4].stage == "explain" and metrics[4].outcome == "SUCCEEDED"


async def test_llm_metrics_preserve_null_usage_when_provider_omits_tokens() -> None:
    """Если провайдер не вернул ``usage``, метрики содержат ``None``, а не подставляют нули (§9)."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-no-usage",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"value": 5}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = OpenAILLMClient(
        settings(),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with (
        collect_llm_metrics() as collected,
        llm_call_context("build", build_index=1),
    ):
        ans = await client.parse(_Answer, system="s", user="u", prompt_version="v1", attempts=1)

    assert ans.value == 5
    assert len(collected) == 1
    metric = collected[0]
    assert metric.build_index == 1
    assert metric.input_tokens is None
    assert metric.output_tokens is None
    assert metric.reasoning_tokens is None
    assert metric.total_tokens is None


async def test_budget_deadline_stops_before_call_and_mid_check() -> None:
    """AG-05.3: общий дедлайн прерывает запуск до сети и посреди проверки свойств."""
    expired = AnalysisBudget(deadline_monotonic=time.monotonic() - 1.0)
    provider = DeterministicFakeProvider()

    async def check_v1(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_VIOLATED)

    stopped_before = await run_iteration(
        client=provider.llm_client(),
        requirement_text=ORDERS_V1,
        check_property=check_v1,
        budget=expired,
    )
    assert stopped_before.reason_code == REASON_ANALYSIS_BUDGET_EXCEEDED
    assert provider.requests == []

    # Проверка свойства 2 вылетает за оставшийся бюджет: в property_results только P_INV.
    fast_budget = AnalysisBudget.from_timeout(0.05)

    async def slow_check(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = model
        if prop.id == "P_INV":
            return VerificationResult.model_validate({**CASE_RESULT_HOLDS, "property_id": prop.id})
        await asyncio.sleep(0.2)
        return VerificationResult.model_validate({**CASE_RESULT_VIOLATED, "property_id": prop.id})

    timed_out = await run_iteration(
        client=FakeLLM(
            to_wire_model(_multi_property_model()),
            audit_passed_payload(
                quote=QUOTE,
                transition_names=["Approve"],
                property_ids=["P_INV", "P_NO_CANCEL_EXEC"],
            ),
            strict_audit=True,
        ),
        requirement_text=ORDERS_V1,
        check_property=slow_check,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
        budget=fast_budget,
    )

    assert timed_out.status is VerificationStatus.TIMEOUT
    assert timed_out.reason_code == REASON_ANALYSIS_BUDGET_EXCEEDED
    assert [r.property_id for r in timed_out.property_results] == ["P_INV"]


async def test_budget_cancellation_and_retry_sleep_clamp() -> None:
    """Кооперативная отмена и защита от сна за пределами дедлайна работают явно."""

    async def check_holds(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_HOLDS)

    cancelled_iteration = await run_iteration(
        client=FakeLLM(),
        requirement_text=ORDERS_V1,
        check_property=check_holds,
        budget=AnalysisBudget(is_cancelled=lambda: True),
    )

    assert cancelled_iteration.status is VerificationStatus.CANCELLED
    assert cancelled_iteration.reason_code == REASON_CANCEL_REQUESTED

    # Backoff 0.5с > оставшийся бюджет 0.05с -> падение без ожидания полного backoff.
    provider = DeterministicFakeProvider()
    provider.add_fault(FaultRule(stage="build", on_call=1, http_status=503))
    client = provider.llm_client(
        settings=settings(
            base_url="https://fake-llm.local/v1",
            api_key="fake-key",
            model="fake-model",
            max_attempts=1,
            transport_retries=2,
            transport_backoff_seconds=0.5,
        )
    )
    tight = AnalysisBudget.from_timeout(0.05)
    started = time.monotonic()
    with (
        use_analysis_budget(tight),
        pytest.raises(AnalysisBudgetExceededError),
    ):
        await client.parse(_Answer, system="s", user="u", prompt_version="v1", attempts=1)
    assert (time.monotonic() - started) < 0.25


async def test_output_token_limit_and_diagnostic_503_and_timeout() -> None:
    """AG-05.4 / AG-05.5: ``max_tokens`` адаптера, пометка неподдержки и ключ снимка."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-tok",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"value": 9}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    plan_auto = resolve_reasoning_plan(
        requested=True,
        capability_state=ReasoningCapabilityState.SUPPORTED,
        adapter_name="openai_effort",
    )
    plan_none = resolve_reasoning_plan(
        requested=None,
        capability_state=ReasoningCapabilityState.UNKNOWN,
        adapter_name="none",
    )
    client = OpenAILLMClient(
        settings(max_output_tokens=256),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    with collect_llm_metrics() as m_auto:
        await client.parse(
            _Answer,
            system="s",
            user="u",
            prompt_version="v1",
            attempts=1,
            reasoning_plan=plan_auto,
        )
    with collect_llm_metrics() as m_none:
        await client.parse(
            _Answer,
            system="s",
            user="u",
            prompt_version="v1",
            attempts=1,
            reasoning_plan=plan_none,
        )

    assert bodies[0]["max_tokens"] == 256
    assert "max_tokens" not in bodies[1]
    assert m_auto[0].token_limit_applied is True
    assert m_auto[0].max_output_tokens_requested == 256
    assert m_none[0].token_limit_applied is False
    assert m_none[0].token_limit_note is not None

    snap_base = build_run_config_snapshot(settings())
    snap_limited = build_run_config_snapshot(
        settings(max_output_tokens=512), analysis_total_timeout_seconds=120.0
    )
    assert snap_base.input_key() != snap_limited.input_key()

    # Диагностика 503 и timeout из diagnostic_fault_cases().
    faults = diagnostic_fault_cases()
    for key, expected_code in (
        ("provider_unavailable", REASON_LLM_UNAVAILABLE),
        ("timeout", REASON_TIMEOUT),
    ):
        prov = DeterministicFakeProvider()
        prov.add_fault(faults[key])
        err_client = prov.llm_client(
            settings=settings(
                base_url="https://fake-llm.local/v1",
                api_key="fake-key",
                model="fake-model",
                max_attempts=1,
                transport_retries=0,
                transport_backoff_seconds=0.0,
            )
        )
        with (
            collect_llm_metrics() as diag_metrics,
            pytest.raises(LLMError),
        ):
            await err_client.parse(
                _Answer, system="build model", user="u", prompt_version="v1", attempts=1
            )
        assert diag_metrics[0].reason_code == expected_code
