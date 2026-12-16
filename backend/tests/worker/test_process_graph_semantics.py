"""Compare graph reachability against the actual TLC execution of the same DSL."""

import pytest

from app.domain.process_graph import reachable_graph
from tests.domain.test_process_graph import model
from tests.worker.support import requires_java

pytestmark = pytest.mark.integration


@requires_java
async def test_graph_reachability_matches_tlc(checker) -> None:
    document = model()
    graph = reachable_graph(document)
    result = await checker.check(document, document.properties[0])
    assert result.result.status == "PROPERTY_HOLDS"
    assert result.result.statistics.distinct_states == len(graph["nodes"])
