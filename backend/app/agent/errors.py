"""Исключения агента и адаптера LLM.

Вынесены в отдельный модуль, чтобы ``llm``, ``reasoning`` и ``graph`` могли
различать отказ от режима рассуждений, ошибку конфигурации и ошибку ответа без
циклических импортов. Публичная точка импорта прежняя: :mod:`app.agent.llm`.
"""

from __future__ import annotations


class LLMError(RuntimeError):
    """LLM не ответила или ответила так, что использовать её нельзя."""


class LLMConfigurationError(LLMError):
    """Провайдер не задан: не хватает адреса, модели, ключа или режима."""


class ReasoningUnsupportedError(LLMError):
    """Явно запрошенный режим рассуждений не поддерживается конфигурацией или провайдером."""


class LLMResponseError(LLMError):
    """Модель ответила, но после всех попыток ответ не прошёл проверку."""

    def __init__(self, message: str, problems: list[str]) -> None:
        super().__init__(message)
        self.problems = problems


def public_llm_error(error: BaseException) -> str:
    """Return an application-owned message, never provider bodies or configuration values."""
    if isinstance(error, ReasoningUnsupportedError):
        return "Провайдер не поддерживает выбранный режим рассуждений"
    if isinstance(error, LLMConfigurationError):
        return "Проверьте настройки провайдера LLM"
    if isinstance(error, LLMResponseError):
        return "Ответ LLM не прошёл проверку формата или модели"
    return "Не удалось выполнить запрос к LLM. Повторите попытку позже"
