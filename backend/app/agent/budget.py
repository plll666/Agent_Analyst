"""Единый бюджет времени анализа, дедлайны и кооперативная отмена.

Бюджет охватывает весь цикл агента — построение модели, ворота, аудит,
повторы, проверку свойств и объяснение — и пробрасывается в вызовы LLM через
``ContextVar`` без изменения сигнатур доменных или вспомогательных интерфейсов.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime

from app.agent.stages import REASON_ANALYSIS_BUDGET_EXCEEDED, REASON_CANCEL_REQUESTED


class AnalysisBudgetExceededError(RuntimeError):
    """Общий бюджет времени анализа исчерпан на одной из ступеней."""

    reason_code = REASON_ANALYSIS_BUDGET_EXCEEDED


class AnalysisCancelledError(RuntimeError):
    """Оркестратор запросил отмену текущего анализа."""

    reason_code = REASON_CANCEL_REQUESTED


@dataclass(frozen=True, slots=True)
class AnalysisBudget:
    """Неизменяемый бюджет времени, токенов и проверки отмены на один прогон."""

    deadline_monotonic: float | None = None
    total_timeout_seconds: float | None = None
    max_output_tokens: int | None = None
    is_cancelled: Callable[[], bool] | None = None

    @classmethod
    def from_timeout(
        cls,
        timeout_seconds: float,
        *,
        max_output_tokens: int | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> AnalysisBudget:
        """Создать бюджет с относительным общим таймаутом в секундах."""
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds не может быть отрицательным")
        return cls(
            deadline_monotonic=time.monotonic() + timeout_seconds,
            total_timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            is_cancelled=is_cancelled,
        )

    @classmethod
    def from_deadline(
        cls,
        deadline_at: datetime,
        *,
        total_timeout_seconds: float | None = None,
        max_output_tokens: int | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> AnalysisBudget:
        """Создать бюджет из сохранённого UTC-дедлайна ``deadline_at``."""
        aware = deadline_at if deadline_at.tzinfo is not None else deadline_at.replace(tzinfo=UTC)
        remaining = (aware - datetime.now(UTC)).total_seconds()
        return cls(
            deadline_monotonic=time.monotonic() + remaining,
            total_timeout_seconds=total_timeout_seconds,
            max_output_tokens=max_output_tokens,
            is_cancelled=is_cancelled,
        )

    def remaining_seconds(self) -> float | None:
        """Сколько секунд осталось до дедлайна, или ``None``, если дедлайн не задан."""
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def is_exhausted(self) -> bool:
        """Истёк ли установленный дедлайн анализа."""
        return self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic

    def check_active(self) -> None:
        """Проверить отмену и остаток дедлайна до старта операции или повтора."""
        if self.is_cancelled is not None and self.is_cancelled():
            raise AnalysisCancelledError("анализ отменён по запросу пользователя")
        if self.is_exhausted():
            raise AnalysisBudgetExceededError("общий бюджет времени анализа исчерпан")

    def call_timeout(self, default_timeout: float) -> float:
        """Ограничить таймаут очередного вызова оставшимся временем бюджета."""
        self.check_active()
        remaining = self.remaining_seconds()
        if remaining is None:
            return default_timeout
        if remaining <= 0:
            raise AnalysisBudgetExceededError("общий бюджет времени анализа исчерпан")
        return min(default_timeout, remaining)

    def clamp_sleep(self, backoff_seconds: float) -> float:
        """Проверить, не выйдет ли пауза перед повтором за пределы дедлайна."""
        self.check_active()
        remaining = self.remaining_seconds()
        if remaining is not None and remaining <= backoff_seconds:
            raise AnalysisBudgetExceededError(
                "пауза перед повторной попыткой превышает оставшийся бюджет времени"
            )
        return backoff_seconds


_ACTIVE_BUDGET: ContextVar[AnalysisBudget | None] = ContextVar(
    "agent_analysis_budget", default=None
)


@contextmanager
def use_analysis_budget(budget: AnalysisBudget | None) -> Iterator[None]:
    """Привязать бюджет анализа к текущей ``asyncio``-задаче."""
    token = _ACTIVE_BUDGET.set(budget)
    try:
        yield
    finally:
        _ACTIVE_BUDGET.reset(token)


def active_budget() -> AnalysisBudget | None:
    """Вернуть активный бюджет текущей задачи или ``None``."""
    return _ACTIVE_BUDGET.get()
