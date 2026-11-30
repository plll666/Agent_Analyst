"""Snapshot identity stays stable after environment changes."""

import uuid

from app.services.run_key import analysis_config_snapshot, analysis_input_key, executable_snapshot


def test_saved_snapshot_ignores_new_defaults(monkeypatch) -> None:
    snapshot = analysis_config_snapshot(True)
    project, requirement = uuid.uuid4(), uuid.uuid4()
    before = analysis_input_key(
        project_id=project,
        requirement_id=requirement,
        requirement_text="Я😀",
        reasoning=True,
        snapshot=snapshot,
    )
    monkeypatch.setenv("CHECK_TIMEOUT_SECONDS", "987")
    monkeypatch.setenv("LLM_MAX_ATTEMPTS", "8")
    after = analysis_input_key(
        project_id=project,
        requirement_id=requirement,
        requirement_text="Я😀",
        reasoning=True,
        snapshot=snapshot,
    )
    assert after == before
    assert executable_snapshot(snapshot)
    assert (
        analysis_input_key(
            project_id=project, requirement_id=requirement, requirement_text="Я😀", reasoning=True
        )
        != before
    )
    monkeypatch.setenv("LLM_CONFIGURATION_VERSION", "changed-provider")
    assert not executable_snapshot(snapshot)
