"""Full-state graph identity and exact DSL trace replay."""

from types import SimpleNamespace

import pytest

from app.domain import process_graph
from app.domain.behavioral_model import BehavioralModel
from app.domain.process_graph import counterexample_graph, reachable_graph
from app.domain.verification import Counterexample


def model() -> BehavioralModel:
    return BehavioralModel.model_validate(
        {
            "variables": [
                {"name": "status", "type": "enum", "values": ["Created", "Done"]},
                {"name": "approved", "type": "boolean"},
            ],
            "initial": {"status": "Created", "approved": False},
            "transitions": [
                {
                    "name": "Approve",
                    "guard": {
                        "and": [
                            {"eq": [{"var": "status"}, "Created"]},
                            {"eq": [{"var": "approved"}, False]},
                        ]
                    },
                    "effects": [{"set": ["approved", True]}],
                    "source_reference": "Approve the request",
                },
                {
                    "name": "Finish",
                    "guard": {"in": [{"var": "status"}, ["Created", "Done"]]},
                    "effects": [{"set": ["status", "Done"]}],
                },
                {
                    "name": "Reset",
                    "guard": {"var": "approved"},
                    "effects": [{"set": ["approved", False]}],
                },
            ],
            "properties": [
                {
                    "id": "P1",
                    "type": "invariant",
                    "expression": {"in": [{"var": "status"}, ["Created", "Done"]]},
                }
            ],
        }
    )


def test_full_states_loops_citations_and_stable_ids() -> None:
    graph = reachable_graph(model())
    assert graph == reachable_graph(model())
    assert not graph["truncated"]
    assert len(graph["nodes"]) == 4
    assert len({n["id"] for n in graph["nodes"] if n["state"]["status"] == "Done"}) == 2
    assert any(e["source"] == e["target"] for e in graph["edges"])
    assert (
        next(e for e in graph["edges"] if e["transition_name"] == "Approve")["source_reference"]
        == "Approve the request"
    )
    ids = {n["id"] for n in graph["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in graph["edges"])


@pytest.mark.parametrize(
    ("limits", "reason"), [({"max_nodes": 1}, "NODE_LIMIT"), ({"max_edges": 1}, "EDGE_LIMIT")]
)
def test_explicit_truncation(limits, reason) -> None:
    graph = reachable_graph(model(), **limits)
    assert graph["truncated"] and graph["truncation_reason"] == reason


def test_time_limit(monkeypatch) -> None:
    times = iter([0, 4])
    monkeypatch.setattr(process_graph, "time", SimpleNamespace(monotonic=lambda: next(times)))
    assert reachable_graph(model())["truncation_reason"] == "TIME_LIMIT"


def test_trace_repeats_and_rejects_impossible_transition() -> None:
    trace = Counterexample.model_validate(
        {
            "steps": [
                {"number": 0, "state": {"status": "Created", "approved": False}},
                {
                    "number": 1,
                    "transition": "Approve",
                    "state": {"status": "Created", "approved": True},
                },
                {
                    "number": 2,
                    "transition": "Reset",
                    "state": {"status": "Created", "approved": False},
                },
            ]
        }
    )
    graph = counterexample_graph(model(), trace)
    assert len(graph["nodes"]) == 2
    assert graph["trace_steps"][0]["node_id"] == graph["trace_steps"][2]["node_id"]
    assert graph["trace_steps"][0]["edge_id"] is None
    assert graph["trace_steps"][1]["changed_variables"] == ["approved"]
    bad = trace.model_dump(mode="json")
    bad["steps"][1]["transition"] = "Finish"
    with pytest.raises(ValueError, match="TRACE_MODEL_MISMATCH"):
        counterexample_graph(model(), Counterexample.model_validate(bad))


def branch_model() -> BehavioralModel:
    return BehavioralModel.model_validate(
        {
            "variables": [
                {
                    "name": "stage",
                    "type": "enum",
                    "values": ["start", "check", "error_sent", "approved_sent", "done"],
                },
                {
                    "name": "validation_result",
                    "type": "enum",
                    "values": ["unknown", "failed", "passed"],
                },
            ],
            "initial": {"stage": "start", "validation_result": "unknown"},
            "transitions": [
                {
                    "name": "Start",
                    "guard": {"eq": [{"var": "stage"}, "start"]},
                    "effects": [{"set": ["stage", "check"]}],
                },
                {
                    "name": "Reject",
                    "guard": {"eq": [{"var": "stage"}, "check"]},
                    "effects": [
                        {"set": ["stage", "error_sent"]},
                        {"set": ["validation_result", "failed"]},
                    ],
                    "description": "Validation failed",
                    "source_reference": "Send an error when validation fails.",
                },
                {
                    "name": "Approve",
                    "guard": {"eq": [{"var": "stage"}, "check"]},
                    "effects": [
                        {"set": ["stage", "approved_sent"]},
                        {"set": ["validation_result", "passed"]},
                    ],
                },
                {
                    "name": "FinishError",
                    "guard": {"eq": [{"var": "stage"}, "error_sent"]},
                    "effects": [{"set": ["stage", "done"]}],
                },
                {
                    "name": "FinishSuccess",
                    "guard": {"eq": [{"var": "stage"}, "approved_sent"]},
                    "effects": [{"set": ["stage", "done"]}],
                },
            ],
            "properties": [
                {"id": "P1", "type": "reachable", "expression": {"eq": [{"var": "stage"}, "done"]}}
            ],
        }
    )


def test_terminal_outcomes_use_saved_state_and_only_terminal_nodes() -> None:
    graph = reachable_graph(branch_model())
    terminals = [n for n in graph["nodes"] if n["is_terminal"]]
    assert len(terminals) == 2
    error = next(n for n in terminals if n["state"]["validation_result"] == "failed")
    success = next(n for n in terminals if n["state"]["validation_result"] == "passed")
    assert error["outcome"]["kind"] == "error"
    assert error["outcome"]["evidence"] == [{"variable": "validation_result", "value": "failed"}]
    assert 'validation_result = "failed"' in error["outcome"]["reason"]
    assert success["outcome"]["kind"] == "success"
    assert all(n["outcome"] is None for n in graph["nodes"] if not n["is_terminal"])


def test_truncated_graph_does_not_turn_unexplored_nodes_into_endings() -> None:
    graph = reachable_graph(branch_model(), max_nodes=3)
    assert graph["truncated"]
    assert all(not n["is_terminal"] for n in graph["nodes"])


def test_trace_end_is_not_a_terminal_state_without_model_confirmation() -> None:
    trace = Counterexample.model_validate(
        {
            "steps": [
                {"number": 0, "state": {"stage": "start", "validation_result": "unknown"}},
                {
                    "number": 1,
                    "transition": "Start",
                    "state": {"stage": "check", "validation_result": "unknown"},
                },
                {
                    "number": 2,
                    "transition": "Reject",
                    "state": {"stage": "error_sent", "validation_result": "failed"},
                },
            ]
        }
    )
    graph = counterexample_graph(branch_model(), trace)
    assert graph["nodes"][-1]["is_terminal"] is False
    assert graph["nodes"][-1]["outcome"] is None


@pytest.mark.parametrize(
    ("variable", "value", "kind", "label"),
    [
        ("status", "Approved", "success", "Одобрено"),
        ("status", "Error", "error", "Ошибка"),
        ("status", "Cancelled", "neutral", "Отменено"),
        ("stage", "done", "neutral", "Завершено"),
        ("comment", "error", "neutral", "Завершено"),
    ],
)
def test_outcome_labels_do_not_invent_business_reasons(variable, value, kind, label) -> None:
    document = BehavioralModel.model_validate(
        {
            "variables": [{"name": variable, "type": "enum", "values": ["start", value]}],
            "initial": {variable: "start"},
            "transitions": [
                {
                    "name": "Finish",
                    "guard": {"eq": [{"var": variable}, "start"]},
                    "effects": [{"set": [variable, value]}],
                }
            ],
            "properties": [
                {"id": "P1", "type": "reachable", "expression": {"eq": [{"var": variable}, value]}}
            ],
        }
    )
    ending = next(n for n in reachable_graph(document)["nodes"] if n["is_terminal"])
    assert ending["outcome"]["kind"] == kind
    assert ending["outcome"]["label"] == label
    if variable == "comment":
        assert ending["outcome"]["evidence"] == []


def test_approval_flag_alone_does_not_imply_successful_completion() -> None:
    document = branch_model().model_dump(mode="json")
    document["variables"].append({"name": "approved", "type": "boolean"})
    document["initial"]["approved"] = True
    document["variables"] = [v for v in document["variables"] if v["name"] != "validation_result"]
    document["initial"].pop("validation_result")
    for transition in document["transitions"]:
        transition["effects"] = [
            e for e in transition["effects"] if e["set"][0] != "validation_result"
        ]
    graph = reachable_graph(BehavioralModel.model_validate(document))
    assert all(n["outcome"]["kind"] == "neutral" for n in graph["nodes"] if n["is_terminal"])


def test_conflicting_explicit_outcomes_get_a_neutral_label_with_evidence() -> None:
    document = branch_model().model_dump(mode="json")
    for name, value in [("status", "Approved"), ("result", "failed")]:
        document["variables"].append({"name": name, "type": "enum", "values": [value]})
        document["initial"][name] = value
    graph = reachable_graph(BehavioralModel.model_validate(document))
    for n in graph["nodes"]:
        if n["is_terminal"]:
            assert n["outcome"]["kind"] == "neutral"
            assert "разные исходы" in n["outcome"]["reason"]


def test_saved_guards_are_exposed_without_inventing_branch_conditions() -> None:
    graph = reachable_graph(model())
    approve = next(edge for edge in graph["edges"] if edge["transition_name"] == "Approve")
    assert approve["condition"] == '(status = "Created") ∧ (approved = false)'
    reset = next(edge for edge in graph["edges"] if edge["transition_name"] == "Reset")
    assert reset["condition"] == "approved"
    finish = next(edge for edge in graph["edges"] if edge["transition_name"] == "Finish")
    assert finish["condition"] == 'status ∈ {"Created", "Done"}'
