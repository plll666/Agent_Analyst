"""Предложения точечных правок требований и изолированная проверка смысла.

Контракт спринта 4 (§16):

- Генерация допускается только при ``PROPERTY_VIOLATED`` с причиной
  ``REQUIREMENT_ERROR`` или ``MISSING_RULE``. Ошибка интерпретации ``AGENT_ERROR``
  исправляется циклом построения модели, а не переписыванием текста.
- Правки задаются детерминированными диапазонами ``[start, end)`` по неизменяемому
  исходному тексту: ошибки смещений и неоднозначные фрагменты отклоняются, а не
  привязываются к первому совпадению.
- Валидация запускает полный цикл ``run_iteration`` для кандидата и дополнительно
  сверяет сохранение смысла целевого правила независимо от номеров ``property_id``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, model_validator

from app.agent.budget import (
    AnalysisBudget,
    AnalysisBudgetExceededError,
    AnalysisCancelledError,
    active_budget,
    use_analysis_budget,
)
from app.agent.errors import LLMError, LLMResponseError, ReasoningUnsupportedError, public_llm_error
from app.agent.generation import GenerationProfile, RunConfigSnapshot
from app.agent.graph import AuditHandler, CheckProperty, CycleLimits, Iteration, run_iteration
from app.agent.llm import LLMClient
from app.agent.metrics import collect_llm_metrics, llm_call_context
from app.agent.prompts import (
    FIX_PROPOSAL_PROMPT_VERSION,
    FIX_PROPOSAL_SYSTEM,
    INTENT_REVIEW_PROMPT_VERSION,
    INTENT_REVIEW_SYSTEM,
    fix_proposal_user,
    intent_review_user,
)
from app.agent.reasoning import ReasoningPlan
from app.agent.schema_models import WireBase
from app.agent.stages import (
    REASON_BUSINESS_DECISION_REQUIRED,
    REASON_FIX_NOT_APPLICABLE,
    REASON_INVALID_RESPONSE,
    REASON_LLM_UNAVAILABLE,
    StageEmitter,
)
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.input_key import KEY_ALGORITHM_VERSION, compute_input_key
from app.domain.verification import (
    RootCause,
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)

FixProposalStatus = Literal["READY", "GENERATION_FAILED"]
IntentReviewStatus = Literal["PRESERVED", "CHANGED", "UNKNOWN"]


class FixNotApplicableError(ValueError):
    """Предложение исправления неприменимо к переданному результату прогона."""

    reason_code = REASON_FIX_NOT_APPLICABLE


class InvalidEditError(ValueError):
    """Точечная замена не проходит проверку смещений, цитаты или целостности хеша."""

    reason_code = "INVALID_FIX_EDIT"


class TextEdit(BaseModel):
    """Проверенная точечная замена с Unicode code point смещениями (контракт §16.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: int = Field(ge=0)
    end: int = Field(ge=0)
    original_text: str
    replacement_text: str


class WireFixEdit(WireBase):
    """Замена в ответе LLM; при отсутствии ``start/end`` ищется по уникальному тексту."""

    original_text: str
    replacement_text: str
    anchor_before: str | None = None
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)


class WireFixProposal(WireBase):
    """Структурированный ответ генератора исправления."""

    outcome: Literal["PROPOSED", "BUSINESS_DECISION_REQUIRED"]
    edits: list[WireFixEdit]
    explanation: str = Field(min_length=1)
    behavioral_change: str | None = None
    assumptions: list[str]
    question: str | None = None

    @model_validator(mode="after")
    def _validate_proposal(self, info: ValidationInfo) -> Self:
        context: dict[str, Any] = dict(info.context or {})
        requirement_text = context.get("requirement_text")

        if self.outcome == "BUSINESS_DECISION_REQUIRED":
            if self.edits:
                raise ValueError("при BUSINESS_DECISION_REQUIRED список edits обязан быть пуст")
            if self.question is None or not self.question.strip():
                raise ValueError("при BUSINESS_DECISION_REQUIRED обязателен question")
            return self

        if not self.edits:
            raise ValueError("при outcome='PROPOSED' нужен хотя бы один edit")
        if self.behavioral_change is None or not self.behavioral_change.strip():
            raise ValueError("при outcome='PROPOSED' опишите behavioral_change")
        if isinstance(requirement_text, str):
            try:
                resolved = resolve_wire_edits(requirement_text, self.edits)
                candidate, _digest = apply_text_edits(requirement_text, resolved)
            except InvalidEditError as error:
                raise ValueError(str(error)) from error
            if candidate == requirement_text:
                raise ValueError("предложенные замены не меняют исходный текст требования")
        return self


class WireIntentReview(WireBase):
    """Ответ LLM при сравнении целевого смысла правила до/после исправления."""

    status: IntentReviewStatus
    explanation: str = Field(min_length=1)


class IntentReview(BaseModel):
    """Заключение агента о сохранении смысла проверяемого свойства (§16.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: IntentReviewStatus
    explanation: str

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление ``intent_review`` по контракту §16.2."""
        return self.model_dump(mode="json")


class FixProposalDraft(BaseModel):
    """Сформированный черновик исправления с подтверждённым текстом кандидата."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: FixProposalStatus
    edits: tuple[TextEdit, ...] = ()
    candidate_text: str | None = None
    candidate_sha256: str | None = None
    explanation: str
    behavioral_change: str | None = None
    assumptions: tuple[str, ...] = ()
    reason_code: str | None = None
    question: str | None = None
    prompt_version: str = FIX_PROPOSAL_PROMPT_VERSION

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление предложения для сохранения в API/БД."""
        return self.model_dump(mode="json")


class FixValidationOutcome(BaseModel):
    """Сводный итог проверки кандидата и порог допустимости принятия (§16.2–16.3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_sha256: str
    verification_status: VerificationStatus
    intent_review: IntentReview
    can_accept: bool
    iteration_status: VerificationStatus
    audit_statuses: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление результата проверки предложения."""
        return self.model_dump(mode="json")


@dataclass(frozen=True, slots=True)
class FixValidationResult:
    """Полный результат изолированной проверки кандидата, включая ``Iteration``."""

    outcome: FixValidationOutcome
    iteration: Iteration


def resolve_wire_edits(raw_text: str, wire_edits: Sequence[WireFixEdit]) -> tuple[TextEdit, ...]:
    """Разрешить замены ответа LLM в точные непересекающиеся Unicode ``TextEdit``."""
    resolved: list[TextEdit] = []
    for idx, edit in enumerate(wire_edits):
        if (edit.start is None) != (edit.end is None):
            raise InvalidEditError(
                f"edit[{idx}]: нужно указать либо оба смещения start/end, либо ни одного"
            )
        if edit.start is not None and edit.end is not None:
            start, end = edit.start, edit.end
            if start > end or end > len(raw_text):
                raise InvalidEditError(
                    f"edit[{idx}]: смещения [{start}, {end}) выходят за длину текста"
                )
            if raw_text[start:end] != edit.original_text:
                raise InvalidEditError(
                    f"edit[{idx}]: фрагмент текста по смещениям [{start}, {end}) "
                    "не совпадает с original_text"
                )
        elif edit.original_text:
            hits = _find_exact_occurrences(raw_text, edit.original_text)
            if len(hits) != 1:
                raise InvalidEditError(
                    f"edit[{idx}]: фрагмент {edit.original_text!r} встретился {len(hits)} раз(а); "
                    "требуется ровно одно дословное совпадение"
                )
            start = hits[0]
            end = start + len(edit.original_text)
        else:
            anchor = edit.anchor_before or ""
            if not anchor:
                raise InvalidEditError(
                    f"edit[{idx}]: пустая вставка требует явных start==end или anchor_before"
                )
            hits = _find_exact_occurrences(raw_text, anchor)
            if len(hits) != 1:
                raise InvalidEditError(
                    f"edit[{idx}]: якорь вставки {anchor!r} встретился {len(hits)} раз(а); "
                    "вставка неоднозначна"
                )
            start = end = hits[0] + len(anchor)

        resolved.append(
            TextEdit(
                start=start,
                end=end,
                original_text=edit.original_text,
                replacement_text=edit.replacement_text,
            )
        )

    _validate_edit_set(raw_text, resolved)
    return tuple(sorted(resolved, key=lambda item: (item.start, item.end)))


def apply_text_edits(raw_text: str, edits: Sequence[TextEdit]) -> tuple[str, str]:
    """Одновременно применить проверенные замены к исходнику и вернуть ``(text, sha256)``."""
    _validate_edit_set(raw_text, edits)
    ordered = sorted(edits, key=lambda item: (item.start, item.end))
    parts: list[str] = []
    cursor = 0
    for edit in ordered:
        parts.append(raw_text[cursor : edit.start])
        parts.append(edit.replacement_text)
        cursor = edit.end
    parts.append(raw_text[cursor:])
    candidate = "".join(parts)
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
    return candidate, f"sha256:{digest}"


def fix_proposal_input_key(
    snapshot: RunConfigSnapshot,
    *,
    proposal_id: str,
    candidate_sha256: str,
) -> str:
    """Ключ изолированной проверки кандидата: не пересекается с обычным анализом (§16.2)."""
    return compute_input_key(
        {
            "algorithm": KEY_ALGORITHM_VERSION,
            "kind": "fix_proposal",
            "project_id": snapshot.project_id,
            "proposal_id": proposal_id,
            "candidate_sha256": candidate_sha256,
            "configuration": snapshot.configuration_payload(),
        }
    )


async def generate_fix_proposal(
    client: LLMClient,
    *,
    requirement_text: str,
    model: BehavioralModel,
    result: VerificationResult,
    explanation: VerificationExplanation,
    attempts: int = 3,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> FixProposalDraft:
    """Сгенерировать предложение точечной правки по подтверждённому нарушению."""
    if result.status is not VerificationStatus.PROPERTY_VIOLATED or result.counterexample is None:
        raise FixNotApplicableError(
            "предложение исправления допустимо только для нарушения свойства с контрпримером"
        )
    if explanation.root_cause not in {RootCause.REQUIREMENT_ERROR, RootCause.MISSING_RULE}:
        raise FixNotApplicableError(
            "ошибка интерпретации AGENT_ERROR исправляется циклом моделирования, "
            "а не правкой текста требования"
        )

    budget = active_budget()
    if budget is not None:
        budget.check_active()

    target_prop = next(
        (prop for prop in model.properties if prop.id == result.property_id),
        model.properties[0],
    )
    user_prompt = fix_proposal_user(
        requirement_text,
        property_json=json.dumps(target_prop.model_dump(mode="json"), ensure_ascii=False, indent=2),
        trace_json=json.dumps(
            result.counterexample.model_dump(mode="json"), ensure_ascii=False, indent=2
        ),
        explanation_json=json.dumps(
            explanation.model_dump(mode="json"), ensure_ascii=False, indent=2
        ),
    )

    try:
        with llm_call_context("fix_proposal", build_index=0):
            wire = await client.parse(
                WireFixProposal,
                system=FIX_PROPOSAL_SYSTEM,
                user=user_prompt,
                prompt_version=FIX_PROPOSAL_PROMPT_VERSION,
                attempts=attempts,
                context={"requirement_text": requirement_text},
                reasoning=reasoning,
                reasoning_plan=reasoning_plan,
            )
    except (
        ReasoningUnsupportedError,
        AnalysisBudgetExceededError,
        AnalysisCancelledError,
    ):
        raise
    except LLMResponseError as error:
        detail = public_llm_error(error)
        return FixProposalDraft(
            status="GENERATION_FAILED",
            explanation=detail,
            reason_code=REASON_INVALID_RESPONSE,
        )
    except (LLMError, ValidationError) as error:
        return FixProposalDraft(
            status="GENERATION_FAILED",
            explanation=public_llm_error(error),
            reason_code=REASON_LLM_UNAVAILABLE,
        )

    if wire.outcome == "BUSINESS_DECISION_REQUIRED":
        return FixProposalDraft(
            status="GENERATION_FAILED",
            explanation=wire.explanation.strip(),
            assumptions=tuple(a.strip() for a in wire.assumptions if a.strip()),
            reason_code=REASON_BUSINESS_DECISION_REQUIRED,
            question=wire.question.strip() if wire.question else None,
        )

    edits = resolve_wire_edits(requirement_text, wire.edits)
    candidate_text, candidate_sha256 = apply_text_edits(requirement_text, edits)
    return FixProposalDraft(
        status="READY",
        edits=edits,
        candidate_text=candidate_text,
        candidate_sha256=candidate_sha256,
        explanation=wire.explanation.strip(),
        behavioral_change=wire.behavioral_change.strip() if wire.behavioral_change else None,
        assumptions=tuple(a.strip() for a in wire.assumptions if a.strip()),
        reason_code=None,
        question=None,
    )


async def review_fix_intent(
    client: LLMClient,
    *,
    original_requirement: str,
    candidate_requirement: str,
    original_property: Property,
    candidate_model: BehavioralModel | None,
    original_result: VerificationResult,
    candidate_result: VerificationResult | None,
    attempts: int = 2,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> IntentReview:
    """Проверить сохранение смысла целевого правила без опоры на совпадение ``property_id``."""
    if candidate_model is None or candidate_result is None:
        return IntentReview(
            status="UNKNOWN",
            explanation="Кандидат не дал завершённой модели для сопоставления смысла правила.",
        )

    # Быстрая детерминированная страховка: удаление всех запретов/инвариантов
    # вместо исправления сценария не может пройти как PRESERVED (AG-06.4).
    if original_property.type in {"forbidden_state", "invariant"} and not any(
        prop.type in {"forbidden_state", "invariant"} for prop in candidate_model.properties
    ):
        return IntentReview(
            status="CHANGED",
            explanation=(
                "В модели кандидата отсутствуют запреты или инварианты, "
                "соответствующие исходному ограничению."
            ),
        )

    budget = active_budget()
    if budget is not None:
        budget.check_active()

    user_prompt = intent_review_user(
        original_requirement=original_requirement,
        candidate_requirement=candidate_requirement,
        original_property_json=json.dumps(
            original_property.model_dump(mode="json"), ensure_ascii=False, indent=2
        ),
        candidate_properties_json=json.dumps(
            [prop.model_dump(mode="json") for prop in candidate_model.properties],
            ensure_ascii=False,
            indent=2,
        ),
        original_result_json=json.dumps(
            original_result.model_dump(mode="json"), ensure_ascii=False, indent=2
        ),
        candidate_result_json=json.dumps(
            candidate_result.model_dump(mode="json"), ensure_ascii=False, indent=2
        ),
    )

    try:
        with llm_call_context("intent_review", build_index=0):
            wire = await client.parse(
                WireIntentReview,
                system=INTENT_REVIEW_SYSTEM,
                user=user_prompt,
                prompt_version=INTENT_REVIEW_PROMPT_VERSION,
                attempts=attempts,
                reasoning=reasoning,
                reasoning_plan=reasoning_plan,
            )
    except (
        ReasoningUnsupportedError,
        AnalysisBudgetExceededError,
        AnalysisCancelledError,
    ):
        raise
    except (LLMResponseError, LLMError, ValidationError) as error:
        return IntentReview(
            status="UNKNOWN",
            explanation=public_llm_error(error),
        )

    return IntentReview(status=wire.status, explanation=wire.explanation.strip())


async def validate_fix_proposal(
    client: LLMClient,
    *,
    proposal: FixProposalDraft,
    original_requirement: str,
    original_property: Property,
    original_result: VerificationResult,
    check_property: CheckProperty,
    limits: CycleLimits | None = None,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
    emit_stage: StageEmitter | None = None,
    generation: GenerationProfile | None = None,
    budget: AnalysisBudget | None = None,
    on_audit: AuditHandler | None = None,
) -> FixValidationResult:
    """Проверить кандидата полным циклом ``build/gate/audit/TLC/explain`` + ``intent_review``."""
    if (
        proposal.status != "READY"
        or proposal.candidate_text is None
        or proposal.candidate_sha256 is None
    ):
        raise FixNotApplicableError("можно проверять только готовый кандидат в статусе READY")

    actual_sha256 = f"sha256:{hashlib.sha256(proposal.candidate_text.encode('utf-8')).hexdigest()}"
    if actual_sha256 != proposal.candidate_sha256:
        raise InvalidEditError("хеш текста кандидата не совпадает с candidate_sha256")

    iteration = await run_iteration(
        client=client,
        requirement_text=proposal.candidate_text,
        check_property=check_property,
        limits=limits,
        reasoning=reasoning,
        reasoning_plan=reasoning_plan,
        emit_stage=emit_stage,
        generation=generation,
        budget=budget,
        on_audit=on_audit,
    )

    with (
        use_analysis_budget(budget),
        collect_llm_metrics() as intent_metrics,
    ):
        review = await review_fix_intent(
            client,
            original_requirement=original_requirement,
            candidate_requirement=proposal.candidate_text,
            original_property=original_property,
            candidate_model=iteration.model,
            original_result=original_result,
            candidate_result=iteration.result,
            reasoning=reasoning,
            reasoning_plan=reasoning_plan,
        )

    merged_iteration = replace(iteration, llm_metrics=(*iteration.llm_metrics, *intent_metrics))
    can_accept = (
        merged_iteration.status is VerificationStatus.PROPERTY_HOLDS
        and review.status == "PRESERVED"
    )
    outcome = FixValidationOutcome(
        candidate_sha256=proposal.candidate_sha256,
        verification_status=merged_iteration.status,
        intent_review=review,
        can_accept=can_accept,
        iteration_status=merged_iteration.status,
        audit_statuses=tuple(report.status for report in merged_iteration.audit_reports),
    )
    return FixValidationResult(outcome=outcome, iteration=merged_iteration)


def _find_exact_occurrences(text: str, sub: str) -> list[int]:
    positions: list[int] = []
    pos = text.find(sub)
    while pos != -1:
        positions.append(pos)
        pos = text.find(sub, pos + 1)
    return positions


def _validate_edit_set(raw_text: str, edits: Sequence[TextEdit]) -> None:
    if not edits:
        raise InvalidEditError("список замен edits не может быть пуст")
    ordered = sorted(edits, key=lambda item: (item.start, item.end))
    prev_end = -1
    prev_insert: int | None = None
    for idx, edit in enumerate(ordered):
        if edit.start > edit.end or edit.end > len(raw_text):
            raise InvalidEditError(
                f"edit[{idx}]: смещения [{edit.start}, {edit.end}) выходят за границы текста"
            )
        if raw_text[edit.start : edit.end] != edit.original_text:
            raise InvalidEditError(
                f"edit[{idx}]: raw_text[{edit.start}:{edit.end}] не совпадает с original_text"
            )
        if edit.start < prev_end:
            raise InvalidEditError("диапазоны замен в edits пересекаются")
        if edit.start == edit.end:
            if prev_insert is not None and prev_insert == edit.start:
                raise InvalidEditError("две вставки по одному и тому же смещению недопустимы")
            prev_insert = edit.start
        prev_end = edit.end
