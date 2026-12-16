from dataclasses import replace

from app.agent.capabilities import ReasoningCapability
from app.agent.llm import LLMSettings, llm_config_id
from app.agent.reasoning import ReasoningCapabilityState
from app.api.analysis import _resolve_reasoning
from app.domain.audit import AuditReport
from app.domain.behavioral_model import BehavioralModel
from app.services import run_key
from tests.worker.support import acceptance_model


def test_snapshot_tracks_auditor_adapter_and_audit_budget(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_ADAPTER", "deepseek_thinking")
    monkeypatch.setenv("LLM_MAX_ATTEMPTS", "2")
    snapshot = run_key.analysis_config_snapshot(True)
    assert snapshot["llm"]["reasoning_adapter"] == "deepseek_thinking"
    assert snapshot["agent"]["audit_attempts"] == 2
    assert "audit" in snapshot["prompts"]
    monkeypatch.setattr(run_key, "AUDITOR_VERSION", "changed-auditor")
    assert run_key.analysis_config_snapshot(True) != snapshot
    assert not run_key.executable_snapshot(snapshot)


def test_api_policy_preserves_deepseek_parameters(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_ADAPTER", "deepseek_thinking")
    capability = ReasoningCapability(True, state=ReasoningCapabilityState.SUPPORTED)
    info, sent = _resolve_reasoning(True, capability)
    assert sent is True
    assert info["provider_parameters"] == {"thinking_type": "enabled"}
    unsupported = ReasoningCapability(False, state=ReasoningCapabilityState.UNSUPPORTED)
    info, sent = _resolve_reasoning(False, unsupported)
    assert sent is None
    assert info["provider_parameters"] == {}


def test_provider_config_identity_has_one_source():
    settings = LLMSettings.from_env({})
    assert run_key.llm_config_id(settings) == llm_config_id(settings)
    assert run_key.llm_config_id(replace(settings, reasoning_adapter="none")) != llm_config_id(
        settings
    )


def test_pdf_line_wraps_preserve_audit_quote_offsets():
    source = "😀 Согласование включает признак\nсогласования."
    quote = "Согласование включает признак согласования."
    report = AuditReport.model_validate(
        {
            "audit_prompt_version": "fixture",
            "status": "PASSED",
            "coverage": [{"quote": quote, "start": 2, "end": len(source)}],
        }
    )
    checked = report.checked(source, BehavioralModel.model_validate(acceptance_model(False)))
    assert checked.coverage[0].quote == source[2:]
    assert checked.coverage[0].start == 2
