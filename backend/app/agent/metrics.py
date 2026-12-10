"""Структурированные метрики каждого LLM-вызова.

Контракт спринта 4 (§9):

- Каждая реальная попытка (включая транспортные повторы и повторы схемы) получает
  собственный ``call_id``, ``stage``, ``build_index``, ``attempt`` (с 1 внутри
  этапа сборки), ``outcome`` (``SUCCEEDED | FAILED | CANCELLED``), ``retry_reason``
  и диагностический ``reason_code``.
- Счётчики ``input_tokens``, ``output_tokens``, ``reasoning_tokens``, ``total_tokens``
  неотрицательны или ``None`` при отсутствии данных от провайдера: ноль вместо
  неизвестного значения никогда не подставляется, ``reasoning_tokens`` не оцениваются
  по длительности ответа, ``output_tokens`` и ``reasoning_tokens`` не суммируются.
- Сырой текст chain-of-thought, полные промпты и секреты никогда не сохраняются.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent.reasoning import ReasoningInfo

LLMCallStage = Literal[
    "build",
    "audit",
    "explain",
    "fix_proposal",
    "intent_review",
    "unknown",
]
LLMCallOutcome = Literal["SUCCEEDED", "FAILED", "CANCELLED"]


class UsageCounts(BaseModel):
    """Нормализованные счётчики токенов одного ответа провайдера."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class LLMCallMetric(BaseModel):
    """Метрика одной реальной попытки обращения к LLM (контракт §9)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    call_id: str = Field(min_length=1)
    build_index: int = Field(default=0, ge=0)
    stage: LLMCallStage = "unknown"
    attempt: int = Field(default=1, ge=1)
    model: str
    config_id: str
    prompt_version: str
    started_at: datetime
    duration_ms: int = Field(ge=0)
    outcome: LLMCallOutcome
    retry_reason: str | None = None
    reason_code: str | None = None
    reasoning_info: ReasoningInfo
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    max_output_tokens_requested: int | None = Field(default=None, ge=1)
    token_limit_applied: bool = False
    token_limit_note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое несекретное представление метрики для API и БД."""
        return self.model_dump(mode="json")


def extract_usage_counts(completion: Any) -> UsageCounts:
    """Прочитать доступный ``usage`` ответа без выдумывания отсутствующих нулей."""
    if completion is None:
        return UsageCounts()
    usage = _field(completion, "usage")
    if usage is None:
        return UsageCounts()
    details = _field(usage, "completion_tokens_details")
    return UsageCounts(
        input_tokens=_non_negative_int(_field(usage, "prompt_tokens")),
        output_tokens=_non_negative_int(_field(usage, "completion_tokens")),
        reasoning_tokens=_non_negative_int(_field(details, "reasoning_tokens")),
        total_tokens=_non_negative_int(_field(usage, "total_tokens")),
    )


def _field(obj: Any, name: str) -> Any:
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


def _non_negative_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw >= 0:
        return raw
    return None


_METRICS_TRACE: ContextVar[list[LLMCallMetric] | None] = ContextVar(
    "agent_llm_metrics_trace", default=None
)
_CALL_CONTEXT: ContextVar[tuple[LLMCallStage, int]] = ContextVar(
    "agent_llm_call_context", default=("unknown", 0)
)


@contextmanager
def collect_llm_metrics() -> Iterator[list[LLMCallMetric]]:
    """Собрать метрики всех попыток LLM строго в пределах текущей ``asyncio``-задачи."""
    bucket: list[LLMCallMetric] = []
    token = _METRICS_TRACE.set(bucket)
    try:
        yield bucket
    finally:
        _METRICS_TRACE.reset(token)


def record_llm_metric(metric: LLMCallMetric) -> None:
    """Добавить метрику попытки в коллектор текущей задачи, если он активен."""
    bucket = _METRICS_TRACE.get()
    if bucket is not None:
        bucket.append(metric)


@contextmanager
def llm_call_context(stage: LLMCallStage, build_index: int = 0) -> Iterator[None]:
    """Пометить вызовы LLM внутри этапа DAG (``build``, ``audit``, ``explain``, ...)."""
    token = _CALL_CONTEXT.set((stage, max(0, build_index)))
    try:
        yield
    finally:
        _CALL_CONTEXT.reset(token)


def current_llm_call_context() -> tuple[LLMCallStage, int]:
    """Вернуть ``(stage, build_index)`` для текущей корутины."""
    return _CALL_CONTEXT.get()
