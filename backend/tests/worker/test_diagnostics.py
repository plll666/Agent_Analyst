"""Worker health reports contain capability flags, not settings or secrets."""

import json
import uuid

import pytest

from app.database.models import WorkerState
from app.database.session import session_scope
from app.worker.main import _report_worker

pytestmark = pytest.mark.integration


async def test_worker_reports_safe_operator_capabilities(worker_ctx, sessions) -> None:
    class Broker:
        async def ping(self):
            return True

    identifier = uuid.uuid4()
    ctx = {**worker_ctx, "worker_id": identifier, "redis": Broker()}
    await _report_worker(ctx)
    async with session_scope(sessions) as session:
        record = await session.get(WorkerState, identifier)
        assert record is not None
        assert set(record.capabilities) == {
            "tlc_binary_verified",
            "llm_configured",
            "queue_available",
        }
        assert record.capabilities["queue_available"] is True
        assert all(isinstance(value, bool) for value in record.capabilities.values())
        serialized = json.dumps(record.capabilities)
        assert (
            "api_key" not in serialized
            and "endpoint" not in serialized
            and "/opt/" not in serialized
        )
        await session.delete(record)
