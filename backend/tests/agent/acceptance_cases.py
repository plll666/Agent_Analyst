"""Приёмочные кейсы для импортированных PDF-документов и сложной логики статусов (AG-03)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class FragmentFixture:
    """Фикстура фрагмента импортированного PDF/DOCX для тестов цитирования."""

    id: str
    start: int
    end: int
    source_locator: str | None
    page_number: int | None


@dataclass(frozen=True, slots=True)
class PdfAcceptanceCase:
    """Комплексный приёмочный кейс с многостраничными смещениями и моделью."""

    name: str
    requirement_text: str
    fragments: tuple[FragmentFixture, ...]
    expected_statuses: tuple[str, ...]
    allows_resumption: bool
    unique_quote_page1: str
    wrapped_quote_page2: str
    repeated_quote: str


def _build_paged_text(pages: list[tuple[int, str]]) -> tuple[str, tuple[FragmentFixture, ...]]:
    full_parts: list[str] = []
    fragments: list[FragmentFixture] = []
    cursor = 0
    for idx, (page_num, body) in enumerate(pages):
        if idx > 0:
            full_parts.append("\n\n")
            cursor += 2
        start = cursor
        full_parts.append(body)
        cursor += len(body)
        fragments.append(
            FragmentFixture(
                id=f"frag-p{page_num}",
                start=start,
                end=cursor,
                source_locator=f"page:{page_num}",
                page_number=page_num,
            )
        )
    return "".join(full_parts), tuple(fragments)


def orders_multipage_pdf_case() -> PdfAcceptanceCase:
    """Многостраничный PDF-кейс с переносом строк, NBSP и явным перечнем статусов."""
    page1 = (
        "1. Жизненный цикл заказа.\n"
        "Статусы: Created, Approved, Cancelled, Executed.\n"
        "Менеджер может согласовать созданную заявку."
    )
    page2 = (
        "2. Отмена и ограничения.\n"
        "Пользователь может отменить заявку до исполнения.\n"
        "Отменённая\u00a0заявка\nне может быть исполнена."
    )
    text, fragments = _build_paged_text([(1, page1), (2, page2)])
    return PdfAcceptanceCase(
        name="orders_pdf_multipage",
        requirement_text=text,
        fragments=fragments,
        expected_statuses=("Created", "Approved", "Cancelled", "Executed"),
        allows_resumption=False,
        unique_quote_page1="Менеджер может согласовать созданную заявку.",
        wrapped_quote_page2="Отменённая заявка не может быть исполнена.",
        repeated_quote="заявку",
    )


def resumption_pdf_case() -> PdfAcceptanceCase:
    """Кейс регламента обращений, разрешающий возобновление после ``Closed`` и ``Cancelled``."""
    page1 = (
        "Регламент обработки обращения.\n"
        "Статусы обращения: Open, Closed, Cancelled.\n"
        "Оператор может закрыть или отменить обращение."
    )
    page2 = (
        "Повторное открытие.\n"
        "Клиент может возобновить обращение после закрытия по апелляции "
        "или после отмены заявки до завершения периода."
    )
    text, fragments = _build_paged_text([(1, page1), (2, page2)])
    return PdfAcceptanceCase(
        name="resumption_pdf_multipage",
        requirement_text=text,
        fragments=fragments,
        expected_statuses=("Open", "Closed", "Cancelled"),
        allows_resumption=True,
        unique_quote_page1="Оператор может закрыть или отменить обращение.",
        wrapped_quote_page2=(
            "Клиент может возобновить обращение после закрытия по апелляции "
            "или после отмены заявки до завершения периода."
        ),
        repeated_quote="обращение",
    )


def pdf_orders_wire_model(case: PdfAcceptanceCase) -> dict[str, Any]:
    """Валидный документ модели со всеми статусами кейса и дословными цитатами."""
    return {
        "variables": [
            {
                "name": "status",
                "type": "enum",
                "values": list(case.expected_statuses),
                "min": None,
                "max": None,
                "description": "Текущий статус заявки.",
                "source_reference": "Статусы: Created, Approved, Cancelled, Executed.",
            },
            {
                "name": "approved",
                "type": "boolean",
                "values": None,
                "min": None,
                "max": None,
                "description": "Признак согласования заявки.",
                "source_reference": case.unique_quote_page1,
            },
            {
                "name": "cancelled",
                "type": "boolean",
                "values": None,
                "min": None,
                "max": None,
                "description": "Признак отмены заявки.",
                "source_reference": "Пользователь может отменить заявку до исполнения.",
            },
        ],
        "initial": {"status": "Created", "approved": False, "cancelled": False},
        "transitions": [
            {
                "name": "Approve",
                "guard": {"op": "eq", "args": [{"op": "var", "name": "status"}, "Created"]},
                "effects": [
                    {"variable": "status", "value": "Approved"},
                    {"variable": "approved", "value": True},
                ],
                "description": "Менеджер согласовывает заявку.",
                "source_reference": case.unique_quote_page1,
            },
            {
                "name": "Cancel",
                "guard": {
                    "op": "in",
                    "value": {"op": "var", "name": "status"},
                    "members": ["Created", "Approved"],
                },
                "effects": [
                    {"variable": "status", "value": "Cancelled"},
                    {"variable": "cancelled", "value": True},
                    {"variable": "approved", "value": False},
                ],
                "description": "Пользователь отменяет заявку.",
                "source_reference": "Пользователь может отменить заявку до исполнения.",
            },
            {
                "name": "Execute",
                "guard": {
                    "op": "and",
                    "args": [
                        {"op": "eq", "args": [{"op": "var", "name": "status"}, "Approved"]},
                        {"op": "eq", "args": [{"op": "var", "name": "approved"}, True]},
                    ],
                },
                "effects": [{"variable": "status", "value": "Executed"}],
                "description": "Заявка исполняется после согласования.",
                "source_reference": case.wrapped_quote_page2,
            },
        ],
        "properties": [
            {
                "id": "P_NO_CANCELLED_EXECUTION",
                "type": "forbidden_state",
                "expression": {
                    "op": "and",
                    "args": [
                        {"op": "eq", "args": [{"op": "var", "name": "status"}, "Executed"]},
                        {"op": "eq", "args": [{"op": "var", "name": "cancelled"}, True]},
                    ],
                },
                "description": "Отменённая заявка не может быть исполнена.",
                "source_reference": case.wrapped_quote_page2,
            }
        ],
    }
