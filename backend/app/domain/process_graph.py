"""Deterministic reachable graph using the compiler's current four-operator DSL."""

import hashlib
import time
from collections import deque
from typing import Any

from app.domain.behavioral_model import BehavioralModel, Transition, schema_hash
from app.domain.expressions import AndExpr, EqExpr, InExpr, Operand, Scalar, VarExpr
from app.domain.input_key import canonical_json
from app.domain.verification import Counterexample

GRAPH_VERSION = "process-graph-1"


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


def node(model_hash: str, state: dict[str, Scalar], initial: dict[str, Scalar]) -> dict[str, Any]:
    """Keep complete states distinct even when their status fields coincide."""
    return {
        "id": identifier(model_hash, state),
        "state": dict(state),
        "is_initial": canonical_json(state) == canonical_json(initial),
    }


def edge(model_hash: str, source: str, target: str, transition: Transition) -> dict[str, Any]:
    """Use the real transition name and citation, including self loops."""
    return {
        "id": identifier(model_hash, source, target, transition.name),
        "source": source,
        "target": target,
        "transition_name": transition.name,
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
    first = node(model_hash, model.initial, model.initial)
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
            following = node(
                model_hash, apply_transition(transition, current["state"]), model.initial
            )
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
        current = node(model_hash, step.state, model.initial)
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
