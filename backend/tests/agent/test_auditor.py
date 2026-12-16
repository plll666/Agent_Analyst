"""Тесты независимого аудитора модели"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.auditor import audit_error_report, audit_model
from app.agent.schema_models import WireAuditReport, WireModelDocument
from app.domain.behavioral_model import BehavioralModel
from tests.agent.support import (
    FakeLLM,
    audit_passed_payload,
    audit_rejected_payload,
    cited_payload,
)
from tests.domain.case_examples import CASE_MODEL

REQUIREMENT = (
    "Заявка после согласования\nможет\u00a0быть исполнена. "
    "Пользователь может отменить заявку до исполнения."
)
QUOTE_EXEC = "Заявка после согласования может быть исполнена."
QUOTE_CANCEL = "Пользователь может отменить заявку до исполнения."


def _model(quote: str = QUOTE_EXEC) -> BehavioralModel:
    return WireModelDocument.model_validate(cited_payload(CASE_MODEL, quote)).to_domain()


async def test_audit_model_passed_computes_unique_unicode_offsets() -> None:
    """``PASSED`` аудита сохраняет точные Unicode-смещения даже через перенос и NBSP."""
    payload: dict[str, Any] = {
        "status": "PASSED",
        "coverage": [
            {
                "quote": QUOTE_EXEC,
                "transition_names": ["Execute"],
                "property_ids": ["P1"],
            }
        ],
        "findings": [],
        "assumptions": ["  Внешняя авторизация считается выполненной.  ", ""],
        "limitations": ["Таймауты шлюза в этой версии не моделируются."],
    }
    client = FakeLLM(payload)

    report = await audit_model(
        client,
        requirement_text=REQUIREMENT,
        model=_model(),
        build_index=0,
        attempts=2,
    )

    assert report.status == "PASSED"
    assert report.build_index == 0
    assert report.findings == ()
    assert report.assumptions == ("Внешняя авторизация считается выполненной.",)
    assert report.limitations == ("Таймауты шлюза в этой версии не моделируются.",)
    assert len(report.coverage) == 1
    item = report.coverage[0]
    assert item.start is not None and item.end is not None
    assert (
        REQUIREMENT[item.start : item.end]
        == "Заявка после согласования\nможет\u00a0быть исполнена."
    )
    assert item.transition_names == ("Execute",)
    assert item.property_ids == ("P1",)


async def test_audit_model_rejected_builds_findings_and_feedback() -> None:
    """``REJECTED`` аудита вычисляет смещения замечаний и формирует обратную связь."""
    payload = audit_rejected_payload(
        QUOTE_CANCEL,
        "Переход отмены должен сбрасывать признак согласования.",
        kind="UNCOVERED_RULE",
    )
    client = FakeLLM(payload)

    report = await audit_model(
        client,
        requirement_text=REQUIREMENT,
        model=_model(),
        build_index=1,
    )

    assert report.status == "REJECTED"
    assert report.build_index == 1
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.kind == "UNCOVERED_RULE"
    assert finding.start is not None and finding.end is not None
    assert REQUIREMENT[finding.start : finding.end] == QUOTE_CANCEL
    serialized = report.as_dict()
    assert serialized["findings"][0]["start"] == finding.start
    assert serialized["findings"][0]["end"] == finding.end
    feedback = report.feedback_messages()
    assert len(feedback) == 1
    assert "[UNCOVERED_RULE]" in feedback[0]
    assert "сбрасывать признак согласования" in feedback[0]


async def test_audit_ambiguous_repeated_quote_has_null_offsets() -> None:
    """Повторяющаяся дважды цитата не приписывается первому вхождению (§8.2)."""
    repeated_text = (
        "Пользователь может отменить заявку до исполнения. "
        "Повтор: пользователь может отменить заявку до исполнения."
    )
    client = FakeLLM(
        {
            "status": "REJECTED",
            "coverage": [],
            "findings": [
                {
                    "kind": "MISSING_PROPERTY",
                    "quote": "может отменить заявку до исполнения",
                    "message": "Отсутствует свойство запрета повторного исполнения.",
                }
            ],
            "assumptions": [],
            "limitations": [],
        }
    )

    report = await audit_model(
        client,
        requirement_text=repeated_text,
        model=_model("Пользователь может отменить заявку до исполнения"),
    )

    assert report.findings[0].start is None
    assert report.findings[0].end is None


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "REJECTED",
            "coverage": [],
            "findings": [],
            "assumptions": [],
            "limitations": [],
        },
        {
            "status": "PASSED",
            "coverage": [],
            "findings": [
                {
                    "kind": "UNCOVERED_RULE",
                    "quote": QUOTE_CANCEL,
                    "message": "Несогласованное замечание при PASSED",
                }
            ],
            "assumptions": [],
            "limitations": [],
        },
        audit_rejected_payload("Выдуманная цитата вне текста", "Нельзя принять без цитаты"),
        audit_passed_payload(
            quote=QUOTE_EXEC,
            transition_names=["NonExistentTransition"],
            property_ids=["P1"],
        ),
        audit_passed_payload(
            quote=QUOTE_EXEC,
            transition_names=["Execute"],
            property_ids=["P999"],
        ),
    ],
)
def test_wire_audit_report_rejects_inconsistent_and_fabricated_payloads(
    payload: dict[str, Any],
) -> None:
    """Схема аудитора отбрасывает пустые ``findings``, выдуманные цитаты и чужие ID."""
    context = {
        "requirement_text": REQUIREMENT,
        "transition_names": ["Create", "Approve", "Cancel", "Execute"],
        "property_ids": ["P1"],
    }

    with pytest.raises(ValidationError):
        WireAuditReport.model_validate(payload, context=context)


def test_audit_error_report_records_detail() -> None:
    """При сбое LLM формируется структурированный отчёт со статусом ``ERROR``."""
    report = audit_error_report("timeout talking to llm", build_index=2)

    assert report.status == "ERROR"
    assert report.build_index == 2
    assert report.error_detail == "timeout talking to llm"
    assert report.as_dict()["status"] == "ERROR"
