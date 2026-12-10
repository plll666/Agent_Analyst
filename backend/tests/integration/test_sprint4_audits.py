"""Audit storage keeps rejected builds separate and validates exact citations."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import ModelVersion, Verification
from app.domain.audit import AuditReport
from app.domain.behavioral_model import BehavioralModel
from app.worker.repository import AnalysisContext, save_audited_model
from tests.worker.support import acceptance_model

pytestmark = pytest.mark.integration


async def test_rejected_audit_is_not_relinked_to_later_model(registered, session, database_url):
    project = (await registered.post("/api/projects", json={"name": "Audit history"})).json()
    pid = uuid.UUID(project["id"])
    source = "😀 Запрет. Запрет."
    requirement = (
        await registered.post(f"/api/projects/{pid}/requirements", json={"raw_text": source})
    ).json()
    rid = uuid.UUID(requirement["id"])
    vid = uuid.uuid4()
    session.add(
        Verification(
            id=vid,
            project_id=pid,
            requirement_id=rid,
            status="PENDING",
            engine="TLC",
            business_summary="Fixture",
        )
    )
    await session.commit()
    context = AnalysisContext(vid, pid, rid, source, None, None)
    model = BehavioralModel.model_validate(acceptance_model(False))
    rejected = AuditReport.model_validate(
        {
            "audit_prompt_version": "fixture-audit-1",
            "status": "REJECTED",
            "findings": [
                {
                    "kind": "MISSING_PROPERTY",
                    "quote": "Запрет.",
                    "start": 2,
                    "end": 9,
                    "message": "Не отражён запрет",
                }
            ],
        }
    )
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        empty = await registered.get(f"/api/projects/{pid}/verifications/{vid}/audits")
        assert empty.json() == {"items": []}
        first = await save_audited_model(sessions, context, model, 0, rejected)
        assert await save_audited_model(sessions, context, model, 0, rejected) == first
        passed = AuditReport(audit_prompt_version="fixture-audit-1", status="PASSED")
        second = await save_audited_model(sessions, context, model, 1, passed)
        assert second != first
        async with sessions() as db:
            run = await db.get(Verification, vid)
            assert run.model_version_id is None
            assert (await db.get(ModelVersion, first)).validation_status == "INVALID"
        rows = (await registered.get(f"/api/projects/{pid}/verifications/{vid}/audits")).json()[
            "items"
        ]
        assert [row["model_version_id"] for row in rows] == [str(first), str(second)]
        assert [row["status"] for row in rows] == ["REJECTED", "PASSED"]
        assert rows[0]["findings"][0]["start"] is None
        assert rows[0]["findings"][0]["end"] is None
        with pytest.raises(ValueError, match="immutable"):
            await save_audited_model(sessions, context, model, 0, passed)
        other = (await registered.post("/api/projects", json={"name": "Other"})).json()
        assert (
            await registered.get(f"/api/projects/{other['id']}/verifications/{vid}/audits")
        ).status_code == 404
    finally:
        await engine.dispose()


def test_audit_rejects_invalid_offsets_and_cross_build_references():
    model = BehavioralModel.model_validate(acceptance_model(False))
    source = "😀 Запрет."
    report = AuditReport.model_validate(
        {
            "audit_prompt_version": "fixture",
            "status": "PASSED",
            "coverage": [{"quote": "Запрет.", "start": 3, "end": 10}],
        }
    )
    with pytest.raises(ValueError, match="offsets"):
        report.checked(source, model)
    report = AuditReport.model_validate(
        {
            "audit_prompt_version": "fixture",
            "status": "PASSED",
            "coverage": [
                {"quote": "Запрет.", "start": 2, "end": 9, "property_ids": ["another-build"]}
            ],
        }
    )
    with pytest.raises(ValueError, match="another model"):
        report.checked(source, model)
    report = AuditReport.model_validate(
        {
            "audit_prompt_version": "fixture",
            "status": "PASSED",
            "coverage": [{"quote": "Запрет.", "start": 2, "end": 9}],
        }
    )
    assert report.checked(source, model).coverage[0].start == 2
    overflow = report.model_copy(
        update={"coverage": (report.coverage[0].model_copy(update={"end": 999}),)}
    )
    with pytest.raises(ValueError, match="offsets"):
        overflow.checked(source, model)
