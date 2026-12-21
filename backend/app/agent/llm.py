"""Клиент LLM: официальный SDK OpenAI и Instructor для структурного ответа.

Почему именно эти две библиотеки:

- **SDK OpenAI** — стандартный клиент для любого OpenAI-совместимого шлюза
  (у нас LiteLLM). Он отвечает за транспорт: соединения, таймауты, разбор
  конверта ``chat/completions`` и ошибки провайдера.
- **Instructor** — библиотека «Pydantic-модель из любой модели». Она добавляет
  схему ответа в запрос, проверяет ответ этой моделью и, если проверка не
  прошла, переспрашивает с текстом ошибки. Поэтому своего цикла «повторить с
  замечаниями» здесь нет.

Строгий режим structured output (``response_format: json_schema``) есть не у
всех провайдеров: в API DeepSeek у ``response_format.type`` допустимы только
``text`` и ``json_object``. Поэтому по умолчанию работает ``Mode.JSON`` —
``json_object`` плюс схема в запросе. Режим можно сменить переменной
``LLM_STRUCTURED_MODE``: ``json`` (по умолчанию), ``tools`` или ``json_schema``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar, cast

import httpx
import openai
from instructor import Mode, from_openai
from instructor.core.client import AsyncInstructor
from instructor.core.exceptions import InstructorRetryException
from pydantic import BaseModel, ValidationError

from app.agent import tls
from app.agent.budget import (
    AnalysisBudget,
    AnalysisBudgetExceededError,
    AnalysisCancelledError,
    active_budget,
)
from app.agent.errors import (
    LLMConfigurationError,
    LLMError,
    LLMResponseError,
    ReasoningUnsupportedError,
)
from app.agent.metrics import (
    LLMCallMetric,
    LLMCallOutcome,
    LLMCallStage,
    current_llm_call_context,
    extract_usage_counts,
    record_llm_metric,
)
from app.agent.reasoning import (
    REASONING_ADAPTER_VERSION,
    OutputTokenLimitDecision,
    ReasoningConfirmation,
    ReasoningInfo,
    ReasoningPlan,
    confirm_reasoning,
    is_reasoning_rejection_error,
    normalize_adapter_name,
    plan_from_flag,
    record_reasoning_confirmation,
    resolve_output_token_limit,
)
from app.agent.stages import (
    REASON_ANALYSIS_BUDGET_EXCEEDED,
    REASON_CANCEL_REQUESTED,
    REASON_INVALID_JSON,
    REASON_INVALID_RESPONSE,
    REASON_LLM_UNAVAILABLE,
    REASON_RATE_LIMIT,
    REASON_REASONING_UNSUPPORTED,
    REASON_TIMEOUT,
)
from app.agent.telemetry import active_trace
from app.domain.input_key import canonical_json
from app.services.diagnostics import bind as diagnostic_bind
from app.services.diagnostics import context as diagnostic_context
from app.services.diagnostics import event as diagnostic_event
from app.services.diagnostics import failure as diagnostic_failure

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)

_STRUCTURED_MODES: dict[str, Mode] = {
    "json": Mode.JSON,
    "tools": Mode.TOOLS,
    "json_schema": Mode.JSON_SCHEMA,
}

__all__ = [
    "LLMClient",
    "LLMConfigurationError",
    "LLMError",
    "LLMFactory",
    "LLMResponseError",
    "LLMSettings",
    "OpenAILLMClient",
    "ReasoningUnsupportedError",
    "client_from_env",
    "llm_config_id",
]


@dataclass(slots=True)
class _ActiveCallState:
    settings: LLMSettings
    config_id: str
    prompt_version: str
    stage: LLMCallStage
    build_index: int
    plan: ReasoningPlan
    token_decision: OutputTokenLimitDecision
    budget: AnalysisBudget | None
    attempt_seq: int = 0
    parse_failures: int = 0
    attempt_started_monotonic: float = 0.0
    attempt_started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    pending_retry_reason: str | None = None
    last_raw_completion: Any = None
    recorded_metrics: list[LLMCallMetric] = field(default_factory=list)
    emitted_for_current_attempt: bool = False


_ACTIVE_CALL: ContextVar[_ActiveCallState | None] = ContextVar(
    "agent_llm_active_call", default=None
)


@dataclass(frozen=True, slots=True)
class LLMSettings:
    """Параметры провайдера, прочитанные из окружения один раз на процесс."""

    base_url: str
    api_key: str
    model: str
    timeout_seconds: float
    max_attempts: int
    structured_mode: str = "json"
    transport_retries: int = 2
    transport_backoff_seconds: float = 0.5
    reasoning_effort: str = "high"
    reasoning_supported: str = "auto"
    configuration_version: str = "1"
    reasoning_adapter: str = "auto"
    max_output_tokens: int | None = None
    token_limit_parameter: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LLMSettings:
        """Собрать настройки из переменных окружения.

        Args:
            env: Источник переменных; по умолчанию — окружение процесса.

        Returns:
            Настройки провайдера.
        """
        source = os.environ if env is None else env
        raw_max_tokens = source.get("LLM_MAX_OUTPUT_TOKENS", "").strip()
        max_output_tokens: int | None = None
        if raw_max_tokens:
            try:
                max_output_tokens = int(raw_max_tokens)
            except ValueError as error:
                raise LLMConfigurationError(
                    "LLM_MAX_OUTPUT_TOKENS: ожидается целое положительное число"
                ) from error
            if max_output_tokens <= 0:
                raise LLMConfigurationError(
                    "LLM_MAX_OUTPUT_TOKENS: ожидается целое положительное число"
                )
        return cls(
            base_url=_api_root(source.get("LLM_BASE_URL", "")),
            api_key=source.get("LLM_API_KEY", "").strip(),
            model=source.get("LLM_MODEL", "").strip(),
            timeout_seconds=float(source.get("LLM_TIMEOUT_SECONDS", "180")),
            max_attempts=max(1, int(source.get("LLM_MAX_ATTEMPTS", "3"))),
            structured_mode=source.get("LLM_STRUCTURED_MODE", "json").strip().lower(),
            transport_retries=max(0, int(source.get("LLM_TRANSPORT_RETRIES", "2"))),
            transport_backoff_seconds=max(
                0.0, float(source.get("LLM_TRANSPORT_BACKOFF_SECONDS", "0.5"))
            ),
            reasoning_effort=source.get("LLM_REASONING_EFFORT", "high").strip() or "high",
            reasoning_supported=source.get("LLM_REASONING_SUPPORTED", "auto").strip().lower(),
            configuration_version=source.get("LLM_CONFIGURATION_VERSION", "1").strip() or "1",
            reasoning_adapter=source.get("LLM_REASONING_ADAPTER", "auto").strip().lower() or "auto",
            max_output_tokens=max_output_tokens,
            token_limit_parameter=source.get("LLM_TOKEN_LIMIT_PARAMETER") or None,
        )

    @property
    def is_configured(self) -> bool:
        """Заданы ли все три обязательных значения."""
        return bool(self.base_url and self.api_key and self.model)

    def missing(self) -> list[str]:
        """Перечислить незаданные переменные — для понятного текста ошибки."""
        names = (
            ("LLM_BASE_URL", self.base_url),
            ("LLM_API_KEY", self.api_key),
            ("LLM_MODEL", self.model),
        )
        return [name for name, value in names if not value]


def llm_config_id(settings: LLMSettings) -> str:
    """Стабильный несекретный идентификатор конфигурации провайдера (контракт §6.1, §7.1).

    Секретный ``api_key`` в расчёт никогда не попадает: ротация ключа не меняет
    смысловой ключ прогона, а смена адреса, модели, ``configuration_version``,
    режима или адаптера рассуждений даёт новый идентификатор.
    """
    payload = {
        "base_url": settings.base_url,
        "model": settings.model,
        "configuration_version": settings.configuration_version,
        "structured_mode": settings.structured_mode,
        "reasoning_effort": settings.reasoning_effort,
        "reasoning_supported": settings.reasoning_supported,
        "reasoning_adapter": settings.reasoning_adapter,
        "reasoning_adapter_version": REASONING_ADAPTER_VERSION,
        "timeout_seconds": settings.timeout_seconds,
        "transport_retries": settings.transport_retries,
        "transport_backoff_seconds": settings.transport_backoff_seconds,
        "max_attempts": settings.max_attempts,
        "max_output_tokens": settings.max_output_tokens,
        "token_limit_parameter": settings.token_limit_parameter,
    }
    digest = hashlib.sha256(canonical_json(payload)).hexdigest()
    return f"sha256:{digest}"


class LLMClient(Protocol):
    """Запрос к модели с ответом, проверенным Pydantic-моделью."""

    async def parse(
        self,
        response_model: type[ModelT],
        *,
        system: str,
        user: str,
        prompt_version: str,
        attempts: int,
        context: Mapping[str, Any] | None = None,
        reasoning: bool | None = None,
        reasoning_plan: ReasoningPlan | None = None,
    ) -> ModelT:
        """Получить ответ модели в виде заполненной Pydantic-модели."""
        ...

    async def aclose(self) -> None:
        """Освободить соединения клиента."""
        ...


LLMFactory = Callable[[], LLMClient]
"""Фабрика клиента: зависимость API, чтобы права проверялись до сети."""


class OpenAILLMClient:
    """Клиент на официальном SDK OpenAI, структура ответа — через Instructor."""

    def __init__(self, settings: LLMSettings, http_client: httpx.AsyncClient | None = None) -> None:
        mode = _STRUCTURED_MODES.get(settings.structured_mode)
        if mode is None:
            raise LLMConfigurationError(
                "LLM_STRUCTURED_MODE: допустимы "
                + ", ".join(sorted(_STRUCTURED_MODES))
            )
        try:
            normalize_adapter_name(settings.reasoning_adapter)
        except ValueError as error:
            raise LLMConfigurationError("Некорректный LLM_REASONING_ADAPTER") from error
        logging.getLogger("instructor").setLevel(logging.CRITICAL)
        self._settings = settings
        self._config_id = llm_config_id(settings)
        self.last_reasoning_confirmation: ReasoningConfirmation = ReasoningConfirmation.UNKNOWN
        self.last_call_metrics: tuple[LLMCallMetric, ...] = ()
        # Повторы разделены: временные отказы провайдера (сеть, таймаут, 429,
        # 5xx) повторяет сам клиент с паузой (``transport_retries``), Instructor
        # — негодный ответ модели, до ``attempts`` попыток. Встроенные повторы
        # SDK выключены: иначе один и тот же отказ умножался бы на два счётчика.
        self._api = openai.AsyncOpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key,
            timeout=settings.timeout_seconds,
            max_retries=0,
            http_client=http_client
            if http_client is not None
            else openai.DefaultAsyncHttpxClient(verify=tls.client_context()),
        )
        self._client: AsyncInstructor = from_openai(self._api, mode=mode)
        self._register_hooks()
        self._client.on("completion:kwargs", _wire_started)
        self._client.on("completion:response", _wire_response)
        self._client.on("completion:error", _wire_failed)
        self._client.on("parse:error", _wire_invalid)

    def _register_hooks(self) -> None:
        self._client.on("completion:kwargs", _on_completion_kwargs)
        self._client.on("completion:response", _on_completion_response)
        self._client.on("parse:error", _on_parse_error)

    async def aclose(self) -> None:
        """Закрыть соединения SDK."""
        await self._api.close()

    async def parse(
        self,
        response_model: type[ModelT],
        *,
        system: str,
        user: str,
        prompt_version: str,
        attempts: int,
        context: Mapping[str, Any] | None = None,
        reasoning: bool | None = None,
        reasoning_plan: ReasoningPlan | None = None,
    ) -> ModelT:
        """Run a typed provider call with correlated diagnostics and reasoning policy."""
        marker = diagnostic_context.set(
            {**diagnostic_context.get(), "prompt_version": prompt_version}
        )
        try:
            return await self._parse_impl(
                response_model,
                system=system,
                user=user,
                prompt_version=prompt_version,
                attempts=attempts,
                context=context,
                reasoning=reasoning,
                reasoning_plan=reasoning_plan,
            )
        except BaseException as error:
            if trace := active_trace.get():
                trace.failed(
                    "CALL_CANCELLED"
                    if isinstance(error, asyncio.CancelledError)
                    else "CALL_FAILED",
                    cancelled=isinstance(error, asyncio.CancelledError),
                )
            raise
        finally:
            diagnostic_context.reset(marker)

    async def _parse_impl(
        self,
        response_model: type[ModelT],
        *,
        system: str,
        user: str,
        prompt_version: str,
        attempts: int,
        context: Mapping[str, Any] | None = None,
        reasoning: bool | None = None,
        reasoning_plan: ReasoningPlan | None = None,
    ) -> ModelT:
        """Запросить ответ и вернуть его проверенной моделью.

        Args:
            response_model: Модель ответа; она же становится схемой запроса.
            system: Системная инструкция.
            user: Пользовательское сообщение с данными задачи.
            prompt_version: Версия промпта — попадает в лог вместе с числом токенов.
            attempts: Сколько всего попыток сделать, включая первую.
            context: Контекст проверки для валидаторов модели ответа.
            reasoning: Рассуждать ли модели до ответа; ``None`` — оставить
                поведение провайдера по умолчанию.
            reasoning_plan: Явный план от :mod:`app.agent.reasoning`.

        Returns:
            Проверенный ответ модели.

        Raises:
            AnalysisBudgetExceededError: общий бюджет анализа исчерпан.
            AnalysisCancelledError: задача отменена до или во время вызова.
            ReasoningUnsupportedError: провайдер отклонил параметр рассуждений.
            LLMResponseError: за отведённые попытки пригодный ответ не получился.
            LLMError: провайдер недоступен или отказал в запросе.
        """
        started = time.monotonic()
        budget = active_budget()
        if budget is not None:
            budget.check_active()

        plan = reasoning_plan or plan_from_flag(
            reasoning,
            reasoning_effort=self._settings.reasoning_effort,
            adapter_name=self._settings.reasoning_adapter,
        )
        requested_max_tokens = (
            budget.max_output_tokens
            if budget is not None and budget.max_output_tokens is not None
            else self._settings.max_output_tokens
        )
        token_decision = resolve_output_token_limit(
            requested_max_tokens, adapter_name=plan.adapter_name
        )
        stage, build_index = current_llm_call_context()
        call_state = _ActiveCallState(
            settings=self._settings,
            config_id=self._config_id,
            prompt_version=prompt_version,
            stage=stage,
            build_index=build_index,
            plan=plan,
            token_decision=token_decision,
            budget=budget,
        )
        extra_body = plan.extra_body
        effective_mode = plan.effective_mode
        transport_attempt = 0

        token = _ACTIVE_CALL.set(call_state)
        try:
            while True:
                if budget is not None:
                    budget.check_active()
                    call_timeout = budget.call_timeout(self._settings.timeout_seconds)
                else:
                    call_timeout = self._settings.timeout_seconds

                create_kwargs: dict[str, Any] = {
                    "model": self._settings.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "response_model": response_model,
                    # Бюджет повторов схемы уменьшается только после реальной
                    # ошибки разбора/валидации; транспортные повторы его не сжигают.
                    "max_retries": max(0, attempts - 1 - call_state.parse_failures),
                    "context": dict(context) if context else None,
                    "temperature": 0,
                    "timeout": call_timeout,
                    "extra_body": extra_body,
                }
                if token_decision.applied_param is not None:
                    create_kwargs[self._settings.token_limit_parameter or "max_tokens"] = (
                        token_decision.applied_param
                    )

                try:
                    coro = self._client.chat.completions.create_with_completion(**create_kwargs)
                    if budget is not None and budget.deadline_monotonic is not None:
                        parsed, completion = await asyncio.wait_for(coro, timeout=call_timeout)
                    else:
                        parsed, completion = await coro
                except asyncio.CancelledError:
                    if call_state.attempt_seq > 0 and not call_state.emitted_for_current_attempt:
                        _emit_attempt_metric(
                            call_state,
                            outcome="CANCELLED",
                            completion=call_state.last_raw_completion,
                            reason_code=REASON_CANCEL_REQUESTED,
                        )
                    raise
                except TimeoutError as error:
                    if call_state.attempt_seq > 0 and not call_state.emitted_for_current_attempt:
                        _emit_attempt_metric(
                            call_state,
                            outcome="FAILED",
                            completion=call_state.last_raw_completion,
                            reason_code=REASON_ANALYSIS_BUDGET_EXCEEDED,
                        )
                    raise AnalysisBudgetExceededError(
                        "общий бюджет времени анализа исчерпан во время запроса к LLM"
                    ) from error
                except InstructorRetryException as error:
                    budget_abort = _find_in_chain(
                        error, (AnalysisBudgetExceededError, AnalysisCancelledError)
                    )
                    if budget_abort is not None:
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            abort_outcome: LLMCallOutcome = (
                                "CANCELLED"
                                if isinstance(budget_abort, AnalysisCancelledError)
                                else "FAILED"
                            )
                            _emit_attempt_metric(
                                call_state,
                                outcome=abort_outcome,
                                completion=call_state.last_raw_completion,
                                reason_code=budget_abort.reason_code,
                            )
                        raise budget_abort from error

                    refusal = _provider_error(error)
                    if refusal is None:
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=error.last_completion,
                                reason_code=REASON_INVALID_RESPONSE,
                            )
                        confirmation = confirm_reasoning(error.last_completion, effective_mode)
                        _log_call(
                            self._settings.model,
                            prompt_version,
                            started,
                            error.last_completion,
                            confirmation,
                        )
                        logger.warning(
                            "llm: prompt_version=%s no usable answer in %s attempts",
                            prompt_version,
                            attempts,
                        )
                        raise LLMResponseError(
                            f"LLM не вернула пригодный ответ за {attempts} попыток",
                            _problems(error),
                        ) from error

                    if extra_body and _is_reasoning_rejection(refusal):
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=call_state.last_raw_completion,
                                reason_code=REASON_REASONING_UNSUPPORTED,
                            )
                        raise ReasoningUnsupportedError(
                            "провайдер отклонил параметр рассуждений"
                        ) from error

                    if _is_retryable_refusal(refusal):
                        retry_reason, retry_code = _transport_failure_info(refusal)
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=call_state.last_raw_completion,
                                reason_code=retry_code,
                            )
                        if await self._pause_before_retry(
                            transport_attempt, refusal, budget=budget
                        ):
                            call_state.pending_retry_reason = retry_reason
                            transport_attempt += 1
                            continue
                    else:
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=error.last_completion,
                                reason_code=REASON_LLM_UNAVAILABLE,
                            )
                    _log_call(
                        self._settings.model,
                        prompt_version,
                        started,
                        error.last_completion,
                        ReasoningConfirmation.UNKNOWN,
                    )
                    raise LLMError("запрос к LLM не удался") from error
                except openai.OpenAIError as error:
                    if extra_body and _is_reasoning_rejection(error):
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=None,
                                reason_code=REASON_REASONING_UNSUPPORTED,
                            )
                        raise ReasoningUnsupportedError(
                            "провайдер отклонил параметр рассуждений"
                        ) from error

                    if _is_retryable_refusal(error):
                        retry_reason, retry_code = _transport_failure_info(error)
                        if (
                            call_state.attempt_seq > 0
                            and not call_state.emitted_for_current_attempt
                        ):
                            _emit_attempt_metric(
                                call_state,
                                outcome="FAILED",
                                completion=None,
                                reason_code=retry_code,
                            )
                        if await self._pause_before_retry(transport_attempt, error, budget=budget):
                            call_state.pending_retry_reason = retry_reason
                            transport_attempt += 1
                            continue
                    elif call_state.attempt_seq > 0 and not call_state.emitted_for_current_attempt:
                        _emit_attempt_metric(
                            call_state,
                            outcome="FAILED",
                            completion=None,
                            reason_code=REASON_LLM_UNAVAILABLE,
                        )
                    _log_call(
                        self._settings.model,
                        prompt_version,
                        started,
                        None,
                        ReasoningConfirmation.UNKNOWN,
                    )
                    raise LLMError("запрос к LLM не удался") from error

                confirmation = confirm_reasoning(completion, effective_mode)
                _emit_attempt_metric(
                    call_state,
                    outcome="SUCCEEDED",
                    completion=completion,
                    reason_code=None,
                )
                self.last_reasoning_confirmation = confirmation
                record_reasoning_confirmation(confirmation)
                _log_call(self._settings.model, prompt_version, started, completion, confirmation)
                return cast(ModelT, parsed)
        finally:
            self.last_call_metrics = tuple(call_state.recorded_metrics)
            _ACTIVE_CALL.reset(token)

    async def _pause_before_retry(
        self,
        attempt: int,
        error: BaseException,
        *,
        budget: AnalysisBudget | None = None,
    ) -> bool:
        """Выдержать паузу перед повтором временного отказа провайдера.

        Returns:
            ``True``, если повтор разрешён; ``False`` — попытки исчерпаны.
        """
        if attempt >= self._settings.transport_retries:
            return False
        delay = self._settings.transport_backoff_seconds * (2**attempt)
        if budget is not None:
            delay = budget.clamp_sleep(delay)
        logger.warning(
            "llm: временный отказ провайдера (%s), повтор %s/%s через %.1f с",
            type(error).__name__,
            attempt + 1,
            self._settings.transport_retries,
            delay,
        )
        if delay > 0:
            await asyncio.sleep(delay)
        return True


def client_from_env(env: Mapping[str, str] | None = None) -> LLMClient:
    """Создать клиента по настройкам окружения.

    Args:
        env: Источник переменных; по умолчанию — окружение процесса.

    Returns:
        Готовый клиент; вызывающая сторона обязана его закрыть.

    Raises:
        LLMConfigurationError: не заданы адрес, модель или ключ.
    """
    settings = LLMSettings.from_env(env)
    if not settings.is_configured:
        raise LLMConfigurationError("LLM не настроена: не заданы " + ", ".join(settings.missing()))
    return OpenAILLMClient(settings)


def _api_root(base_url: str) -> str:
    """Привести адрес к корню API: база может включать ``/chat/completions``."""
    url = base_url.strip().rstrip("/")
    suffix = "/chat/completions"
    return url[: -len(suffix)] if url.endswith(suffix) else url


def _provider_error(error: BaseException) -> openai.OpenAIError | None:
    """Найти отказ провайдера в цепочке причин."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, openai.OpenAIError):
            return current
        current = current.__cause__ or current.__context__
    return None


def _is_reasoning_rejection(error: openai.OpenAIError) -> bool:
    """Проверить, отверг ли провайдер именно параметры рассуждений (400/422)."""
    if not isinstance(error, openai.APIStatusError):
        return False
    return is_reasoning_rejection_error(error.status_code, _provider_error_text(error))


def _provider_error_text(error: openai.OpenAIError) -> str:
    """Read provider text for internal classification only; it may contain secrets."""
    body = getattr(error, "body", None)
    if body is not None:
        return str(body)
    return str(error)


def _is_retryable_refusal(error: openai.OpenAIError) -> bool:
    """Временный отказ провайдера, а не ответ по существу запроса."""
    if isinstance(error, (openai.APIConnectionError, openai.APITimeoutError)):
        return True
    if isinstance(error, (openai.RateLimitError, openai.InternalServerError)):
        return True
    return isinstance(error, openai.APIStatusError) and (
        error.status_code == 429 or error.status_code >= 500
    )


def _problems(error: InstructorRetryException) -> list[str]:
    """Collect validation codes without raw provider values."""
    problems = []
    for attempt in getattr(error, "failed_attempts", None) or ():
        failure = getattr(attempt, "exception", None)
        if failure is None:
            continue
        if isinstance(failure, ValidationError):
            codes = sorted({item["type"] for item in failure.errors()})
            problems.append("Ответ не соответствует схеме: " + ", ".join(codes))
        else:
            problems.append("Не удалось разобрать ответ LLM")
    return problems or ["Не удалось разобрать ответ LLM"]


def _log_call(
    model: str,
    prompt_version: str,
    started: float,
    completion: Any,
    confirmation: ReasoningConfirmation,
) -> None:
    """Записать в лог модель, версию промпта, токены и подтверждение рассуждений."""
    usage = getattr(completion, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    logger.info(
        "llm: model=%s prompt_version=%s reasoning_confirmation=%s prompt_tokens=%s"
        " completion_tokens=%s total_tokens=%s reasoning_tokens=%s duration_ms=%s",
        model,
        prompt_version,
        confirmation.value,
        getattr(usage, "prompt_tokens", None),
        getattr(usage, "completion_tokens", None),
        getattr(usage, "total_tokens", None),
        getattr(details, "reasoning_tokens", None),
        int((time.monotonic() - started) * 1000),
    )


def _on_completion_kwargs(*_args: Any, **_kwargs: Any) -> None:
    """Проверить бюджет до каждой попытки Instructor и открыть её таймер."""
    state = _ACTIVE_CALL.get()
    if state is None:
        return
    if state.budget is not None:
        state.budget.check_active()
    state.attempt_seq += 1
    state.attempt_started_monotonic = time.monotonic()
    state.attempt_started_at = datetime.now(UTC)
    state.last_raw_completion = None
    state.emitted_for_current_attempt = False


def _on_completion_response(response: Any, *_args: Any, **_kwargs: Any) -> None:
    """Запомнить сырой конверт ответа для извлечения usage при parse:error."""
    state = _ACTIVE_CALL.get()
    if state is not None:
        state.last_raw_completion = response


def _on_parse_error(error: Exception, *_args: Any, **_kwargs: Any) -> None:
    """Зафиксировать неудачную попытку разбора JSON или Pydantic-валидации."""
    state = _ACTIVE_CALL.get()
    if state is None or state.emitted_for_current_attempt:
        return
    lowered = str(error).lower()
    is_json_err = "json" in lowered or isinstance(error, ValueError) and "decode" in lowered
    code = REASON_INVALID_JSON if is_json_err else REASON_INVALID_RESPONSE
    _emit_attempt_metric(
        state,
        outcome="FAILED",
        completion=state.last_raw_completion,
        reason_code=code,
    )
    state.parse_failures += 1
    state.pending_retry_reason = "validation_retry"


def _emit_attempt_metric(
    state: _ActiveCallState,
    *,
    outcome: LLMCallOutcome,
    completion: Any,
    reason_code: str | None,
) -> None:
    duration_ms = (
        max(0, int((time.monotonic() - state.attempt_started_monotonic) * 1000))
        if state.attempt_started_monotonic > 0
        else 0
    )
    usage = extract_usage_counts(completion)
    confirmation = (
        confirm_reasoning(completion, state.plan.effective_mode)
        if completion is not None
        else (
            ReasoningConfirmation.NOT_APPLICABLE
            if state.plan.effective_mode.value == "OFF"
            else ReasoningConfirmation.UNKNOWN
        )
    )
    info = ReasoningInfo(
        requested=state.plan.requested,
        effective_mode=state.plan.effective_mode,
        capability_state=state.plan.capability_state,
        confirmation=confirmation,
        provider_parameters=dict(state.plan.provider_parameters),
    )
    metric = LLMCallMetric(
        call_id=diagnostic_context.get().get("call_id", uuid.uuid4().hex),
        build_index=state.build_index,
        stage=state.stage,
        attempt=max(1, state.attempt_seq),
        model=state.settings.model,
        config_id=state.config_id,
        prompt_version=state.prompt_version,
        started_at=state.attempt_started_at,
        duration_ms=duration_ms,
        outcome=outcome,
        retry_reason=state.pending_retry_reason,
        reason_code=reason_code,
        reasoning_info=info,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        total_tokens=usage.total_tokens,
        max_output_tokens_requested=state.token_decision.requested,
        token_limit_applied=state.token_decision.applied,
        token_limit_note=state.token_decision.note,
    )
    state.recorded_metrics.append(metric)
    trace = active_trace.get()
    row = trace.current() if trace is not None else None
    if row is not None:
        row["reasoning_info"] = info.as_dict()
    state.emitted_for_current_attempt = True
    record_llm_metric(metric)


def _find_in_chain(error: BaseException, target_types: tuple[type[Any], ...]) -> Any | None:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, target_types):
            return current
        current = current.__cause__ or current.__context__
    return None


def _transport_failure_info(error: openai.OpenAIError) -> tuple[str, str]:
    if isinstance(error, openai.APITimeoutError):
        return "timeout", REASON_TIMEOUT
    if isinstance(error, openai.APIConnectionError):
        return "transport_connect_error", REASON_LLM_UNAVAILABLE
    if isinstance(error, openai.RateLimitError) or (
        isinstance(error, openai.APIStatusError) and error.status_code == 429
    ):
        return "rate_limit_429", REASON_RATE_LIMIT
    return "server_error_5xx", REASON_LLM_UNAVAILABLE


def _wire_started(*_args: Any, **kwargs: Any) -> None:
    """A fresh ID is allocated for each real provider attempt, including retries."""
    diagnostic_bind(call_id=str(uuid.uuid4()))
    if trace := active_trace.get():
        trace.started(kwargs)
    diagnostic_event("llm.started", dependency="llm", model=kwargs.get("model"))


def _wire_response(completion: Any) -> None:
    """Log only provider-supplied counters; missing usage remains null."""
    if trace := active_trace.get():
        trace.response(completion)
    usage = getattr(completion, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    diagnostic_event(
        "llm.response",
        dependency="llm",
        input_tokens=getattr(usage, "prompt_tokens", None),
        output_tokens=getattr(usage, "completion_tokens", None),
        total_tokens=getattr(usage, "total_tokens", None),
        reasoning_tokens=getattr(details, "reasoning_tokens", None),
    )


def _wire_failed(error: Exception, **_kwargs: Any) -> None:
    """Never copy provider exception text or authentication headers into logs."""
    if trace := active_trace.get():
        trace.failed("PROVIDER_ERROR")
    diagnostic_failure("llm.failed", error)


def _wire_invalid(error: Exception, **_kwargs: Any) -> None:
    """Link validation failures and subsequent retries to the actual call ID."""
    if trace := active_trace.get():
        trace.failed("RESPONSE_INVALID")
    diagnostic_failure("llm.invalid_response", error)
