"""Agent audit payloads validated against the exact immutable source and model."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.behavioral_model import BehavioralModel


class AuditValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AuditQuote(AuditValue):
    quote: str = Field(min_length=1)
    start: int | None = Field(default=None, ge=0, strict=True)
    end: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def paired_offsets(self) -> "AuditQuote":
        """Require both offsets, or an explicitly unresolved citation."""
        if (self.start is None) != (self.end is None):
            raise ValueError("Audit citation offsets must be paired")
        return self


class AuditCoverage(AuditQuote):
    transition_names: tuple[str, ...] = ()
    property_ids: tuple[str, ...] = ()


class AuditFinding(AuditQuote):
    kind: Literal["UNCOVERED_RULE", "MISSING_PROPERTY"]
    message: str = Field(min_length=1)


class AuditReport(AuditValue):
    audit_prompt_version: str = Field(min_length=1)
    status: Literal["PASSED", "REJECTED", "ERROR"]
    coverage: tuple[AuditCoverage, ...] = ()
    findings: tuple[AuditFinding, ...] = ()
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def consistent_status(self) -> "AuditReport":
        """A passed audit cannot also report rejected coverage."""
        if self.status == "PASSED" and self.findings:
            raise ValueError("A passed audit cannot contain findings")
        return self

    def checked(self, source: str, model: BehavioralModel) -> "AuditReport":
        """Reject false offsets/references and leave ambiguous quotes unresolved."""
        transitions = {item.name for item in model.transitions}
        properties = {item.id for item in model.properties}
        coverage = []
        findings = []
        for item in (*self.coverage, *self.findings):
            parts = item.quote.split()
            matches = (
                list(re.finditer(r"\s+".join(re.escape(part) for part in parts), source))
                if parts
                else []
            )
            if not matches:
                raise ValueError("Audit quote is absent from its source requirement")
            if item.start is not None and (
                item.end is None
                or item.end <= item.start
                or item.end > len(source)
                or " ".join(source[item.start : item.end].split()) != " ".join(parts)
            ):
                raise ValueError("Audit quote does not match its code point offsets")
            if len(matches) > 1:
                item = item.model_copy(update={"start": None, "end": None})
            elif item.start is not None and item.end is not None:
                item = item.model_copy(update={"quote": source[item.start : item.end]})
            if isinstance(item, AuditCoverage):
                if set(item.transition_names) - transitions or set(item.property_ids) - properties:
                    raise ValueError("Audit references another model build")
                coverage.append(item)
            else:
                findings.append(item)
        return self.model_copy(update={"coverage": tuple(coverage), "findings": tuple(findings)})
