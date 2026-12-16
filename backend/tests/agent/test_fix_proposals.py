"""Тесты предложений точечных исправлений и изолированной проверки смысла"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.fake_provider import DeterministicFakeProvider
from app.agent.fix_proposals import (
    FixNotApplicableError,
    InvalidEditError,
    TextEdit,
    WireFixEdit,
    apply_text_edits,
    fix_proposal_input_key,
    generate_fix_proposal,
    resolve_wire_edits,
    review_fix_intent,
    validate_fix_proposal,
)
from app.agent.generation import build_run_config_snapshot
from app.agent.graph import CycleLimits
from app.agent.schema_models import WireModelDocument
from app.agent.stages import (
    REASON_BUSINESS_DECISION_REQUIRED,
    REASON_INVALID_RESPONSE,
)
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.verification import (
    RootCause,
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)
from tests.agent.support import (
    FakeLLM,
    audit_passed_payload,
    settings,
    to_wire_model,
)
from tests.domain.case_examples import (
    CASE_MODEL,
    CASE_RESULT_HOLDS,
    CASE_RESULT_VIOLATED,
    CONTRACT_MODEL_FIXED,
)

ORDERS_V1 = (
    "Заявка после согласования может быть исполнена. "
    "Пользователь может отменить заявку до исполнения."
)


def _domain_from_case(raw_doc: dict[str, Any], quote: str) -> BehavioralModel:
    wired = to_wire_model(raw_doc)
    for t in wired["transitions"]:
        t["source_reference"] = quote
    for p in wired["properties"]:
        p["source_reference"] = quote
    return WireModelDocument.model_validate(wired).to_domain()


def _violated_result() -> VerificationResult:
    return VerificationResult.model_validate(CASE_RESULT_VIOLATED)


def _explanation(root_cause: RootCause = RootCause.REQUIREMENT_ERROR) -> VerificationExplanation:
    return VerificationExplanation(
        business_summary="Отменённая заявка может быть исполнена.",
        hypothesis="Отмена не сбрасывает признак согласования.",
        question="Должна ли отмена сбрасывать согласование?",
        root_cause=root_cause,
    )


def test_apply_and_resolve_edits_cover_exact_ambiguous_and_insertions() -> None:
    """Точные замены, вставка по якорю, и отказ при неоднозначности или перекрытии."""
    text = "Первое правило: разрешить шаг. Второе правило: отменить шаг."
    resolved = resolve_wire_edits(
        text,
        [
            WireFixEdit(original_text="разрешить шаг", replacement_text="согласовать заявку"),
            WireFixEdit(
                original_text="",
                replacement_text=" После этого процесс завершён.",
                anchor_before="отменить шаг.",
            ),
        ],
    )
    candidate, digest = apply_text_edits(text, resolved)
    assert candidate == (
        "Первое правило: согласовать заявку. Второе правило: отменить шаг. "
        "После этого процесс завершён."
    )
    assert digest.startswith("sha256:")

    # Неоднозначный повтор слова не привязывается к первому вхождению.
    with pytest.raises(InvalidEditError):
        resolve_wire_edits(
            "правило А; правило Б",
            [WireFixEdit(original_text="правило", replacement_text="норма")],
        )

    # Несовпадающий текст по явным смещениям отклоняется.
    with pytest.raises(InvalidEditError):
        resolve_wire_edits(
            text,
            [WireFixEdit(original_text="чужой текст", replacement_text="X", start=0, end=11)],
        )

    # Перекрывающиеся диапазоны отклоняются.
    with pytest.raises(InvalidEditError):
        apply_text_edits(
            "abcdef",
            [
                TextEdit(start=0, end=4, original_text="abcd", replacement_text="X"),
                TextEdit(start=3, end=6, original_text="def", replacement_text="Y"),
            ],
        )


async def test_fix_proposal_rejects_agent_error_and_non_violated() -> None:
    """AG-06.3: при ``AGENT_ERROR`` или ``PROPERTY_HOLDS`` генерация правки недопустима."""
    model = _domain_from_case(CASE_MODEL, "Заявка после согласования может быть исполнена.")
    with pytest.raises(FixNotApplicableError):
        await generate_fix_proposal(
            FakeLLM(),
            requirement_text=ORDERS_V1,
            model=model,
            result=_violated_result(),
            explanation=_explanation(RootCause.AGENT_ERROR),
        )

    holds_res = VerificationResult.model_validate(CASE_RESULT_HOLDS)
    with pytest.raises(FixNotApplicableError):
        await generate_fix_proposal(
            FakeLLM(),
            requirement_text=ORDERS_V1,
            model=model,
            result=holds_res,
            explanation=_explanation(RootCause.REQUIREMENT_ERROR),
        )


async def test_fix_proposal_business_decision_required_returns_question() -> None:
    """AG-06.6: неразрешимый выбор бизнеса возвращает ``BUSINESS_DECISION_REQUIRED``."""
    model = _domain_from_case(CASE_MODEL, "Заявка после согласования может быть исполнена.")
    client = FakeLLM(
        {
            "outcome": "BUSINESS_DECISION_REQUIRED",
            "edits": [],
            "explanation": "Неизвестно, допускается ли повторное согласование после отмены.",
            "behavioral_change": None,
            "assumptions": [],
            "question": "Можно ли повторно согласовывать заявку после её отмены?",
        }
    )

    draft = await generate_fix_proposal(
        client,
        requirement_text=ORDERS_V1,
        model=model,
        result=_violated_result(),
        explanation=_explanation(),
    )

    assert draft.status == "GENERATION_FAILED"
    assert draft.reason_code == REASON_BUSINESS_DECISION_REQUIRED
    assert draft.edits == ()
    assert draft.question and "повторно согласовывать" in draft.question


async def test_fix_proposal_rejects_ambiguous_llm_edit_and_tampered_hash() -> None:
    """Ошибочные смещения/фрагменты от LLM и подмена хеша кандидата не проходят."""
    model = _domain_from_case(CASE_MODEL, "Заявка после согласования может быть исполнена.")
    client = FakeLLM(
        {
            "outcome": "PROPOSED",
            "edits": [
                {
                    "original_text": "непонятная цитата",
                    "replacement_text": "новая цитата",
                    "anchor_before": None,
                    "start": None,
                    "end": None,
                }
            ],
            "explanation": "Замена несуществующего фрагмента.",
            "behavioral_change": "Запрещает шаг.",
            "assumptions": [],
            "question": None,
        }
    )

    draft = await generate_fix_proposal(
        client,
        requirement_text=ORDERS_V1,
        model=model,
        result=_violated_result(),
        explanation=_explanation(),
        attempts=1,
    )
    assert draft.status == "GENERATION_FAILED"
    assert draft.reason_code == REASON_INVALID_RESPONSE

    # Проверяем защиту от несоответствия candidate_sha256 при validate_fix_proposal.
    ready_draft = await generate_fix_proposal(
        DeterministicFakeProvider().llm_client(),
        requirement_text=ORDERS_V1,
        model=model,
        result=_violated_result(),
        explanation=_explanation(),
    )
    tampered = ready_draft.model_copy(update={"candidate_sha256": "sha256:tampered"})
    with pytest.raises(InvalidEditError):
        await validate_fix_proposal(
            FakeLLM(),
            proposal=tampered,
            original_requirement=ORDERS_V1,
            original_property=model.properties[0],
            original_result=_violated_result(),
            check_property=lambda _m, _p: _check_holds(_m, _p),
        )


async def _check_holds(model: BehavioralModel, prop: Property) -> VerificationResult:
    _ = (model, prop)
    return VerificationResult.model_validate(CASE_RESULT_HOLDS)


async def test_validate_fix_proposal_end_to_end_preserved_and_isolated_key() -> None:
    """AG-06.7: правка устраняет нарушение + ``intent_review == PRESERVED`` -> можно принять."""
    provider = DeterministicFakeProvider(mode="supported")
    llm = provider.llm_client()
    original_model = _domain_from_case(
        CASE_MODEL, "Заявка после согласования может быть исполнена."
    )

    draft = await generate_fix_proposal(
        llm,
        requirement_text=ORDERS_V1,
        model=original_model,
        result=_violated_result(),
        explanation=_explanation(),
        reasoning=True,
    )
    assert draft.status == "READY"
    assert draft.candidate_text is not None and "сбрасывать согласование" in draft.candidate_text
    assert draft.candidate_sha256 is not None

    validation = await validate_fix_proposal(
        llm,
        proposal=draft,
        original_requirement=ORDERS_V1,
        original_property=original_model.properties[0],
        original_result=_violated_result(),
        check_property=_check_holds,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
        reasoning=True,
    )

    assert validation.outcome.verification_status is VerificationStatus.PROPERTY_HOLDS
    assert validation.outcome.intent_review.status == "PRESERVED"
    assert validation.outcome.can_accept is True
    assert validation.outcome.audit_statuses == ("PASSED",)
    assert any(m.stage == "intent_review" for m in validation.iteration.llm_metrics)

    snapshot = build_run_config_snapshot(settings())
    assert (
        fix_proposal_input_key(
            snapshot,
            proposal_id="prop-1",
            candidate_sha256=draft.candidate_sha256,
        )
        != snapshot.input_key()
    )


async def test_validate_fix_proposal_blocks_weakened_intent_or_new_violation() -> None:
    """AG-06.4 / AG-06.7: удаление запрета или новое нарушение блокируют принятие правки."""
    original_model = _domain_from_case(
        CASE_MODEL, "Заявка после согласования может быть исполнена."
    )
    provider = DeterministicFakeProvider(mode="supported")
    draft = await generate_fix_proposal(
        provider.llm_client(),
        requirement_text=ORDERS_V1,
        model=original_model,
        result=_violated_result(),
        explanation=_explanation(),
    )
    assert draft.status == "READY"

    # 1. Кандидат получил PROPERTY_HOLDS, но модель кандидата выбросила forbidden_state -> CHANGED.
    weakened_doc = to_wire_model(CONTRACT_MODEL_FIXED)
    weakened_doc["variables"][0]["values"] = ["Created", "Approved"]
    weakened_doc["properties"] = [
        {
            "id": "P_REACH",
            "type": "reachable",
            "expression": {"op": "eq", "args": [{"op": "var", "name": "approved"}, True]},
            "description": "Согласование достижимо.",
            "source_reference": "Заявка после согласования может быть исполнена.",
        }
    ]
    for t in weakened_doc["transitions"]:
        t["source_reference"] = "Заявка после согласования может быть исполнена."

    res_weakened = await validate_fix_proposal(
        FakeLLM(
            weakened_doc,
            audit_passed_payload(
                quote="Заявка после согласования может быть исполнена.",
                transition_names=["Approve"],
                property_ids=["P_REACH"],
            ),
            strict_audit=True,
        ),
        proposal=draft,
        original_requirement=ORDERS_V1,
        original_property=original_model.properties[1],
        original_result=_violated_result(),
        check_property=_check_holds,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
    )
    assert res_weakened.outcome.verification_status is VerificationStatus.PROPERTY_HOLDS
    assert res_weakened.outcome.intent_review.status == "CHANGED"
    assert res_weakened.outcome.can_accept is False

    # 2. LLM-проверка смысла тоже может вернуть CHANGED при ослаблении формулировки.
    assert draft.candidate_text is not None
    llm_changed = await review_fix_intent(
        FakeLLM({"status": "CHANGED", "explanation": "Запрет заменён более слабым условием."}),
        original_requirement=ORDERS_V1,
        candidate_requirement=draft.candidate_text,
        original_property=original_model.properties[1],
        candidate_model=original_model,
        original_result=_violated_result(),
        candidate_result=VerificationResult.model_validate(CASE_RESULT_HOLDS),
    )
    assert llm_changed.status == "CHANGED"

    # 3. Кандидат сохранил запрет, но создал новое нарушение PROPERTY_VIOLATED.
    async def check_new_violation(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(CASE_RESULT_VIOLATED)

    assert draft.candidate_text is not None
    res_violated = await validate_fix_proposal(
        provider.llm_client(),
        proposal=draft,
        original_requirement=ORDERS_V1,
        original_property=original_model.properties[0],
        original_result=_violated_result(),
        check_property=check_new_violation,
        limits=CycleLimits(build_attempts=1, max_rebuilds=0, explanation_attempts=1),
    )
    assert res_violated.outcome.verification_status is VerificationStatus.PROPERTY_VIOLATED
    assert res_violated.outcome.can_accept is False

    # 3. Невалидный ответ сверки смысла даёт UNKNOWN, а не ложный PRESERVED.
    review_unknown = await review_fix_intent(
        FakeLLM({"bad": "shape"}),
        original_requirement=ORDERS_V1,
        candidate_requirement=draft.candidate_text,
        original_property=original_model.properties[0],
        candidate_model=original_model,
        original_result=_violated_result(),
        candidate_result=VerificationResult.model_validate(CASE_RESULT_HOLDS),
        attempts=1,
    )
    assert review_unknown.status == "UNKNOWN"
