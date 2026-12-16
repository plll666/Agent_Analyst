"""Приёмочные тесты на импортированные PDF-требования, смещения и статусы"""

from __future__ import annotations

from typing import Any

from app.agent.citations import find_unique_span, resolve_citation
from app.agent.graph import CycleLimits, run_iteration
from app.agent.schema_models import WireModelDocument
from app.agent.self_check import allows_resumption_from_state, check
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.verification import VerificationResult, VerificationStatus
from tests.agent.acceptance_cases import (
    orders_multipage_pdf_case,
    pdf_orders_wire_model,
    resumption_pdf_case,
)
from tests.agent.support import (
    FakeLLM,
    audit_passed_payload,
    explanation_payload,
)
from tests.domain.case_examples import CASE_RESULT_VIOLATED


def test_find_unique_span_handles_line_wraps_and_nbsp() -> None:
    """Переносы строк и NBSP в извлечённом PDF не мешают точному Unicode ``[start, end)``."""
    case = orders_multipage_pdf_case()

    span = find_unique_span(case.requirement_text, case.wrapped_quote_page2)

    assert span is not None
    start, end = span
    assert case.requirement_text[start:end] == "Отменённая\u00a0заявка\nне может быть исполнена."


def test_find_unique_span_returns_none_for_ambiguous_or_missing_quote() -> None:
    """Повторные или несуществующие фрагменты не привязываются к произвольной позиции."""
    text = (
        "Пользователь может отменить заявку до исполнения. "
        "Аудит: Пользователь может отменить заявку до исполнения."
    )

    assert find_unique_span(text, "Пользователь может отменить заявку до исполнения.") is None
    assert find_unique_span(text, "Несуществующая строка требования") is None


def test_resolve_citation_assigns_page_number_only_when_unambiguous() -> None:
    """Привязка страницы надёжна: только один покрывающий фрагмент и без ручных правок."""
    case = orders_multipage_pdf_case()

    p1 = resolve_citation(
        case.requirement_text,
        case.unique_quote_page1,
        fragments=case.fragments,
        source_modified=False,
    )
    p2 = resolve_citation(
        case.requirement_text,
        case.wrapped_quote_page2,
        fragments=case.fragments,
        source_modified=False,
    )
    edited = resolve_citation(
        case.requirement_text,
        case.wrapped_quote_page2,
        fragments=case.fragments,
        source_modified=True,
    )
    cross_page_quote = "Менеджер может согласовать созданную заявку.\n\n2. Отмена и ограничения."
    cross = resolve_citation(
        case.requirement_text,
        cross_page_quote,
        fragments=case.fragments,
        source_modified=False,
    )

    assert p1.page_number == 1
    assert p1.source_locator == "page:1"
    assert p2.page_number == 2
    assert p2.source_locator == "page:2"
    assert edited.start == p2.start and edited.end == p2.end
    assert edited.page_number is None
    assert edited.source_locator is None
    assert cross.start is not None and cross.end is not None
    assert cross.page_number is None
    assert cross.source_locator is None


def test_self_check_on_resumption_and_enum_completeness() -> None:
    """AG-02.4/02.5: ворота принимают возврат из ``Closed``/``Cancelled`` и ловят потери."""
    resumption = resumption_pdf_case()
    assert allows_resumption_from_state(resumption.requirement_text) is True

    valid_resumption_doc: dict[str, Any] = {
        "variables": [
            {
                "name": "status",
                "type": "enum",
                "values": ["Open", "Closed", "Cancelled"],
                "source_reference": "Статусы обращения: Open, Closed, Cancelled.",
            }
        ],
        "initial": {"status": "Open"},
        "transitions": [
            {
                "name": "Close",
                "guard": {"eq": [{"var": "status"}, "Open"]},
                "effects": [{"set": ["status", "Closed"]}],
                "source_reference": resumption.unique_quote_page1,
            },
            {
                "name": "Cancel",
                "guard": {"eq": [{"var": "status"}, "Open"]},
                "effects": [{"set": ["status", "Cancelled"]}],
                "source_reference": resumption.unique_quote_page1,
            },
            {
                "name": "Reopen",
                "guard": {"in": [{"var": "status"}, ["Closed", "Cancelled"]]},
                "effects": [{"set": ["status", "Open"]}],
                "source_reference": resumption.wrapped_quote_page2,
            },
        ],
        "properties": [
            {
                "id": "P_STATUS_VALID",
                "type": "invariant",
                "expression": {"in": [{"var": "status"}, ["Open", "Closed", "Cancelled"]]},
                "source_reference": "Статусы обращения: Open, Closed, Cancelled.",
            }
        ],
    }
    model = BehavioralModel.model_validate(valid_resumption_doc)
    assert check(model, resumption.requirement_text) == []

    # Удаляем один из явно перечисленных статусов из enum — ворота обязаны поймать.
    incomplete_doc = {
        **valid_resumption_doc,
        "variables": [
            {
                "name": "status",
                "type": "enum",
                "values": ["Open", "Closed"],
                "source_reference": "Статусы обращения: Open, Closed, Cancelled.",
            }
        ],
        "transitions": [valid_resumption_doc["transitions"][0]],
        "properties": [
            {
                "id": "P_STATUS_VALID",
                "type": "invariant",
                "expression": {"in": [{"var": "status"}, ["Open", "Closed"]]},
                "source_reference": "Статусы обращения: Open, Closed, Cancelled.",
            }
        ],
    }
    problems = check(
        BehavioralModel.model_validate(incomplete_doc),
        resumption.requirement_text,
    )
    assert any("Cancelled" in p for p in problems)


async def test_full_iteration_on_multipage_pdf_case_with_audit_and_offsets() -> None:
    """Полный цикл DAG на многостраничном PDF проходит ворота, аудит и объяснение."""
    case = orders_multipage_pdf_case()
    wire_model = pdf_orders_wire_model(case)
    domain_model = WireModelDocument.model_validate(wire_model).to_domain()
    # Проверяем предварительно, что модель сама проходит детерминированные ворота.
    assert check(domain_model, case.requirement_text) == []

    violated_payload = {
        **CASE_RESULT_VIOLATED,
        "property_id": "P_NO_CANCELLED_EXECUTION",
    }

    async def check_prop(model: BehavioralModel, prop: Property) -> VerificationResult:
        _ = (model, prop)
        return VerificationResult.model_validate(violated_payload)

    audit_payload = audit_passed_payload(
        quote=case.wrapped_quote_page2,
        transition_names=["Execute"],
        property_ids=["P_NO_CANCELLED_EXECUTION"],
    )
    explain_payload = {
        **explanation_payload(),
        "related_requirements": [{"paragraph_ref": "page:2", "quote": case.wrapped_quote_page2}],
    }

    client = FakeLLM(wire_model, audit_payload, explain_payload, strict_audit=True)

    iteration = await run_iteration(
        client=client,
        requirement_text=case.requirement_text,
        check_property=check_prop,
        limits=CycleLimits(build_attempts=1, max_rebuilds=1, explanation_attempts=1),
    )

    assert iteration.status is VerificationStatus.PROPERTY_VIOLATED
    assert iteration.result is not None
    assert len(iteration.audit_reports) == 1
    cov = iteration.audit_reports[0].coverage[0]
    assert cov.start is not None and cov.end is not None
    related = iteration.result.related_requirements
    assert related
    rel_quote = related[0].quote
    assert isinstance(rel_quote, str)
    resolved_rel = resolve_citation(
        case.requirement_text,
        rel_quote,
        fragments=case.fragments,
        source_modified=False,
    )
    assert resolved_rel.page_number == 2
    assert resolved_rel.source_locator == "page:2"
