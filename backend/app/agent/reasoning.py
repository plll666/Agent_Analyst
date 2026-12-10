"""Версионированный адаптер рассуждений, политика запуска и подтверждение провайдера.

Контракт спринта 4 (§6):

- Разделение ``requested`` (выбор пользователя), ``effective_mode`` (что реально
  попросили у провайдера) и ``confirmation`` (подтвердил ли провайдер в ответе).
- Запрет молчаливого отката при отклонении режима рассуждений и запрет отправки
  неподдерживаемого параметра при ``capability_state=UNSUPPORTED``.
- Извлечение факта рассуждений из ответа провайдера без сохранения и логирования
  сырого текста внутренних рассуждений (chain-of-thought).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agent.errors import ReasoningUnsupportedError

REASONING_ADAPTER_VERSION = "reasoning-adapter-2026-12-02.1"
"""Версия адаптера параметров рассуждений; входит в ключ прогона."""

SUPPORTED_REASONING_ADAPTERS: frozenset[str] = frozenset(
    {"auto", "openai_effort", "deepseek_thinking", "none"}
)
"""Допустимые профили адаптера параметров для шлюза LLM."""

ReasoningScalar = str | int | float | bool

_REJECTED_KEY_MARKERS = (
    "reasoning_effort",
    "enable_thinking",
    "thinking.type",
    '"thinking"',
    "'thinking'",
)
_REJECTED_VERBS = ("unsupported", "unknown", "invalid", "not supported", "unrecognized", "extra")

_REASONING_TRACE: ContextVar[list[ReasoningConfirmation] | None] = ContextVar(
    "agent_reasoning_confirmations", default=None
)


class ReasoningCapabilityState(StrEnum):
    """Состояние поддержки рассуждений настроенной моделью (контракт §6.1)."""

    SUPPORTED = "SUPPORTED"
    ALWAYS_ON = "ALWAYS_ON"
    UNSUPPORTED = "UNSUPPORTED"
    UNKNOWN = "UNKNOWN"
    UNCONFIGURED = "UNCONFIGURED"


class ReasoningEffectiveMode(StrEnum):
    """Фактический режим рассуждений, переданный провайдеру (контракт §6.2)."""

    ON = "ON"
    OFF = "OFF"
    PROVIDER_DEFAULT = "PROVIDER_DEFAULT"


class ReasoningConfirmation(StrEnum):
    """Подтверждение рассуждений по фактическому ответу провайдера (контракт §6.2)."""

    CONFIRMED = "CONFIRMED"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass(frozen=True, slots=True)
class ReasoningPlan:
    """Вычисленный план передачи рассуждений во все вызовы LLM одного прогона."""

    requested: bool | None
    effective_mode: ReasoningEffectiveMode
    capability_state: ReasoningCapabilityState
    adapter_name: str
    adapter_version: str
    extra_body: dict[str, Any] | None
    provider_parameters: dict[str, ReasoningScalar]


class ReasoningInfo(BaseModel):
    """Публичный отчёт о режиме рассуждений прогона для API (контракт §6.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requested: bool | None
    effective_mode: ReasoningEffectiveMode
    capability_state: ReasoningCapabilityState
    confirmation: ReasoningConfirmation
    provider_parameters: dict[str, ReasoningScalar] = Field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое несекретное представление ``reasoning_info``."""
        return self.model_dump(mode="json")


def normalize_adapter_name(adapter_name: str) -> str:
    """Нормализовать и проверить имя адаптера параметров рассуждений."""
    normalized = adapter_name.strip().lower() or "auto"
    if normalized not in SUPPORTED_REASONING_ADAPTERS:
        allowed = ", ".join(sorted(SUPPORTED_REASONING_ADAPTERS))
        raise ValueError(f"LLM_REASONING_ADAPTER={adapter_name!r}: допустимы {allowed}")
    return normalized


def resolve_reasoning_plan(
    *,
    requested: bool | None,
    capability_state: ReasoningCapabilityState,
    reasoning_effort: str = "high",
    adapter_name: str = "auto",
) -> ReasoningPlan:
    """Вычислить политику и разрешённые параметры запроса для LLM.

    Реализует матрицу контракта §6.2 без молчаливого отката:
    ``UNSUPPORTED + true``, ``ALWAYS_ON + false`` и явный выбор при
    ``UNCONFIGURED`` завершаются ``ReasoningUnsupportedError``.

    Args:
        requested: Выбор пользователя (``True`` / ``False`` / ``None``).
        capability_state: Состояние проверки возможностей провайдера.
        reasoning_effort: Уровень усилия из настроек окружения.
        adapter_name: Имя адаптера параметров провайдера.

    Returns:
        План с фактическим режимом и безопасным словарём параметров.
    """
    adapter = normalize_adapter_name(adapter_name)
    effort = reasoning_effort.strip() or "high"
    effective_mode, send_param = _apply_policy(requested, capability_state)
    extra_body, provider_parameters = _build_parameters(
        adapter=adapter,
        effective_mode=effective_mode,
        send_param=send_param,
        effort=effort,
    )
    return ReasoningPlan(
        requested=requested,
        effective_mode=effective_mode,
        capability_state=capability_state,
        adapter_name=adapter,
        adapter_version=REASONING_ADAPTER_VERSION,
        extra_body=extra_body,
        provider_parameters=provider_parameters,
    )


def plan_from_flag(
    reasoning: bool | None,
    *,
    reasoning_effort: str = "high",
    adapter_name: str = "auto",
) -> ReasoningPlan:
    """Построить план по одному флагу вызова (когда capabilities не передавались)."""
    return resolve_reasoning_plan(
        requested=reasoning,
        capability_state=ReasoningCapabilityState.UNKNOWN,
        reasoning_effort=reasoning_effort,
        adapter_name=adapter_name,
    )


def _apply_policy(
    requested: bool | None, capability_state: ReasoningCapabilityState
) -> tuple[ReasoningEffectiveMode, bool]:
    if capability_state is ReasoningCapabilityState.SUPPORTED:
        if requested is False:
            return ReasoningEffectiveMode.OFF, True
        return ReasoningEffectiveMode.ON, True

    if capability_state is ReasoningCapabilityState.ALWAYS_ON:
        if requested is False:
            raise ReasoningUnsupportedError(
                "Модель рассуждает всегда и не поддерживает отключение режима рассуждений"
            )
        return ReasoningEffectiveMode.ON, True

    if capability_state is ReasoningCapabilityState.UNSUPPORTED:
        if requested is True:
            raise ReasoningUnsupportedError(
                "Модель или провайдер не поддерживают режим рассуждений"
            )
        # При UNSUPPORTED + false/null не отправляем неподдерживаемый параметр провайдеру.
        return ReasoningEffectiveMode.OFF, False

    if capability_state is ReasoningCapabilityState.UNCONFIGURED:
        if requested is not None:
            raise ReasoningUnsupportedError(
                "LLM не настроена: явный выбор режима рассуждений недоступен"
            )
        return ReasoningEffectiveMode.PROVIDER_DEFAULT, False

    # UNKNOWN
    if requested is True:
        return ReasoningEffectiveMode.ON, True
    if requested is False:
        return ReasoningEffectiveMode.OFF, True
    return ReasoningEffectiveMode.PROVIDER_DEFAULT, False


def _build_parameters(
    *,
    adapter: str,
    effective_mode: ReasoningEffectiveMode,
    send_param: bool,
    effort: str,
) -> tuple[dict[str, Any] | None, dict[str, ReasoningScalar]]:
    if (
        not send_param
        or adapter == "none"
        or effective_mode is ReasoningEffectiveMode.PROVIDER_DEFAULT
    ):
        return None, {}

    if adapter in ("auto", "openai_effort"):
        chosen = effort if effective_mode is ReasoningEffectiveMode.ON else "none"
        return {"reasoning_effort": chosen}, {"reasoning_effort": chosen}

    if adapter == "deepseek_thinking":
        thinking_type = "enabled" if effective_mode is ReasoningEffectiveMode.ON else "disabled"
        return {"thinking": {"type": thinking_type}}, {"thinking_type": thinking_type}

    return None, {}


def extract_reasoning_signals(completion: Any) -> tuple[int, bool]:
    """Проверить наличие признаков рассуждений в ответе провайдера.

    Возвращает число ``reasoning_tokens`` (0, если не передано) и флаг наличия
    непустого поля рассуждений в сообщении (само содержимое нигде не хранится).
    """
    usage = _field(completion, "usage")
    details = _field(usage, "completion_tokens_details")
    raw_tokens = _field(details, "reasoning_tokens")
    tokens = int(raw_tokens) if isinstance(raw_tokens, (int, float)) and raw_tokens > 0 else 0

    has_content = False
    choices = _field(completion, "choices")
    if isinstance(choices, Sequence) and not isinstance(choices, (str, bytes)) and choices:
        message = _field(choices[0], "message")
        for key in ("reasoning_content", "reasoning"):
            raw = _field(message, key)
            if isinstance(raw, str) and raw.strip():
                has_content = True
                break
    return tokens, has_content


def confirm_reasoning(
    completion: Any, effective_mode: ReasoningEffectiveMode
) -> ReasoningConfirmation:
    """Оценить, подтвердил ли провайдер выполнение рассуждений в ответе."""
    if effective_mode is ReasoningEffectiveMode.OFF:
        return ReasoningConfirmation.NOT_APPLICABLE
    if completion is None:
        return ReasoningConfirmation.UNKNOWN
    tokens, has_content = extract_reasoning_signals(completion)
    if tokens > 0 or has_content:
        return ReasoningConfirmation.CONFIRMED
    return ReasoningConfirmation.UNKNOWN


def aggregate_reasoning_confirmation(
    effective_mode: ReasoningEffectiveMode,
    call_confirmations: Sequence[ReasoningConfirmation],
) -> ReasoningConfirmation:
    """Свести подтверждения всех применимых вызовов LLM в итог прогона (§6.2)."""
    if effective_mode is ReasoningEffectiveMode.OFF:
        return ReasoningConfirmation.NOT_APPLICABLE
    if call_confirmations and all(
        item is ReasoningConfirmation.CONFIRMED for item in call_confirmations
    ):
        return ReasoningConfirmation.CONFIRMED
    return ReasoningConfirmation.UNKNOWN


def is_reasoning_rejection_error(status_code: int | None, body_text: str) -> bool:
    """Распознать 400/422-отказ провайдера на параметр режима рассуждений."""
    if status_code not in (400, 422):
        return False
    lowered = body_text.lower()
    if any(marker in lowered for marker in _REJECTED_KEY_MARKERS):
        return True
    has_subject = "reasoning" in lowered or "thinking" in lowered
    return has_subject and any(verb in lowered for verb in _REJECTED_VERBS)


def record_reasoning_confirmation(confirmation: ReasoningConfirmation) -> None:
    """Сохранить подтверждение текущего вызова в изолированной задаче итерации."""
    bucket = _REASONING_TRACE.get()
    if bucket is not None:
        bucket.append(confirmation)


@contextmanager
def collect_reasoning_confirmations() -> Iterator[list[ReasoningConfirmation]]:
    """Собрать подтверждения вызовов LLM строго в пределах текущей asyncio-задачи."""
    bucket: list[ReasoningConfirmation] = []
    token = _REASONING_TRACE.set(bucket)
    try:
        yield bucket
    finally:
        _REASONING_TRACE.reset(token)


def _field(obj: Any, name: str) -> Any:
    """Безопасно прочитать атрибут, ``model_extra`` или ключ словаря."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is not None:
        return value
    extra = getattr(obj, "model_extra", None)
    if isinstance(extra, Mapping):
        return extra.get(name)
    return None


@dataclass(frozen=True, slots=True)
class OutputTokenLimitDecision:
    """Решение адаптера по ограничению выходных токенов одного вызова (AG-05.4 P1)."""

    requested: int | None
    applied_param: int | None
    applied: bool
    note: str | None = None


def resolve_output_token_limit(
    max_output_tokens: int | None,
    *,
    adapter_name: str = "auto",
    supports_token_limit: bool = True,
) -> OutputTokenLimitDecision:
    """Определить, передавать ли ``max_tokens`` провайдеру и как зафиксировать результат."""
    if max_output_tokens is None:
        return OutputTokenLimitDecision(
            requested=None,
            applied_param=None,
            applied=False,
            note=None,
        )
    if max_output_tokens <= 0:
        raise ValueError("max_output_tokens должен быть положительным целым числом")
    normalized = normalize_adapter_name(adapter_name)
    if not supports_token_limit or normalized == "none":
        return OutputTokenLimitDecision(
            requested=max_output_tokens,
            applied_param=None,
            applied=False,
            note="лимит выходных токенов не поддерживается выбранным адаптером провайдера",
        )
    return OutputTokenLimitDecision(
        requested=max_output_tokens,
        applied_param=max_output_tokens,
        applied=True,
        note=None,
    )
