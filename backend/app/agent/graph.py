"""Итерация агента как явный ациклический граф (DAG): build -> gate -> audit -> check -> explain.

Каждая ступень перестроения развёрнута вперёд в DAG и ограничена лимитом
``max_rebuilds``. При отклонении модели воротами (``self_check``), аудитором
(``audit``) или объяснением (``AGENT_ERROR``) замечания уходят в следующую
сборку. Если лимит перестроений исчерпан или модель повторяет ту же ошибку,
прогон завершается честно без бесконечных циклов.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from typing import Any, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.agent import self_check
from app.agent.auditor import AuditReport, audit_error_report, audit_model
from app.agent.budget import (
    AnalysisBudget,
    AnalysisBudgetExceededError,
    AnalysisCancelledError,
    use_analysis_budget,
)
from app.agent.errors import LLMError, LLMResponseError, ReasoningUnsupportedError
from app.agent.explainer import explain_result
from app.agent.generation import (
    GenerationProfile,
    RunConfigSnapshot,
    assert_snapshot_compatible,
)
from app.agent.llm import LLMClient
from app.agent.metrics import LLMCallMetric, collect_llm_metrics, llm_call_context
from app.agent.modeler import build_model
from app.agent.reasoning import (
    REASONING_ADAPTER_VERSION,
    ReasoningInfo,
    ReasoningPlan,
    aggregate_reasoning_confirmation,
    collect_reasoning_confirmations,
    plan_from_flag,
)
from app.agent.stages import (
    REASON_ANALYSIS_BUDGET_EXCEEDED,
    REASON_AUDIT_ERROR,
    REASON_AUDIT_REJECTED,
    REASON_CANCEL_REQUESTED,
    REASON_CHECK_FAILED,
    REASON_GATE_REJECTED,
    REASON_INVALID_RESPONSE,
    REASON_LLM_UNAVAILABLE,
    REASON_MODEL_INTERPRETATION_ERROR,
    REASON_REASONING_UNSUPPORTED,
    StageEmitter,
    StageReporter,
)
from app.agent.versions import AGENT_LOGIC_VERSION as AGENT_LOGIC_VERSION
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.decision import AnalysisDecision, decide
from app.domain.explanation import summary_for
from app.domain.verdict import combine
from app.domain.verification import (
    RootCause,
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)

logger = logging.getLogger(__name__)


class CheckProperty(Protocol):
    """Как проверить одно свойство модели детерминированным движком."""

    async def __call__(self, model: BehavioralModel, prop: Property) -> VerificationResult:
        """Проверить одно свойство и вернуть результат."""
        ...


ModelHandler = Callable[[BehavioralModel], Awaitable[None]]
AuditHandler = Callable[[BehavioralModel, AuditReport], Awaitable[None]]

_STAGE_MESSAGE_LIMIT = 240

ENGINE_WHEN_AGENT_FAILED = "AGENT"

MAX_REBUILDS = 2

# Ключи маршрутов: их возвращают узлы, по ним идут условные рёбра.
ROUTE_TO_GATE = "gate"
ROUTE_TO_AUDIT = "audit"
ROUTE_TO_CHECK = "check"
ROUTE_TO_EXPLAIN = "explain"
ROUTE_TO_REBUILD = "rebuild"
ROUTE_TO_FINISH = "finish"
ROUTE_TO_FAIL = "fail"


@dataclass(frozen=True, slots=True)
class PropertyCheckRecord:
    """Результат проверки одного свойства конкретной сборки до свёртки (AG-04.4)."""

    build_index: int
    property_id: str
    description: str | None
    result: VerificationResult
    explanation: VerificationExplanation | None = None

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление результата свойства по контракту §8.2."""
        return {
            "build_index": self.build_index,
            "property_id": self.property_id,
            "description": self.description,
            "result": self.result.model_dump(mode="json"),
            "explanation": (
                self.explanation.model_dump(mode="json") if self.explanation is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class CycleLimits:
    """Границы одной итерации агента."""

    build_attempts: int = 3
    max_rebuilds: int = MAX_REBUILDS
    explanation_attempts: int = 3
    audit_attempts: int = 3


@dataclass(frozen=True, slots=True)
class Iteration:
    """Итог одной итерации агента."""

    status: VerificationStatus
    model: BehavioralModel | None
    result: VerificationResult | None
    explanation: VerificationExplanation
    decision: AnalysisDecision
    gate_problems: tuple[str, ...] = ()
    rebuilds: int = 0
    generation: GenerationProfile | None = None
    audit_reports: tuple[AuditReport, ...] = ()
    reasoning_info: ReasoningInfo | None = None
    property_results: tuple[PropertyCheckRecord, ...] = ()
    llm_metrics: tuple[LLMCallMetric, ...] = ()
    reason_code: str | None = None


class CycleState(TypedDict, total=False):
    """Состояние одного прогона графа."""

    # Вход
    client: LLMClient
    requirement_text: str
    check_property: CheckProperty
    limits: CycleLimits
    on_model: ModelHandler | None
    on_audit: AuditHandler | None
    reasoning: bool | None
    reasoning_plan: ReasoningPlan
    emit_stage: StageEmitter | None
    generation: GenerationProfile | None
    budget: AnalysisBudget | None

    # Ход выполнения
    model: BehavioralModel | None
    problems: list[str]
    rebuilds: int
    route: str
    audit_reports: list[AuditReport]
    property_results: list[PropertyCheckRecord]
    terminal_status: VerificationStatus | None
    reason_code: str | None
    current_property_id: str | None

    # Результат
    result: VerificationResult
    explanation: VerificationExplanation
    final: Iteration


async def run_iteration(
    *,
    client: LLMClient,
    requirement_text: str,
    check_property: CheckProperty,
    limits: CycleLimits | None = None,
    on_model: ModelHandler | None = None,
    on_audit: AuditHandler | None = None,
    reasoning: bool | None = None,
    emit_stage: StageEmitter | None = None,
    generation: GenerationProfile | None = None,
    reasoning_plan: ReasoningPlan | None = None,
    run_snapshot: RunConfigSnapshot | None = None,
    budget: AnalysisBudget | None = None,
) -> Iteration:
    """Провести одну итерацию агента по ациклическому графу.

    Args:
        client: Клиент LLM.
        requirement_text: Текст требования.
        check_property: Как проверить одно свойство движком.
        limits: Границы итерации; от ``max_rebuilds`` зависит форма графа.
        on_model: Callback после прохождения ворот и аудита (до проверки TLC).
        on_audit: Сохранение каждой проверенной сборки и отчёта до продолжения графа.
        reasoning: Рассуждать ли модели до ответа; ``None`` — политика по
            умолчанию.
        emit_stage: Callback событий этапов и перестроений.
        generation: Профиль генерации прогона.
        reasoning_plan: Явный план адаптера рассуждений для прогона.
        run_snapshot: Снимок запуска; перед началом проверяется совместимость
            версий кода и конфигурации (при расхождении —
            :class:`~app.agent.generation.ConfigurationUnavailableError`).
        budget: Общий бюджет времени, отмены и лимит выходных токенов прогона.

    Returns:
        Итог итерации с отчётами аудита, результатами свойств и метриками LLM.
    """
    if run_snapshot is not None:
        assert_snapshot_compatible(run_snapshot)

    effective_budget = budget or _budget_from_snapshot(run_snapshot)
    bounds = limits or CycleLimits()
    plan = reasoning_plan or (
        _plan_from_snapshot(run_snapshot) if run_snapshot is not None else plan_from_flag(reasoning)
    )
    effective_flag: bool | None = reasoning if reasoning_plan is None else plan.requested
    state: CycleState = {
        "client": client,
        "requirement_text": requirement_text,
        "check_property": check_property,
        "limits": bounds,
        "on_model": on_model,
        "on_audit": on_audit,
        "reasoning": effective_flag,
        "reasoning_plan": plan,
        "emit_stage": emit_stage,
        "generation": generation,
        "budget": effective_budget,
        "problems": [],
        "rebuilds": 0,
        "audit_reports": [],
        "property_results": [],
    }
    with (
        use_analysis_budget(effective_budget),
        collect_reasoning_confirmations() as call_confirmations,
        collect_llm_metrics() as collected_metrics,
    ):
        finished = cast(CycleState, await _compiled(bounds.max_rebuilds).ainvoke(state))

    final = finished["final"]
    info = ReasoningInfo(
        requested=plan.requested,
        effective_mode=plan.effective_mode,
        capability_state=plan.capability_state,
        confirmation=aggregate_reasoning_confirmation(plan.effective_mode, call_confirmations),
        provider_parameters=dict(plan.provider_parameters),
    )
    return replace(final, reasoning_info=info, llm_metrics=tuple(collected_metrics))


def compiled_graph(max_rebuilds: int = 2) -> Any:
    """Скомпилированный граф: нужен тестам и документации."""
    return _compiled(max_rebuilds)


def graph_mermaid(max_rebuilds: int = 2) -> str:
    """Mermaid-схема графа для документации: узлы и все рёбра."""
    return cast(str, _compiled(max_rebuilds).get_graph().draw_mermaid())


@lru_cache(maxsize=8)
def _compiled(max_rebuilds: int) -> Any:
    """Собрать и скомпилировать DAG под заданный лимит перестроений."""
    if max_rebuilds < 0:
        raise ValueError("max_rebuilds не может быть отрицательным")

    builder = StateGraph(CycleState)
    last = max_rebuilds

    for attempt in range(max_rebuilds + 1):
        builder.add_node(f"build_{attempt}", partial(_build, build_index=attempt))
        builder.add_node(f"gate_{attempt}", partial(_gate, attempt=attempt))
        builder.add_node(f"audit_{attempt}", partial(_audit, attempt=attempt))
        builder.add_node(f"check_{attempt}", partial(_check, attempt=attempt))
        builder.add_node(f"explain_{attempt}", partial(_explain_node, attempt=attempt))

        builder.add_conditional_edges(
            f"build_{attempt}",
            _route,
            {ROUTE_TO_GATE: f"gate_{attempt}", ROUTE_TO_FAIL: "fail"},
        )
        builder.add_conditional_edges(
            f"gate_{attempt}",
            _route,
            {
                ROUTE_TO_AUDIT: f"audit_{attempt}",
                ROUTE_TO_REBUILD: f"build_{attempt + 1}" if attempt < last else "fail",
                ROUTE_TO_FAIL: "fail",
            },
        )
        builder.add_conditional_edges(
            f"audit_{attempt}",
            _route,
            {
                ROUTE_TO_CHECK: f"check_{attempt}",
                ROUTE_TO_REBUILD: f"build_{attempt + 1}" if attempt < last else "fail",
                ROUTE_TO_FAIL: "fail",
            },
        )
        builder.add_conditional_edges(
            f"check_{attempt}",
            _route,
            {ROUTE_TO_EXPLAIN: f"explain_{attempt}", ROUTE_TO_FAIL: "fail"},
        )
        builder.add_conditional_edges(
            f"explain_{attempt}",
            _route,
            {
                ROUTE_TO_FINISH: "finish",
                ROUTE_TO_REBUILD: f"build_{attempt + 1}" if attempt < last else "finish",
                ROUTE_TO_FAIL: "fail",
            },
        )

    builder.add_node("finish", _finish)
    builder.add_node("fail", _fail)

    builder.add_edge(START, "build_0")
    builder.add_edge("finish", END)
    builder.add_edge("fail", END)

    return builder.compile()


def _budget_from_snapshot(snapshot: RunConfigSnapshot | None) -> AnalysisBudget | None:
    if snapshot is None:
        return None
    if snapshot.analysis_total_timeout_seconds is None and snapshot.llm_max_output_tokens is None:
        return None
    if snapshot.analysis_total_timeout_seconds is not None:
        return AnalysisBudget.from_timeout(
            snapshot.analysis_total_timeout_seconds,
            max_output_tokens=snapshot.llm_max_output_tokens,
        )
    return AnalysisBudget(max_output_tokens=snapshot.llm_max_output_tokens)


def _plan_from_snapshot(snapshot: RunConfigSnapshot) -> ReasoningPlan:
    params = dict(snapshot.reasoning_provider_parameters)
    if "reasoning_effort" in params:
        adapter_name = "openai_effort"
        extra_body: dict[str, Any] | None = {"reasoning_effort": params["reasoning_effort"]}
    elif "thinking_type" in params:
        adapter_name = "deepseek_thinking"
        extra_body = {"thinking": {"type": params["thinking_type"]}}
    else:
        adapter_name = (
            "none" if params == {} and snapshot.reasoning_requested is not None else "auto"
        )
        extra_body = None
    return ReasoningPlan(
        requested=snapshot.reasoning_requested,
        effective_mode=snapshot.reasoning_effective_mode,
        capability_state=snapshot.reasoning_capability_state,
        adapter_name=adapter_name,
        adapter_version=REASONING_ADAPTER_VERSION,
        extra_body=extra_body,
        provider_parameters=params,
    )


def _route(state: CycleState) -> str:
    """Прочитать маршрут, который выбрал предыдущий узел."""
    return state["route"]


def _reporter(state: CycleState) -> StageReporter:
    """Репортер событий этого прогона."""
    return StageReporter(state.get("emit_stage"))


def _short(text: str) -> str:
    """Обрезать длинное пояснение до размера строки статуса."""
    if len(text) <= _STAGE_MESSAGE_LIMIT:
        return text
    return text[: _STAGE_MESSAGE_LIMIT - 1].rstrip() + "…"


async def _abort_on_budget(
    reporter: StageReporter,
    stage_id: str,
    error: AnalysisBudgetExceededError | AnalysisCancelledError,
    previous_problems: list[str],
    *,
    property_id: str | None = None,
) -> dict[str, Any]:
    is_cancel = isinstance(error, AnalysisCancelledError)
    reason_code = REASON_CANCEL_REQUESTED if is_cancel else REASON_ANALYSIS_BUDGET_EXCEEDED
    terminal_status = VerificationStatus.CANCELLED if is_cancel else VerificationStatus.TIMEOUT
    await reporter.finish(
        stage_id,
        state="CANCELLED" if is_cancel else "FAILED",
        reason_code=reason_code,
        message=_short(str(error)),
    )
    return {
        "problems": [*previous_problems, str(error)],
        "terminal_status": terminal_status,
        "reason_code": reason_code,
        "current_property_id": property_id,
        "route": ROUTE_TO_FAIL,
    }


async def _build(state: CycleState, *, build_index: int) -> dict[str, Any]:
    """Построить модель по тексту требования и замечаниям."""
    limits = state["limits"]
    problems = state.get("problems", [])
    reporter = _reporter(state)
    stage_id = await reporter.start(
        "build", build_index=build_index, message="Агент строит модель по тексту требования"
    )
    try:
        budget = state.get("budget")
        if budget is not None:
            budget.check_active()
        with llm_call_context("build", build_index=build_index):
            model = await build_model(
                state["client"],
                requirement_text=state["requirement_text"],
                attempts=limits.build_attempts,
                feedback=problems,
                reasoning=state.get("reasoning"),
                reasoning_plan=state.get("reasoning_plan"),
            )
    except (AnalysisBudgetExceededError, AnalysisCancelledError) as error:
        return {
            "model": None,
            **(await _abort_on_budget(reporter, stage_id, error, problems)),
        }
    except ReasoningUnsupportedError as error:
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_REASONING_UNSUPPORTED,
            message=_short(str(error)),
        )
        return {
            "model": None,
            "problems": [*problems, str(error)],
            "reason_code": REASON_REASONING_UNSUPPORTED,
            "route": ROUTE_TO_FAIL,
        }
    except LLMResponseError as error:
        detail = _short("; ".join(error.problems) or str(error))
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_INVALID_RESPONSE,
            message=detail,
        )
        return {
            "model": None,
            "problems": [*problems, *error.problems],
            "reason_code": REASON_INVALID_RESPONSE,
            "route": ROUTE_TO_FAIL,
        }
    except (LLMError, ValidationError) as error:
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_LLM_UNAVAILABLE,
            message=_short(str(error)),
        )
        return {
            "model": None,
            "problems": [*problems, str(error)],
            "reason_code": REASON_LLM_UNAVAILABLE,
            "route": ROUTE_TO_FAIL,
        }
    await reporter.finish(stage_id, state="SUCCEEDED", message="Модель построена")
    return {"model": model, "route": ROUTE_TO_GATE}


async def _gate(state: CycleState, *, attempt: int) -> dict[str, Any]:
    """Проверить модель детерминированными воротами перед аудитом и движком."""
    model = state["model"]
    if model is None:
        return {"route": ROUTE_TO_FAIL}
    reporter = _reporter(state)
    previous = state.get("problems", [])
    stage_id = await reporter.start(
        "gate",
        build_index=attempt,
        message="Ворота проверяют цитаты, содержательность свойств и полноту статусов",
    )
    budget = state.get("budget")
    if budget is not None:
        try:
            budget.check_active()
        except (AnalysisBudgetExceededError, AnalysisCancelledError) as error:
            return await _abort_on_budget(reporter, stage_id, error, previous)

    gate = self_check.check(model, state["requirement_text"])

    if not gate:
        await reporter.finish(stage_id, state="SUCCEEDED", message="Модель прошла ворота")
        return {"route": ROUTE_TO_AUDIT}

    message = _short(gate[0])
    await reporter.finish(
        stage_id, state="FAILED", reason_code=REASON_GATE_REJECTED, message=message
    )
    if gate == previous:
        logger.warning("ворота вернули те же замечания второй раз подряд: %s", "; ".join(gate))
        return {
            "problems": gate,
            "reason_code": REASON_GATE_REJECTED,
            "route": ROUTE_TO_FAIL,
        }

    rebuilds = attempt + 1
    if attempt >= state["limits"].max_rebuilds:
        return {
            "problems": gate,
            "rebuilds": rebuilds,
            "reason_code": REASON_GATE_REJECTED,
            "route": ROUTE_TO_FAIL,
        }
    await reporter.rebuild(
        from_build_index=attempt,
        to_build_index=attempt + 1,
        reason_code=REASON_GATE_REJECTED,
        message=message,
    )
    return {"problems": gate, "rebuilds": rebuilds, "route": ROUTE_TO_REBUILD}


async def _audit(state: CycleState, *, attempt: int) -> dict[str, Any]:
    """Провести независимый аудит модели относительно исходного текста."""
    model = state["model"]
    if model is None:
        return {"route": ROUTE_TO_FAIL}
    reporter = _reporter(state)
    reports = list(state.get("audit_reports", []))
    previous = state.get("problems", [])
    stage_id = await reporter.start(
        "audit",
        build_index=attempt,
        message="Аудитор проверяет полноту правил, статусов и свойств по тексту",
    )
    try:
        budget = state.get("budget")
        if budget is not None:
            budget.check_active()
        with llm_call_context("audit", build_index=attempt):
            report = await audit_model(
                state["client"],
                requirement_text=state["requirement_text"],
                model=model,
                build_index=attempt,
                attempts=state["limits"].audit_attempts,
                reasoning=state.get("reasoning"),
                reasoning_plan=state.get("reasoning_plan"),
            )
    except (AnalysisBudgetExceededError, AnalysisCancelledError) as error:
        return {
            "model": None,
            **(await _abort_on_budget(reporter, stage_id, error, previous)),
        }
    except ReasoningUnsupportedError as error:
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_REASONING_UNSUPPORTED,
            message=_short(str(error)),
        )
        report = audit_error_report(str(error), build_index=attempt)
        audit_handler = state.get("on_audit")
        if audit_handler is not None:
            await audit_handler(model, report)
        return {
            "model": None,
            "problems": [*previous, str(error)],
            "audit_reports": [*reports, report],
            "reason_code": REASON_REASONING_UNSUPPORTED,
            "route": ROUTE_TO_FAIL,
        }
    except (LLMResponseError, LLMError, ValidationError) as error:
        detail = (
            "; ".join(error.problems)
            if isinstance(error, LLMResponseError) and error.problems
            else str(error)
        )
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_AUDIT_ERROR,
            message=_short(detail),
        )
        report = audit_error_report(detail, build_index=attempt)
        audit_handler = state.get("on_audit")
        if audit_handler is not None:
            await audit_handler(model, report)
        return {
            "model": None,
            "problems": [*previous, detail],
            "audit_reports": [*reports, report],
            "reason_code": REASON_AUDIT_ERROR,
            "route": ROUTE_TO_FAIL,
        }

    audit_handler = state.get("on_audit")
    if audit_handler is not None:
        await audit_handler(model, report)
    reports.append(report)
    if report.status == "PASSED":
        await reporter.finish(stage_id, state="SUCCEEDED", message="Аудит модели пройден")
        handler = state.get("on_model")
        if handler is not None:
            await handler(model)
        return {"audit_reports": reports, "route": ROUTE_TO_CHECK}

    feedback = report.feedback_messages() or ["Аудит отклонил модель без описания замечания"]
    message = _short(feedback[0])
    await reporter.finish(
        stage_id, state="FAILED", reason_code=REASON_AUDIT_REJECTED, message=message
    )
    if feedback == previous:
        logger.warning("аудит вернул те же замечания второй раз подряд: %s", "; ".join(feedback))
        return {
            "audit_reports": reports,
            "problems": feedback,
            "reason_code": REASON_AUDIT_REJECTED,
            "route": ROUTE_TO_FAIL,
        }

    if attempt >= state["limits"].max_rebuilds:
        return {
            "audit_reports": reports,
            "problems": feedback,
            "reason_code": REASON_AUDIT_REJECTED,
            "route": ROUTE_TO_FAIL,
        }
    rebuilds = attempt + 1
    await reporter.rebuild(
        from_build_index=attempt,
        to_build_index=attempt + 1,
        reason_code=REASON_AUDIT_REJECTED,
        message=message,
    )
    return {
        "audit_reports": reports,
        "problems": feedback,
        "rebuilds": rebuilds,
        "route": ROUTE_TO_REBUILD,
    }


async def _check(state: CycleState, *, attempt: int) -> dict[str, Any]:
    """Проверить все свойства модели детерминированным движком."""
    model = state["model"]
    if model is None:
        raise RuntimeError("граф дошёл до проверки без модели")
    budget = state.get("budget")
    prior_records = list(state.get("property_results", []))
    current_results: list[VerificationResult] = []
    current_records: list[PropertyCheckRecord] = []
    previous_problems = state.get("problems", [])
    reporter = _reporter(state)

    for prop in model.properties:
        stage_id = await reporter.start(
            "check",
            build_index=attempt,
            property_id=prop.id,
            message=f"Проверка свойства {prop.id}",
        )
        try:
            if budget is not None:
                budget.check_active()
            coro = state["check_property"](model, prop)
            if budget is not None and budget.deadline_monotonic is not None:
                remaining = budget.call_timeout(max(0.001, budget.remaining_seconds() or 0.001))
                try:
                    result = await asyncio.wait_for(coro, timeout=remaining)
                except TimeoutError as error:
                    raise AnalysisBudgetExceededError(
                        "общий бюджет времени анализа исчерпан во время проверки свойства"
                    ) from error
            else:
                result = await coro
        except (AnalysisBudgetExceededError, AnalysisCancelledError) as error:
            abort = await _abort_on_budget(
                reporter,
                stage_id,
                error,
                previous_problems,
                property_id=prop.id,
            )
            return {"property_results": [*prior_records, *current_records], **abort}
        except Exception as error:
            await reporter.finish(
                stage_id,
                state="FAILED",
                reason_code=REASON_CHECK_FAILED,
                message=_short(f"проверка свойства {prop.id} упала: {error}"),
            )
            raise

        await reporter.finish(
            stage_id,
            state="SUCCEEDED",
            message=_short(f"Свойство {prop.id}: {result.status.value}"),
            statistics=result.statistics,
        )
        current_results.append(result)
        current_records.append(
            PropertyCheckRecord(
                build_index=attempt,
                property_id=prop.id,
                description=prop.description,
                result=result,
            )
        )

    return {
        "result": combine(current_results),
        "property_results": [*prior_records, *current_records],
        "route": ROUTE_TO_EXPLAIN,
    }


async def _explain_node(state: CycleState, *, attempt: int) -> dict[str, Any]:
    """Объяснить нарушение; ошибку модели — вернуть в перестройку."""
    model = state["model"]
    if model is None:
        raise RuntimeError("граф дошёл до объяснения без модели")
    reporter = _reporter(state)
    previous = state.get("problems", [])
    stage_id = await reporter.start(
        "explain",
        build_index=attempt,
        message="Агент готовит объяснение результата",
    )
    try:
        budget = state.get("budget")
        if budget is not None:
            budget.check_active()
        with llm_call_context("explain", build_index=attempt):
            result, explanation = await _explain(
                state["client"],
                requirement_text=state["requirement_text"],
                model=model,
                result=state["result"],
                limits=state["limits"],
                reasoning=state.get("reasoning"),
                reasoning_plan=state.get("reasoning_plan"),
            )
    except (AnalysisBudgetExceededError, AnalysisCancelledError) as error:
        return await _abort_on_budget(reporter, stage_id, error, previous)
    except ReasoningUnsupportedError as error:
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_REASONING_UNSUPPORTED,
            message=_short(str(error)),
        )
        return {
            "problems": [*previous, str(error)],
            "reason_code": REASON_REASONING_UNSUPPORTED,
            "route": ROUTE_TO_FAIL,
        }

    records = _attach_explanation_to_records(
        state.get("property_results", []),
        build_index=attempt,
        result=result,
        explanation=explanation,
    )
    if _agent_misread(result, explanation):
        feedback = _semantic_feedback(result, explanation)
        message = _short(feedback[0])
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_MODEL_INTERPRETATION_ERROR,
            message=message,
        )
        rebuilds = attempt + 1
        can_rebuild = attempt < state["limits"].max_rebuilds and feedback != previous
        if can_rebuild:
            await reporter.rebuild(
                from_build_index=attempt,
                to_build_index=attempt + 1,
                reason_code=REASON_MODEL_INTERPRETATION_ERROR,
                message=message,
            )
            return {
                "result": result,
                "explanation": explanation,
                "property_results": records,
                "problems": feedback,
                "rebuilds": rebuilds,
                "route": ROUTE_TO_REBUILD,
            }
        return {
            "result": result,
            "explanation": explanation,
            "property_results": records,
            "route": ROUTE_TO_FINISH,
        }

    await _finish_explain_stage(reporter, stage_id, result, explanation)
    return {
        "result": result,
        "explanation": explanation,
        "property_results": records,
        "route": ROUTE_TO_FINISH,
    }


def _attach_explanation_to_records(
    records: list[PropertyCheckRecord],
    *,
    build_index: int,
    result: VerificationResult,
    explanation: VerificationExplanation,
) -> list[PropertyCheckRecord]:
    if result.status is not VerificationStatus.PROPERTY_VIOLATED or result.property_id is None:
        return list(records)
    updated: list[PropertyCheckRecord] = []
    for rec in records:
        if rec.build_index == build_index and rec.property_id == result.property_id:
            updated.append(replace(rec, result=result, explanation=explanation))
        else:
            updated.append(rec)
    return updated


async def _finish_explain_stage(
    reporter: StageReporter,
    stage_id: str,
    result: VerificationResult,
    explanation: VerificationExplanation,
) -> None:
    """Закрыть этап объяснения: шаблон при сбое LLM отмечен честно."""
    if result.status is not VerificationStatus.PROPERTY_VIOLATED:
        await reporter.finish(stage_id, state="SUCCEEDED", message="Объяснение не требуется")
        return
    if explanation.hypothesis is None:
        await reporter.finish(
            stage_id,
            state="FAILED",
            reason_code=REASON_LLM_UNAVAILABLE,
            message="Не удалось получить объяснение модели, показан шаблонный текст",
        )
        return
    await reporter.finish(stage_id, state="SUCCEEDED", message="Контрпример объяснён")


def _agent_misread(result: VerificationResult, explanation: VerificationExplanation) -> bool:
    """Нарушение относится к модели, а не к требованию?"""
    return (
        result.status is VerificationStatus.PROPERTY_VIOLATED
        and explanation.root_cause is RootCause.AGENT_ERROR
    )


def _semantic_feedback(
    result: VerificationResult,
    explanation: VerificationExplanation,
) -> list[str]:
    """Замечание объяснения в форме, пригодной для перестройки модели."""
    hypothesis = (explanation.hypothesis or explanation.business_summary).strip()
    subject = f"Свойство {result.property_id}: " if result.property_id else ""
    return [
        f"{subject}объяснение признало ошибку модели, а не требования. {hypothesis}",
        "Перестрой модель так, чтобы формула каждого свойства означала ровно то, "
        "что написано в его description и source_reference. Если свойство связывает "
        "два признака, заведи для них отдельные переменные, а не один enum.",
    ]


def _finish(state: CycleState) -> dict[str, Any]:
    """Собрать итог итерации из состояния графа."""
    result = state["result"]
    explanation = state["explanation"]
    if _agent_misread(result, explanation):
        explanation = explanation.model_copy(update={"question": None})
    return {
        "final": Iteration(
            status=result.status,
            model=state["model"],
            result=result,
            explanation=explanation,
            decision=decide(result.status, explanation.root_cause),
            gate_problems=tuple(state.get("problems", [])),
            rebuilds=state.get("rebuilds", 0),
            generation=state.get("generation"),
            audit_reports=tuple(state.get("audit_reports", [])),
            property_results=tuple(state.get("property_results", [])),
            reason_code=state.get("reason_code"),
        )
    }


def _fail(state: CycleState) -> dict[str, Any]:
    """Завершить итерацию честным ``AGENT_ERROR``, ``TIMEOUT`` или ``CANCELLED``."""
    return {
        "final": _agent_failed(
            state.get("problems", []),
            state.get("rebuilds", 0),
            state.get("generation"),
            tuple(state.get("audit_reports", [])),
            tuple(state.get("property_results", [])),
            terminal_status=state.get("terminal_status"),
            reason_code=state.get("reason_code"),
            property_id=state.get("current_property_id"),
            model=state.get("model"),
        ),
    }


async def _explain(
    client: LLMClient,
    *,
    requirement_text: str,
    model: BehavioralModel,
    result: VerificationResult,
    limits: CycleLimits,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> tuple[VerificationResult, VerificationExplanation]:
    """Объяснить нарушение на языке требований либо оставить честный шаблон."""
    fallback = VerificationExplanation(business_summary=summary_for(result.status))
    if result.status is not VerificationStatus.PROPERTY_VIOLATED:
        return result, fallback
    try:
        answered = await explain_result(
            client,
            requirement_text=requirement_text,
            model=model,
            result=result,
            attempts=limits.explanation_attempts,
            reasoning=reasoning,
            reasoning_plan=reasoning_plan,
        )
    except ReasoningUnsupportedError:
        raise
    except (LLMError, ValidationError) as error:
        logger.warning("объяснение контрпримера не получено, остаётся шаблон: %s", error)
        return result, fallback
    enriched = result.model_copy(update={"related_requirements": answered.related_requirements})
    return enriched, answered.explanation


def _agent_failed(
    problems: list[str],
    rebuilds: int,
    generation: GenerationProfile | None,
    audit_reports: tuple[AuditReport, ...] = (),
    property_results: tuple[PropertyCheckRecord, ...] = (),
    *,
    terminal_status: VerificationStatus | None = None,
    reason_code: str | None = None,
    property_id: str | None = None,
    model: BehavioralModel | None = None,
) -> Iteration:
    """Итерация, прерванная агентом, отменой или исчерпанием бюджета времени."""
    detail = "; ".join(problems) or "агент не вернул пригодную модель"
    target_status = terminal_status or VerificationStatus.AGENT_ERROR
    try:
        result = VerificationResult(
            status=target_status,
            property_id=property_id,
            engine=ENGINE_WHEN_AGENT_FAILED,
            error_detail=detail,
        )
    except ValidationError:
        # Пока domain.verification требует property_id для TIMEOUT, честно оставляем AGENT_ERROR
        # с сохранённым Iteration.reason_code=ANALYSIS_BUDGET_EXCEEDED.
        target_status = VerificationStatus.AGENT_ERROR
        result = VerificationResult(
            status=VerificationStatus.AGENT_ERROR,
            engine=ENGINE_WHEN_AGENT_FAILED,
            error_detail=detail,
        )
    return Iteration(
        status=target_status,
        model=model
        if target_status in {VerificationStatus.TIMEOUT, VerificationStatus.CANCELLED}
        else None,
        result=result,
        explanation=VerificationExplanation(business_summary=summary_for(target_status)),
        decision=AnalysisDecision.STOP,
        gate_problems=tuple(problems),
        rebuilds=rebuilds,
        generation=generation,
        audit_reports=audit_reports,
        property_results=property_results,
        reason_code=reason_code,
    )
