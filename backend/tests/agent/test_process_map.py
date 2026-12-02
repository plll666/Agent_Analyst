"""Тесты детерминированных объяснений карты процесса и трасс контрпримера"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.process_map import TraceModelMismatchError, explain_process_map
from app.agent.schema_models import WireModelDocument
from app.domain.behavioral_model import BehavioralModel
from app.domain.verification import Counterexample
from tests.agent.acceptance_cases import orders_multipage_pdf_case, pdf_orders_wire_model


def _pdf_model_and_text() -> tuple[BehavioralModel, str, tuple[Any, ...]]:
    case = orders_multipage_pdf_case()
    model = WireModelDocument.model_validate(pdf_orders_wire_model(case)).to_domain()
    return model, case.requirement_text, case.fragments


def test_explain_process_map_resolves_transitions_and_pdf_pages() -> None:
    """Реальные переходы модели получают дословные цитаты, смещения и страницы PDF."""
    model, text, fragments = _pdf_model_and_text()

    explained = explain_process_map(model, text, fragments=fragments, source_modified=False)

    assert explained.trace_annotations == ()
    by_name = {item.transition_name: item for item in explained.transitions}
    assert set(by_name) == {"Approve", "Cancel", "Execute"}
    assert by_name["Approve"].citation_span is not None
    assert by_name["Approve"].citation_span.page_number == 1
    assert by_name["Execute"].citation_span is not None
    assert by_name["Execute"].citation_span.page_number == 2
    serialized = explained.as_dict()
    assert len(serialized["transitions"]) == 3


def test_explain_process_map_handles_self_loops_repeated_states_and_source_modified() -> None:
    """Повторные состояния и петли сохраняют номер шага и ``changed_variables``."""
    model, text, fragments = _pdf_model_and_text()
    trace = Counterexample.model_validate(
        {
            "steps": [
                {
                    "number": 0,
                    "transition": None,
                    "state": {"status": "Created", "approved": False, "cancelled": False},
                },
                {
                    "number": 1,
                    "transition": "Approve",
                    "state": {"status": "Approved", "approved": True, "cancelled": False},
                },
                # Повтор состояния с тем же набором значений (имитация петли шага).
                {
                    "number": 2,
                    "transition": "Approve",
                    "state": {"status": "Approved", "approved": True, "cancelled": False},
                },
                {
                    "number": 3,
                    "transition": "Cancel",
                    "state": {"status": "Cancelled", "approved": False, "cancelled": True},
                },
            ]
        }
    )

    explained = explain_process_map(
        model,
        text,
        counterexample=trace,
        scenario_lines=[
            "Заявка создана.",
            "Менеджер согласовал заявку.",
            "Повторное срабатывание согласования.",
            "Пользователь отменил заявку.",
        ],
        fragments=fragments,
        source_modified=True,
    )

    steps = explained.trace_annotations
    assert [s.number for s in steps] == [0, 1, 2, 3]
    assert steps[0].changed_variables == ()
    assert steps[1].changed_variables == ("approved", "status")
    assert steps[2].changed_variables == ()
    assert steps[3].changed_variables == ("approved", "cancelled", "status")
    assert steps[1].narrative == "Менеджер согласовал заявку."
    # После source_modified=True страница не угадывается.
    assert steps[1].citation_span is not None
    assert steps[1].citation_span.page_number is None


def test_explain_process_map_rejects_mismatched_transition_or_state() -> None:
    """Выдуманный переход или несовместимые переменные трассы отклоняются явно."""
    model, text, _fragments = _pdf_model_and_text()

    bad_transition = Counterexample.model_validate(
        {
            "steps": [
                {
                    "number": 0,
                    "transition": None,
                    "state": {"status": "Created", "approved": False, "cancelled": False},
                },
                {
                    "number": 1,
                    "transition": "PhantomStep",
                    "state": {"status": "Approved", "approved": True, "cancelled": False},
                },
            ]
        }
    )
    bad_vars = Counterexample.model_validate(
        {
            "steps": [
                {
                    "number": 0,
                    "transition": None,
                    "state": {"status": "Created"},
                }
            ]
        }
    )

    with pytest.raises(TraceModelMismatchError) as exc1:
        explain_process_map(model, text, counterexample=bad_transition)
    assert exc1.value.reason_code == "TRACE_MODEL_MISMATCH"

    with pytest.raises(TraceModelMismatchError) as exc2:
        explain_process_map(model, text, counterexample=bad_vars)
    assert exc2.value.reason_code == "TRACE_MODEL_MISMATCH"
