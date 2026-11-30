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
    assert graph["trace_steps"][1]["changed_variables"] == {"approved": True}
    bad = trace.model_dump(mode="json")
    bad["steps"][1]["transition"] = "Finish"
    with pytest.raises(ValueError, match="TRACE_MODEL_MISMATCH"):
        counterexample_graph(model(), Counterexample.model_validate(bad))
