"""Deterministic reachable graph using the compiler's current four-operator DSL."""

import hashlib
import json
import time
from collections import deque
from typing import Any

from app.domain.behavioral_model import BehavioralModel, Transition, schema_hash
from app.domain.expressions import AndExpr, EqExpr, InExpr, Operand, Scalar, VarExpr
from app.domain.input_key import canonical_json
from app.domain.verification import Counterexample

GRAPH_VERSION = "process-graph-3"

_OUTCOMES = {
    "error": ("error", "Ошибка"),
    "failed": ("error", "Ошибка"),
    "failure": ("error", "Ошибка"),
    "validation_failed": ("error", "Ошибка валидации"),
    "validation_error": ("error", "Ошибка валидации"),
    "rejected": ("error", "Отклонено"),
    "reject": ("error", "Отклонено"),
    "denied": ("error", "Отказ"),
    "ошибка": ("error", "Ошибка"),
    "отклонено": ("error", "Отклонено"),
    "success": ("success", "Успех"),
    "successful": ("success", "Успех"),
    "passed": ("success", "Успех"),
    "approved": ("success", "Одобрено"),
    "approve": ("success", "Одобрено"),
    "accepted": ("success", "Принято"),
    "успех": ("success", "Успех"),
    "одобрено": ("success", "Одобрено"),
    "done": ("neutral", "Завершено"),
    "finished": ("neutral", "Завершено"),
    "completed": ("neutral", "Завершено"),
    "завершено": ("neutral", "Завершено"),
    "cancelled": ("neutral", "Отменено"),
    "canceled": ("neutral", "Отменено"),
    "отменено": ("neutral", "Отменено"),
}


def _outcome(state: dict[str, Scalar]) -> dict[str, Any]:
    primary = []
    secondary = []
    for name, value in state.items():
        if not isinstance(value, str):
            continue
        key = name.casefold()
        match = _OUTCOMES.get(value.casefold().replace("-", "_").replace(" ", "_"))
        if match is None:
            continue
        signal = (name, value, match)
        if key in {"status", "stage", "state", "outcome", "result"} or key.endswith(
            ("_status", "_state")
        ):
            primary.append(signal)
        elif key.endswith(("_result", "_outcome")):
            secondary.append(signal)
    meaningful = [item for item in primary if item[2][0] != "neutral"]
    signals = meaningful or secondary or primary
    kinds = {item[2][0] for item in signals}
    kind, label = signals[0][2] if len(kinds) == 1 else ("neutral", "Завершено")
    evidence = [{"variable": name, "value": value} for name, value, _ in signals]
    if evidence:
        values = ", ".join(
            f"{item['variable']} = {json.dumps(item['value'], ensure_ascii=False)}"
            for item in evidence
        )
        reason = f"В конечном состоянии модели: {values}."
        if len(kinds) > 1:
            reason += " Значения задают разные исходы; однозначная метка недоступна."
    else:
        reason = "Доступных переходов нет. Исход в значениях модели явно не указан."
    return {"kind": kind, "label": label, "reason": reason, "evidence": evidence}


def evaluate(expression: Operand, state: dict[str, Scalar]) -> Scalar:
    """Evaluate exactly var/and/eq/in without Python bool/integer coercion."""
    if isinstance(expression, VarExpr):
        return state[expression.name]
    if isinstance(expression, AndExpr):
        return all(evaluate(argument, state) is True for argument in expression.args)
    if isinstance(expression, EqExpr):
        left, right = (evaluate(argument, state) for argument in expression.args)
        return type(left) is type(right) and left == right
    if isinstance(expression, InExpr):
        value = evaluate(expression.value, state)
        return any(type(value) is type(member) and value == member for member in expression.members)
    return expression


def apply_transition(transition: Transition, state: dict[str, Scalar]) -> dict[str, Scalar]:
    """Apply simultaneous constant assignments; preserve every unassigned variable."""
    return {**state, **dict(effect.set for effect in transition.effects)}


def identifier(*parts: Any) -> str:
    """Stable identity includes full state and exact model hash."""
    return hashlib.sha256(canonical_json({"parts": list(parts)})).hexdigest()


def node(model_hash: str, state: dict[str, Scalar], model: BehavioralModel) -> dict[str, Any]:
    """Keep complete states distinct even when their status fields coincide."""
    terminal = not any(
        evaluate(transition.guard, state) is True for transition in model.transitions
    )
    return {
        "id": identifier(model_hash, state),
        "state": dict(state),
        "is_initial": canonical_json(state) == canonical_json(model.initial),
        "is_terminal": terminal,
        "outcome": _outcome(state) if terminal else None,
    }


def condition_label(expression: Operand) -> str:
    """Format the saved guard without inferring conditions from state changes."""
    if isinstance(expression, VarExpr):
        return expression.name
    if isinstance(expression, AndExpr):
        return " ∧ ".join(f"({condition_label(argument)})" for argument in expression.args)
    if isinstance(expression, EqExpr):
        return " = ".join(condition_label(argument) for argument in expression.args)
    if isinstance(expression, InExpr):
        members = ", ".join(condition_label(member) for member in expression.members)
        return f"{condition_label(expression.value)} ∈ {{{members}}}"
    return json.dumps(expression, ensure_ascii=False)


def edge(model_hash: str, source: str, target: str, transition: Transition) -> dict[str, Any]:
    """Use the real transition name and citation, including self loops."""
    return {
        "id": identifier(model_hash, source, target, transition.name),
        "source": source,
        "target": target,
        "transition_name": transition.name,
        "condition": condition_label(transition.guard),
        "description": transition.description,
        "source_reference": transition.source_reference,
    }


def reachable_graph(
    model: BehavioralModel,
    *,
    max_nodes: int = 200,
    max_edges: int = 500,
    timeout_seconds: float = 3,
) -> dict[str, Any]:
    """Enumerate BFS in transition order with explicit limits and incomplete-result flag."""
    if not 1 <= max_nodes <= 500 or not 1 <= max_edges <= 1500 or timeout_seconds <= 0:
        raise ValueError("Invalid graph limits")
    model_hash = schema_hash(model.model_dump(mode="json"))
    first = node(model_hash, model.initial, model)
    nodes = {first["id"]: first}
    edges: list[dict[str, Any]] = []
    queue = deque([first])
    deadline = time.monotonic() + timeout_seconds
    reason = None
    while queue and reason is None:
        current = queue.popleft()
        for transition in model.transitions:
            if time.monotonic() >= deadline:
                reason = "TIME_LIMIT"
                break
            if evaluate(transition.guard, current["state"]) is not True:
                continue
            following = node(model_hash, apply_transition(transition, current["state"]), model)
            if len(edges) >= max_edges:
                reason = "EDGE_LIMIT"
                break
            if following["id"] not in nodes:
                if len(nodes) >= max_nodes:
                    reason = "NODE_LIMIT"
                    break
                nodes[following["id"]] = following
                queue.append(following)
            edges.append(edge(model_hash, current["id"], following["id"], transition))
    return {
        "model_hash": model_hash,
        "graph_version": GRAPH_VERSION,
        "nodes": list(nodes.values()),
        "edges": edges,
        "truncated": reason is not None,
        "truncation_reason": reason,
        "limits": {
            "max_nodes": max_nodes,
            "max_edges": max_edges,
            "timeout_seconds": timeout_seconds,
        },
    }


def counterexample_graph(model: BehavioralModel, trace: Counterexample) -> dict[str, Any]:
    """Reject traces that cannot be replayed against their exact saved model."""
    if model.verify_trace(trace.steps) or canonical_json(trace.steps[0].state) != canonical_json(
        model.initial
    ):
        raise ValueError("TRACE_MODEL_MISMATCH")
    model_hash = schema_hash(model.model_dump(mode="json"))
    transitions = {transition.name: transition for transition in model.transitions}
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    steps = []
    previous = None
    for step in trace.steps:
        current = node(model_hash, step.state, model)
        nodes[current["id"]] = current
        selected_edge = None
        changed: dict[str, Scalar] = {}
        if previous is not None:
            transition = transitions.get(step.transition or "")
            if (
                transition is None
                or evaluate(transition.guard, previous["state"]) is not True
                or canonical_json(apply_transition(transition, previous["state"]))
                != canonical_json(step.state)
            ):
                raise ValueError("TRACE_MODEL_MISMATCH")
            selected_edge = edge(model_hash, previous["id"], current["id"], transition)
            edges[selected_edge["id"]] = selected_edge
            changed = {
                name: value
                for name, value in step.state.items()
                if canonical_json({"value": value})
                != canonical_json({"value": previous["state"][name]})
            }
        steps.append(
            {
                "number": step.number,
                "node_id": current["id"],
                "edge_id": selected_edge["id"] if selected_edge else None,
                "changed_variables": sorted(changed),
            }
        )
        previous = current
    return {"nodes": list(nodes.values()), "edges": list(edges.values()), "trace_steps": steps}
