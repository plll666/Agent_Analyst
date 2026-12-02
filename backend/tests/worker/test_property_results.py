"""Persist the real TLC outcome independently for each property."""

import pytest
from sqlalchemy import select

from app.database.models import PropertyResult
from app.database.session import session_scope
from app.worker.main import check_behavior
from tests.worker.support import acceptance_model, requires_java, seed_store_document

pytestmark = pytest.mark.integration


@requires_java
async def test_property_results_contain_actual_tlc_trace(worker_ctx, seeded_run, sessions) -> None:
    await seed_store_document(sessions, seeded_run.model_version_id, acceptance_model(False))
    assert await check_behavior(worker_ctx, str(seeded_run.verification_id)) == "PROPERTY_VIOLATED"
    async with session_scope(sessions) as session:
        rows = list(
            await session.scalars(
                select(PropertyResult).where(
                    PropertyResult.verification_id == seeded_run.verification_id
                )
            )
        )
        assert rows
        violated = next(row for row in rows if row.result["status"] == "PROPERTY_VIOLATED")
        assert violated.model_version_id == seeded_run.model_version_id
        assert violated.build_index == 0
        assert [step.get("transition") for step in violated.result["counterexample"]["steps"]] == [
            None,
            "Approve",
            "Cancel",
            "Execute",
        ]
        assert violated.result["statistics"]["distinct_states"] > 0
