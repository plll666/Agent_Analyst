"""Детерминированные объяснения карты процесса и трасс контрпримера.

Модуль **не** генерирует граф достижимых состояний (этим занимается детерминированный
backend) и **не** вызывает LLM: он объясняет реальные переходы, привязывает их
цитаты к достоверным смещениям/страницам PDF и проверяет трассу на соответствие
модели до показа пользователю.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.agent.citations import CitationSpan, SourceFragment, resolve_citation
from app.domain.behavioral_model import BehavioralModel
from app.domain.verification import Counterexample


class TraceModelMismatchError(ValueError):
    """Трасса контрпримера не соответствует переходам или переменным модели."""

    reason_code = "TRACE_MODEL_MISMATCH"


@dataclass(frozen=True, slots=True)
class TransitionExplanation:
    """Объяснение одного реального перехода модели с цитатой и позицией в тексте."""

    transition_name: str
    description: str | None
    source_reference: str | None
    citation_span: CitationSpan | None = None

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление перехода для API и фронтенда."""
        span = self.citation_span
        return {
            "transition_name": self.transition_name,
            "description": self.description,
            "source_reference": self.source_reference,
            "citation": (
                {
                    "quote": span.quote,
                    "start": span.start,
                    "end": span.end,
                    "page_number": span.page_number,
                    "source_locator": span.source_locator,
                }
                if span is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class TraceStepAnnotation:
    """Аннотация одного шага контрпримера на карте процесса (контракт §15)."""

    number: int
    transition: str | None
    state: dict[str, Any]
    changed_variables: tuple[str, ...]
    narrative: str | None
    source_reference: str | None
    citation_span: CitationSpan | None = None

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление шага трассы."""
        span = self.citation_span
        return {
            "number": self.number,
            "transition": self.transition,
            "state": dict(self.state),
            "changed_variables": list(self.changed_variables),
            "narrative": self.narrative,
            "source_reference": self.source_reference,
            "citation": (
                {
                    "quote": span.quote,
                    "start": span.start,
                    "end": span.end,
                    "page_number": span.page_number,
                    "source_locator": span.source_locator,
                }
                if span is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class ProcessMapExplanation:
    """Полное объяснение переходов модели и шагов выбранного контрпримера."""

    transitions: tuple[TransitionExplanation, ...]
    trace_annotations: tuple[TraceStepAnnotation, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление для API карты процесса."""
        return {
            "transitions": [item.as_dict() for item in self.transitions],
            "trace_annotations": [step.as_dict() for step in self.trace_annotations],
        }


def explain_process_map(
    model: BehavioralModel,
    requirement_text: str,
    *,
    counterexample: Counterexample | None = None,
    scenario_lines: Sequence[str] = (),
    fragments: Sequence[SourceFragment] = (),
    source_modified: bool = False,
) -> ProcessMapExplanation:
    """Построить объяснения переходов модели и аннотацию трассы без домысливания.

    Args:
        model: Доменная модель, по которой построен граф на backend.
        requirement_text: Исходный текст требования для разрешения цитат и смещений.
        counterexample: Трасса контрпримера (если выбрана).
        scenario_lines: Бизнес-описание шагов (по одному предложению на шаг).
        fragments: Фрагменты импортированного PDF/DOCX со страницами.
        source_modified: Менялся ли текст требования вручную после импорта.

    Returns:
        Детерминированные объяснения переходов и аннотированные шаги трассы.

    Raises:
        TraceModelMismatchError: трасса ссылается на несуществующий переход или
            несовместимый набор переменных модели.
    """
    var_names = {var.name for var in model.variables}
    transitions_by_name = {transition.name: transition for transition in model.transitions}

    explained_transitions: list[TransitionExplanation] = []
    spans_by_name: dict[str, CitationSpan | None] = {}
    for transition in model.transitions:
        span = (
            resolve_citation(
                requirement_text,
                transition.source_reference,
                fragments=fragments,
                source_modified=source_modified,
            )
            if transition.source_reference
            else None
        )
        spans_by_name[transition.name] = span
        explained_transitions.append(
            TransitionExplanation(
                transition_name=transition.name,
                description=transition.description,
                source_reference=transition.source_reference,
                citation_span=span,
            )
        )

    annotations: list[TraceStepAnnotation] = []
    if counterexample is not None:
        prev_state: Mapping[str, Any] | None = None
        for idx, step in enumerate(counterexample.steps):
            if set(step.state.keys()) != var_names:
                raise TraceModelMismatchError(
                    f"шаг {step.number}: переменные трассы {sorted(step.state.keys())} "
                    f"не совпадают с моделью {sorted(var_names)}"
                )
            if step.number == 0 and step.transition is not None:
                raise TraceModelMismatchError("начальный шаг 0 не должен содержать переход")
            source_ref: str | None = None
            span_step: CitationSpan | None = None
            if step.number > 0:
                if step.transition is None or step.transition not in transitions_by_name:
                    raise TraceModelMismatchError(
                        f"шаг {step.number}: переход {step.transition!r} отсутствует в модели"
                    )
                source_ref = transitions_by_name[step.transition].source_reference
                span_step = spans_by_name.get(step.transition)

            changed = (
                tuple(
                    sorted(
                        key
                        for key, val in step.state.items()
                        if prev_state is not None and prev_state.get(key) != val
                    )
                )
                if prev_state is not None
                else ()
            )
            narrative = scenario_lines[idx].strip() if idx < len(scenario_lines) else None
            annotations.append(
                TraceStepAnnotation(
                    number=step.number,
                    transition=step.transition,
                    state=dict(step.state),
                    changed_variables=changed,
                    narrative=narrative or None,
                    source_reference=source_ref,
                    citation_span=span_step,
                )
            )
            prev_state = step.state

    return ProcessMapExplanation(
        transitions=tuple(explained_transitions),
        trace_annotations=tuple(annotations),
    )
