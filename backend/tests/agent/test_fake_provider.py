"""Тесты детерминированного fake-провайдера LLM"""

from __future__ import annotations

import httpx
import pytest
from pydantic import BaseModel

from app.agent.capabilities import detect_reasoning
from app.agent.errors import ReasoningUnsupportedError
from app.agent.fake_provider import (
    DeterministicFakeProvider,
    FaultRule,
    ScenarioOverride,
)
from app.agent.graph import CycleLimits, run_iteration
from app.agent.llm import OpenAILLMClient
from app.agent.reasoning import ReasoningCapabilityState, ReasoningConfirmation
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.verification import VerificationResult, VerificationStatus
from tests.agent.support import settings
from tests.domain.case_examples import CASE_RESULT_HOLDS, CASE_RESULT_VIOLATED

ORDERS_V1 = (
    "Заявка после согласования может быть исполнена. "
    "Пользователь может отменить заявку до исполнения."
)
ORDERS_V2 = (
    "Заявка после согласования может быть исполнена. "
    "При отмене заявки необходимо сбрасывать согласование; "
    "отменённая заявка не может быть исполнена."
)


async def test_fake_provider_modes_with_detect_reasoning() -> None:
    """Fake-провайдер эмулирует ``supported``, ``always_on``, ``unsupported``, ``unknown``."""
    base_cfg = settings(
        base_url="https://fake-llm.local/v1",
        api_key="fake-key",
        model="fake-model",
    )

    cap_supported = await detect_reasoning(
        base_cfg,
        client=DeterministicFakeProvider(mode="supported").http_client(),
        use_cache=False,
    )
    cap_always_on = await detect_reasoning(
        base_cfg,
        client=DeterministicFakeProvider(mode="always_on").http_client(),
        use_cache=False,
    )
    cap_unsupported = await detect_reasoning(
        base_cfg,
        client=DeterministicFakeProvider(mode="unsupported").http_client(),
        use_cache=False,
    )
    cap_unknown = await detect_reasoning(
        base_cfg,
        client=DeterministicFakeProvider(mode="unknown").http_client(),
        use_cache=False,
    )

    assert cap_supported.state is ReasoningCapabilityState.SUPPORTED
    assert cap_always_on.state is ReasoningCapabilityState.ALWAYS_ON
    assert cap_unsupported.state is ReasoningCapabilityState.UNSUPPORTED
    assert cap_unknown.state is ReasoningCapabilityState.UNKNOWN
    assert cap_unknown.retry_after_seconds == 30


async def test_fake_provider_orders_v1_and_v2_are_deterministic_and_retry_safe() -> None:
    """Инжектированные обрывы и 429/503 повторяются безопасно без потери контекста стадий."""
    provider = DeterministicFakeProvider(mode="supported")
    provider.add_fault(FaultRule(stage="build", on_call=1, connect_error=True))
    provider.add_fault(FaultRule(stage="audit", on_call=1, http_status=429, error_message="busy"))
    provider.add_fault(
        FaultRule(stage="explain", on_call=1, http_status=503, error_message="retry")
    )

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

    async def check_v2(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_HOLDS)

    iter_v1 = await run_iteration(
        client=client,
        requirement_text=ORDERS_V1,
        check_property=check_v1,
        limits=CycleLimits(build_attempts=2, max_rebuilds=1, explanation_attempts=2),
        reasoning=True,
    )
    iter_v2 = await run_iteration(
        client=client,
        requirement_text=ORDERS_V2,
        check_property=check_v2,
        limits=CycleLimits(build_attempts=2, max_rebuilds=1, explanation_attempts=2),
        reasoning=False,
    )

    assert iter_v1.status is VerificationStatus.PROPERTY_VIOLATED
    assert iter_v1.reasoning_info is not None
    assert iter_v1.reasoning_info.confirmation is ReasoningConfirmation.CONFIRMED
    assert iter_v1.model is not None
    # В v1 отмена НЕ сбрасывает approved.
    cancel_v1 = next(t for t in iter_v1.model.transitions if t.name == "Cancel")
    assert all(eff.set[0] != "approved" for eff in cancel_v1.effects)

    assert iter_v2.status is VerificationStatus.PROPERTY_HOLDS
    assert iter_v2.model is not None
    # В v2 отмена сбрасывает approved -> False.
    cancel_v2 = next(t for t in iter_v2.model.transitions if t.name == "Cancel")
    assert any(eff.set == ("approved", False) for eff in cancel_v2.effects)


async def test_fake_provider_reasoning_rejected_fault_raises_explicitly() -> None:
    """Инжекция отказа параметра рассуждений приводит к ``ReasoningUnsupportedError``."""
    provider = DeterministicFakeProvider(mode="supported")
    provider.add_fault(FaultRule(stage="build", on_call=1, reasoning_rejected=True))
    client = provider.llm_client()

    class Dummy(BaseModel):
        value: int

    with pytest.raises(ReasoningUnsupportedError):
        await client.parse(
            Dummy,
            system="build model",
            user="Требование",
            prompt_version="modeling-v1",
            attempts=1,
            reasoning=True,
        )


async def test_fake_provider_scenario_override_controls_model_and_audit() -> None:
    """``ScenarioOverride`` возвращает заданные документы для совпавшего ключевого слова."""
    quote = "Сессия пользователя закрывается по истечении времени."
    custom_model = {
        "variables": [
            {
                "name": "active",
                "type": "boolean",
                "values": None,
                "min": None,
                "max": None,
                "description": "Признак активной сессии.",
                "source_reference": None,
            }
        ],
        "initial": {"active": True},
        "transitions": [
            {
                "name": "Expire",
                "guard": {"op": "eq", "args": [{"op": "var", "name": "active"}, True]},
                "effects": [{"variable": "active", "value": False}],
                "description": "Истечение времени сессии.",
                "source_reference": quote,
            }
        ],
        "properties": [
            {
                "id": "P_EXPIRE",
                "type": "invariant",
                "expression": {
                    "op": "in",
                    "value": {"op": "var", "name": "active"},
                    "members": [True, False],
                },
                "description": "Признак активности остаётся булевым.",
                "source_reference": quote,
            }
        ],
    }
    custom_audit = {
        "status": "PASSED",
        "coverage": [
            {"quote": quote, "transition_names": ["Expire"], "property_ids": ["P_EXPIRE"]}
        ],
        "findings": [],
        "assumptions": ["Пользовательский сценарий."],
        "limitations": [],
    }
    provider = DeterministicFakeProvider()
    provider.register_scenario(
        ScenarioOverride(
            keyword="Сессия пользователя",
            model_document=custom_model,
            audit_report=custom_audit,
        )
    )
    client = provider.llm_client()

    async def holds(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_HOLDS)

    iteration = await run_iteration(
        client=client,
        requirement_text=quote,
        check_property=holds,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
    )

    assert iteration.status is VerificationStatus.PROPERTY_HOLDS
    assert iteration.model is not None
    assert [t.name for t in iteration.model.transitions] == ["Expire"]
    assert iteration.audit_reports[0].assumptions == ("Пользовательский сценарий.",)


async def test_fake_provider_asgi_app_handles_chat_completions_over_httpx() -> None:
    """``asgi_app()`` обслуживает ``/health`` и ``/v1/chat/completions`` через ASGI-транспорт."""
    provider = DeterministicFakeProvider(mode="supported")
    async_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=provider.asgi_app()),
        base_url="http://fake-llm.local",
    )
    try:
        health = await async_client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        llm_cfg = settings(
            base_url="http://fake-llm.local/v1",
            api_key="fake-asgi-key",
            model="fake-asgi",
            max_attempts=2,
            transport_retries=1,
            transport_backoff_seconds=0.0,
        )
        llm_client = OpenAILLMClient(llm_cfg, http_client=async_client)

        async def holds(model: BehavioralModel, prop: Property) -> VerificationResult:
            _ = (model, prop)
            return VerificationResult.model_validate(CASE_RESULT_HOLDS)

        iteration = await run_iteration(
            client=llm_client,
            requirement_text=ORDERS_V2,
            check_property=holds,
            limits=CycleLimits(build_attempts=1, max_rebuilds=1, explanation_attempts=1),
        )

        assert iteration.status is VerificationStatus.PROPERTY_HOLDS
        assert [req.stage for req in provider.requests] == ["build", "audit"]
    finally:
        await async_client.aclose()
