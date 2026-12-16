"""Provider-attempt observations with no SQL, prompts, headers or chain-of-thought."""

import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.services.diagnostics import context as diagnostic_context


@dataclass
class CallTrace:
    """One run's observations; counters are scoped to model build and agent stage."""

    config_id: str | None
    reasoning_info: dict[str, Any] | None
    rows: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[tuple[int, str], int] = field(default_factory=dict)
    indexed: dict[str, dict[str, Any]] = field(default_factory=dict)

    def started(self, parameters: dict[str, Any]) -> None:
        """Capture only permitted metadata before a real SDK request."""
        context = diagnostic_context.get()
        call_id = context.get("call_id")
        if call_id is None:
            return
        build = int(context.get("build_index", "0"))
        stage = context.get("stage", "build")
        stage = stage if stage in {"build", "audit", "explain"} else "audit"
        key = build, stage
        self.counts[key] = self.counts.get(key, 0) + 1
        info = dict(self.reasoning_info) if self.reasoning_info else None
        if info is not None:
            extra = parameters.get("extra_body") or {}
            effort = extra.get("reasoning_effort", parameters.get("reasoning_effort"))
            info["provider_parameters"] = {"reasoning_effort": effort} if effort is not None else {}
            info["confirmation"] = "UNKNOWN"
        row = {
            "call_id": call_id,
            "build_index": build,
            "stage": stage,
            "attempt": self.counts[key],
            "model": parameters.get("model"),
            "config_id": self.config_id,
            "prompt_version": context.get("prompt_version"),
            "started_at": datetime.now(UTC).isoformat(),
            "duration_ms": None,
            "outcome": None,
            "retry_reason": None,
            "reasoning_info": info,
            "input_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "total_tokens": None,
            "_started": time.monotonic(),
        }
        self.rows.append(row)
        self.indexed[call_id] = row

    def current(self) -> dict[str, Any] | None:
        """Look up the current task's actual call, including parallel provider tasks."""
        return self.indexed.get(diagnostic_context.get().get("call_id", ""))

    def response(self, completion: Any) -> None:
        """Copy provider counters immediately, before retry aggregation can mutate usage."""
        row = self.current()
        if row is None:
            return
        usage = getattr(completion, "usage", None)
        details = getattr(usage, "completion_tokens_details", None)
        for target, value in (
            ("input_tokens", getattr(usage, "prompt_tokens", None)),
            ("output_tokens", getattr(usage, "completion_tokens", None)),
            ("total_tokens", getattr(usage, "total_tokens", None)),
            ("reasoning_tokens", getattr(details, "reasoning_tokens", None)),
        ):
            row[target] = value if type(value) is int and value >= 0 else None
        row["duration_ms"] = max(0, int((time.monotonic() - row["_started"]) * 1000))
        row["outcome"] = "SUCCEEDED"

    def failed(self, reason: str, *, cancelled: bool = False) -> None:
        """Keep error classifications instead of arbitrary provider exception strings."""
        row = self.current()
        if row is None:
            return
        if row["outcome"] == "FAILED" and not cancelled:
            return
        row["outcome"] = "CANCELLED" if cancelled else "FAILED"
        row["retry_reason"] = reason
        row["duration_ms"] = max(0, int((time.monotonic() - row["_started"]) * 1000))

    def public_rows(self) -> list[dict[str, Any]]:
        """Return serialization-safe metadata without private timing scratch fields."""
        return [
            {key: value for key, value in row.items() if not key.startswith("_")}
            for row in self.rows
        ]


active_trace: ContextVar[CallTrace | None] = ContextVar("active_llm_trace", default=None)
