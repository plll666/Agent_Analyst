"""Независимый аудит построенной модели требований.

Аудитор сопоставляет ``BehavioralModel`` с исходным текстом требования:

- проверяет покрытие явных правил, переходов, статусов и запретов;
- контролирует точность цитат и существование упоминаемых ``transition_names`` /
  ``property_ids`` через :class:`~app.agent.schema_models.WireAuditReport`;
- вычисляет однозначные Unicode code point смещения ``[start, end)`` для
  цитат и замечаний (если цитата неоднозначна, ставит ``None``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from app.agent.citations import find_unique_span
from app.agent.llm import LLMClient
from app.agent.prompts import AUDIT_PROMPT_VERSION, AUDIT_SYSTEM, audit_user
from app.agent.reasoning import ReasoningPlan
from app.agent.schema_models import WireAuditReport
from app.domain.behavioral_model import BehavioralModel


@dataclass(frozen=True, slots=True)
class AuditCoverageItem:
    """Покрытие одного фрагмента требования элементами модели."""

    quote: str
    start: int | None
    end: int | None
    transition_names: tuple[str, ...]
    property_ids: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление элемента покрытия по контракту §8.2."""
        return {
            "quote": self.quote,
            "start": self.start,
            "end": self.end,
            "transition_names": list(self.transition_names),
            "property_ids": list(self.property_ids),
        }


@dataclass(frozen=True, slots=True)
class AuditFinding:
    """Обнаруженный пропуск или искажение правила в модели."""

    kind: Literal["UNCOVERED_RULE", "MISSING_PROPERTY"]
    quote: str
    start: int | None
    end: int | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        """Сериализуемое представление замечания аудитора по контракту §8.2."""
        return {
            "kind": self.kind,
            "quote": self.quote,
            "start": self.start,
            "end": self.end,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class AuditReport:
    """Структурированный отчёт аудита одной сборки модели (контракт §8.2)."""

    build_index: int
    audit_prompt_version: str
    status: Literal["PASSED", "REJECTED", "ERROR"]
    coverage: tuple[AuditCoverageItem, ...] = ()
    findings: tuple[AuditFinding, ...] = ()
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    error_detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Представление отчёта для сохранения и API."""
        return {
            "build_index": self.build_index,
            "audit_prompt_version": self.audit_prompt_version,
            "status": self.status,
            "coverage": [item.as_dict() for item in self.coverage],
            "findings": [item.as_dict() for item in self.findings],
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
            "error_detail": self.error_detail,
        }

    def feedback_messages(self) -> list[str]:
        """Преобразовать замечания в обратную связь для следующей сборки модели."""
        return [f"[{item.kind}] По цитате {item.quote!r}: {item.message}" for item in self.findings]


async def audit_model(
    client: LLMClient,
    *,
    requirement_text: str,
    model: BehavioralModel,
    build_index: int = 0,
    attempts: int = 3,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> AuditReport:
    """Выполнить структурированный аудит модели против исходного текста требования.

    Args:
        client: Клиент LLM.
        requirement_text: Исходный текст требования.
        model: Модель, прошедшая синтаксические ворота.
        build_index: Номер текущей ступени сборки DAG.
        attempts: Бюджет попыток валидного ответа аудита.
        reasoning: Включать ли рассуждения; ``None`` — политика по умолчанию.
        reasoning_plan: Явный план адаптера рассуждений.

    Returns:
        Проверенный :class:`AuditReport` со смещениями цитат и замечаниями.
    """
    model_json = json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=2)
    wire = await client.parse(
        WireAuditReport,
        system=AUDIT_SYSTEM,
        user=audit_user(requirement_text, model_json),
        prompt_version=AUDIT_PROMPT_VERSION,
        attempts=attempts,
        context={
            "requirement_text": requirement_text,
            "transition_names": [transition.name for transition in model.transitions],
            "property_ids": [prop.id for prop in model.properties],
        },
        reasoning=reasoning,
        reasoning_plan=reasoning_plan,
    )
    coverage = tuple(
        _to_coverage_item(requirement_text, item.quote, item.transition_names, item.property_ids)
        for item in wire.coverage
    )
    findings = tuple(
        _to_finding(requirement_text, item.kind, item.quote, item.message) for item in wire.findings
    )
    assumptions = tuple(text.strip() for text in wire.assumptions if text.strip())
    limitations = tuple(text.strip() for text in wire.limitations if text.strip())
    return AuditReport(
        build_index=build_index,
        audit_prompt_version=AUDIT_PROMPT_VERSION,
        status=wire.status,
        coverage=coverage,
        findings=findings,
        assumptions=assumptions,
        limitations=limitations,
    )


def audit_error_report(error_detail: str, *, build_index: int = 0) -> AuditReport:
    """Сформировать отчёт со статусом ``ERROR`` при сбое аудитора."""
    return AuditReport(
        build_index=build_index,
        audit_prompt_version=AUDIT_PROMPT_VERSION,
        status="ERROR",
        error_detail=error_detail,
    )


def _to_coverage_item(
    requirement_text: str,
    quote: str,
    transition_names: list[str],
    property_ids: list[str],
) -> AuditCoverageItem:
    cleaned = quote.strip()
    span = find_unique_span(requirement_text, cleaned)
    return AuditCoverageItem(
        quote=requirement_text[span[0] : span[1]] if span is not None else cleaned,
        start=span[0] if span is not None else None,
        end=span[1] if span is not None else None,
        transition_names=tuple(transition_names),
        property_ids=tuple(property_ids),
    )


def _to_finding(
    requirement_text: str,
    kind: Literal["UNCOVERED_RULE", "MISSING_PROPERTY"],
    quote: str,
    message: str,
) -> AuditFinding:
    cleaned = quote.strip()
    span = find_unique_span(requirement_text, cleaned)
    return AuditFinding(
        kind=kind,
        quote=requirement_text[span[0] : span[1]] if span is not None else cleaned,
        start=span[0] if span is not None else None,
        end=span[1] if span is not None else None,
        message=message.strip(),
    )
