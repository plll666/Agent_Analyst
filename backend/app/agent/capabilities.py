"""Умеет ли выбранная модель рассуждать до ответа.

Галочка «рассуждать» на фронте и политика по умолчанию на сервере опираются на
проверку возможностей модели (контракт §6.1). Проверка различает пять
состояний: ``SUPPORTED``, ``ALWAYS_ON``, ``UNSUPPORTED``, ``UNKNOWN`` и
``UNCONFIGURED``.

Кеш привязан к ``llm_config_id(settings)``: любая смена конфигурации, модели,
адаптера или ревизии провайдера сбрасывает прежний результат. Подтверждённые
состояния кешируются на 10 минут, а сбой сети или пробы (``UNKNOWN``) не
превращается в ``UNSUPPORTED`` и ограничивается коротким окном повторной пробы
с явным ``retry_after_seconds``.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.agent import tls
from app.agent.llm import LLMSettings, llm_config_id
from app.agent.reasoning import (
    ReasoningCapabilityState,
    extract_reasoning_signals,
    is_reasoning_rejection_error,
    plan_from_flag,
)

logger = logging.getLogger(__name__)

_PROBE_PROMPT = "Сколько будет 17 умножить на 23? Ответь одним числом."
_PROBE_MAX_TOKENS = 512
_CACHE_TTL_SECONDS = 600.0
_FAILURE_COOLDOWN_SECONDS = 30.0
_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})
_ALWAYS_ON_VALUES = frozenset({"always_on", "always"})


@dataclass(frozen=True, slots=True)
class ReasoningCapability:
    """Ответ на вопрос «можно ли включать рассуждения» (контракт §6.1)."""

    available: bool | None
    always_on: bool = False
    source: str = "unknown"
    detail: str | None = None
    state: ReasoningCapabilityState | None = None
    config_id: str = ""
    checked_at: datetime | None = None
    retry_after_seconds: int | None = None

    def __post_init__(self) -> None:
        if self.state is None:
            object.__setattr__(
                self,
                "state",
                _infer_state(self.available, self.always_on, self.source),
            )

    def as_dict(self) -> dict[str, Any]:
        """Представление для ``reasoning`` в ответе API (контракт §6.1)."""
        return {
            "available": self.available,
            "always_on": self.always_on,
            "source": self.source,
            "detail": self.detail,
            "state": str(self.state),
            "checked_at": self.checked_at.isoformat() if self.checked_at is not None else None,
            "retry_after_seconds": self.retry_after_seconds,
        }


@dataclass(frozen=True, slots=True)
class _ProbeAnswer:
    """Разобранный ответ пробы."""

    observed_reasoning: bool
    rejected: bool = False


_CACHE: dict[str, tuple[float, ReasoningCapability]] = {}


def _infer_state(available: bool | None, always_on: bool, source: str) -> ReasoningCapabilityState:
    if source == "not_configured":
        return ReasoningCapabilityState.UNCONFIGURED
    if available is False:
        return ReasoningCapabilityState.UNSUPPORTED
    if available is True and always_on:
        return ReasoningCapabilityState.ALWAYS_ON
    if available is True:
        return ReasoningCapabilityState.SUPPORTED
    return ReasoningCapabilityState.UNKNOWN


async def detect_reasoning(
    settings: LLMSettings,
    *,
    client: httpx.AsyncClient | None = None,
    use_cache: bool = True,
) -> ReasoningCapability:
    """Определить, поддерживает ли настроенная модель рассуждения.

    Args:
        settings: Настройки провайдера.
        client: HTTP-клиент для пробы; по умолчанию создаётся и закрывается здесь.
        use_cache: Использовать кеш процесса с ключом ``llm_config_id(settings)``.

    Returns:
        Состояние поддержки рассуждений, ``config_id`` и время проверки.
    """
    cfg_id = llm_config_id(settings)
    if not settings.is_configured:
        return ReasoningCapability(
            None,
            always_on=False,
            source="not_configured",
            detail="LLM не настроена",
            state=ReasoningCapabilityState.UNCONFIGURED,
            config_id=cfg_id,
            checked_at=datetime.now(UTC),
            retry_after_seconds=None,
        )

    forced = _forced_capability(settings.reasoning_supported, cfg_id)
    if forced is not None:
        return forced

    if settings.reasoning_adapter.strip().lower() == "none":
        return ReasoningCapability(
            False,
            always_on=False,
            source="adapter",
            detail="адаптер рассуждений отключён (none)",
            state=ReasoningCapabilityState.UNSUPPORTED,
            config_id=cfg_id,
            checked_at=datetime.now(UTC),
            retry_after_seconds=None,
        )

    now = time.monotonic()
    if use_cache:
        cached = _CACHE.get(cfg_id)
        if cached is not None and cached[0] > now:
            expires_at, capability = cached
            if capability.state is ReasoningCapabilityState.UNKNOWN:
                remaining = max(1, math.ceil(expires_at - now))
                return ReasoningCapability(
                    available=capability.available,
                    always_on=capability.always_on,
                    source=capability.source,
                    detail=capability.detail,
                    state=capability.state,
                    config_id=capability.config_id,
                    checked_at=capability.checked_at,
                    retry_after_seconds=remaining,
                )
            return capability

    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=min(10.0, settings.timeout_seconds), verify=tls.client_context()
    )
    checked_at = datetime.now(UTC)
    try:
        capability = await _probe(http, settings, cfg_id, checked_at)
    except Exception as error:  # noqa: BLE001 - проба не должна ломать запуск анализа
        logger.warning("llm: reasoning probe failed: %s", type(error).__name__)
        capability = ReasoningCapability(
            None,
            always_on=False,
            source="probe_failed",
            detail="Проверка поддержки временно недоступна",
            state=ReasoningCapabilityState.UNKNOWN,
            config_id=cfg_id,
            checked_at=checked_at,
            retry_after_seconds=int(_FAILURE_COOLDOWN_SECONDS),
        )
        _CACHE[cfg_id] = (now + _FAILURE_COOLDOWN_SECONDS, capability)
        return capability
    finally:
        if own_client:
            await http.aclose()

    ttl = (
        _FAILURE_COOLDOWN_SECONDS
        if capability.state is ReasoningCapabilityState.UNKNOWN
        else _CACHE_TTL_SECONDS
    )
    _CACHE[cfg_id] = (now + ttl, capability)
    return capability


def capabilities_response(settings: LLMSettings, capability: ReasoningCapability) -> dict[str, Any]:
    """Сформировать ответ ``GET /llm/capabilities`` по контракту §6.1."""
    return {
        "model": settings.model,
        "config_id": capability.config_id or llm_config_id(settings),
        "reasoning": capability.as_dict(),
    }


def reset_cache() -> None:
    """Забыть результаты проверки (нужно тестам и смене настроек)."""
    _CACHE.clear()


def _forced_capability(value: str, config_id: str) -> ReasoningCapability | None:
    """Ответ из ``LLM_REASONING_SUPPORTED``, если задан явно."""
    checked_at = datetime.now(UTC)
    if value in _TRUE_VALUES:
        return ReasoningCapability(
            True,
            always_on=False,
            source="env",
            detail="задано LLM_REASONING_SUPPORTED",
            state=ReasoningCapabilityState.SUPPORTED,
            config_id=config_id,
            checked_at=checked_at,
        )
    if value in _ALWAYS_ON_VALUES:
        return ReasoningCapability(
            True,
            always_on=True,
            source="env",
            detail="задано LLM_REASONING_SUPPORTED",
            state=ReasoningCapabilityState.ALWAYS_ON,
            config_id=config_id,
            checked_at=checked_at,
        )
    if value in _FALSE_VALUES:
        return ReasoningCapability(
            False,
            always_on=False,
            source="env",
            detail="задано LLM_REASONING_SUPPORTED",
            state=ReasoningCapabilityState.UNSUPPORTED,
            config_id=config_id,
            checked_at=checked_at,
        )
    if value == "unknown":
        return ReasoningCapability(
            None,
            always_on=False,
            source="env",
            detail="задано LLM_REASONING_SUPPORTED",
            state=ReasoningCapabilityState.UNKNOWN,
            config_id=config_id,
            checked_at=checked_at,
        )
    return None


async def _probe(
    http: httpx.AsyncClient,
    settings: LLMSettings,
    config_id: str,
    checked_at: datetime,
) -> ReasoningCapability:
    """Проверить модель двумя запросами: без рассуждений и с включёнными."""
    without = await _ask(http, settings, enable_reasoning=False)
    with_reasoning = await _ask(http, settings, enable_reasoning=True)

    if with_reasoning.rejected:
        return ReasoningCapability(
            False,
            always_on=False,
            source="probe",
            detail="провайдер не принимает параметр рассуждений",
            state=ReasoningCapabilityState.UNSUPPORTED,
            config_id=config_id,
            checked_at=checked_at,
        )
    if not with_reasoning.observed_reasoning:
        return ReasoningCapability(
            None,
            always_on=False,
            source="probe",
            detail="Провайдер не подтвердил поддержку рассуждений",
            state=ReasoningCapabilityState.UNKNOWN,
            config_id=config_id,
            checked_at=checked_at,
        )
    if without.rejected or without.observed_reasoning:
        return ReasoningCapability(
            True,
            always_on=True,
            source="probe",
            detail="рассуждения включены всегда",
            state=ReasoningCapabilityState.ALWAYS_ON,
            config_id=config_id,
            checked_at=checked_at,
        )
    return ReasoningCapability(
        True,
        always_on=False,
        source="probe",
        detail=None,
        state=ReasoningCapabilityState.SUPPORTED,
        config_id=config_id,
        checked_at=checked_at,
    )


async def _ask(
    http: httpx.AsyncClient, settings: LLMSettings, *, enable_reasoning: bool
) -> _ProbeAnswer:
    """Один пробный запрос через настроенный адаптер параметров рассуждений."""
    plan = plan_from_flag(
        enable_reasoning,
        reasoning_effort=settings.reasoning_effort,
        adapter_name=settings.reasoning_adapter,
    )
    body: dict[str, Any] = {
        "model": settings.model,
        "messages": [{"role": "user", "content": _PROBE_PROMPT}],
        "max_tokens": _PROBE_MAX_TOKENS,
        "temperature": 0,
    }
    if plan.extra_body:
        body.update(plan.extra_body)

    response = await http.post(
        f"{settings.base_url}/chat/completions",
        headers={"Authorization": f"Bearer {settings.api_key}"},
        json=body,
    )
    if is_reasoning_rejection_error(response.status_code, response.text):
        return _ProbeAnswer(observed_reasoning=False, rejected=True)
    response.raise_for_status()
    tokens, has_content = extract_reasoning_signals(response.json())
    return _ProbeAnswer(observed_reasoning=(tokens > 0 or has_content))
