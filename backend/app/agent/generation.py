"""Профиль генерации и неизменяемый снимок конфигурации прогона
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agent.llm import LLMSettings, llm_config_id
from app.agent.reasoning import (
    ReasoningCapabilityState,
    ReasoningEffectiveMode,
    ReasoningPlan,
    ReasoningScalar,
    plan_from_flag,
)
from app.agent.versions import (
    AGENT_LOGIC_VERSION,
    AUDIT_PROMPT_VERSION,
    AUDITOR_VERSION,
    EXPLANATION_PROMPT_VERSION,
    MODEL_SCHEMA_VERSION,
    MODELING_PROMPT_VERSION,
    REASONING_ADAPTER_VERSION,
    RUN_CONFIG_SCHEMA_VERSION,
    AlgorithmVersions,
    current_versions,
)
from app.domain.input_key import KEY_ALGORITHM_VERSION, canonical_json, compute_input_key

__all__ = [
    "AGENT_LOGIC_VERSION",
    "ConfigurationUnavailableError",
    "GenerationProfile",
    "RunConfigSnapshot",
    "assert_snapshot_compatible",
    "build_run_config_snapshot",
    "current_versions",
    "generation_profile",
]


class ConfigurationUnavailableError(RuntimeError):
    """Сохранённый снимок больше не совместим с текущей версией кода или модели."""

    reason_code = "CONFIGURATION_UNAVAILABLE"

    def __init__(self, mismatches: list[str]) -> None:
        self.mismatches = tuple(mismatches)
        super().__init__(
            "Сохранённая конфигурация прогона недоступна для выполнения: " + "; ".join(mismatches)
        )


@dataclass(frozen=True, slots=True)
class GenerationProfile:
    """Настройки, при которых агент построил модель, провёл аудит и объяснение."""

    model_schema_version: str
    agent_logic_version: str
    modeling_prompt_version: str
    explanation_prompt_version: str
    build_attempts: int
    max_rebuilds: int
    explanation_attempts: int
    llm_model: str
    llm_provider: str
    llm_structured_mode: str
    llm_temperature: float
    llm_reasoning_effort: str
    llm_reasoning_mode: str
    llm_max_attempts: int
    audit_prompt_version: str = AUDIT_PROMPT_VERSION
    auditor_version: str = AUDITOR_VERSION
    reasoning_adapter_version: str = REASONING_ADAPTER_VERSION
    audit_attempts: int = 3
    llm_config_id: str = ""
    llm_configuration_version: str = "1"
    llm_reasoning_effective_mode: str = ReasoningEffectiveMode.PROVIDER_DEFAULT.value
    llm_reasoning_parameters: tuple[tuple[str, ReasoningScalar], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Представление профиля без секретов — для ключа и сохранения."""
        return {
            "model_schema_version": self.model_schema_version,
            "agent_logic_version": self.agent_logic_version,
            "modeling_prompt_version": self.modeling_prompt_version,
            "audit_prompt_version": self.audit_prompt_version,
            "explanation_prompt_version": self.explanation_prompt_version,
            "auditor_version": self.auditor_version,
            "reasoning_adapter_version": self.reasoning_adapter_version,
            "build_attempts": self.build_attempts,
            "audit_attempts": self.audit_attempts,
            "max_rebuilds": self.max_rebuilds,
            "explanation_attempts": self.explanation_attempts,
            "llm_model": self.llm_model,
            "llm_provider": self.llm_provider,
            "llm_config_id": self.llm_config_id,
            "llm_configuration_version": self.llm_configuration_version,
            "llm_structured_mode": self.llm_structured_mode,
            "llm_temperature": self.llm_temperature,
            "llm_reasoning_effort": self.llm_reasoning_effort,
            "llm_reasoning_mode": self.llm_reasoning_mode,
            "llm_reasoning_effective_mode": self.llm_reasoning_effective_mode,
            "llm_reasoning_parameters": dict(sorted(self.llm_reasoning_parameters)),
            "llm_max_attempts": self.llm_max_attempts,
        }

    def fingerprint(self) -> str:
        """Отпечаток профиля: SHA-256 канонического JSON."""
        return hashlib.sha256(canonical_json(self.as_dict())).hexdigest()


def generation_profile(
    settings: LLMSettings,
    *,
    build_attempts: int,
    max_rebuilds: int,
    explanation_attempts: int,
    reasoning: bool | None,
    audit_attempts: int = 3,
    reasoning_plan: ReasoningPlan | None = None,
) -> GenerationProfile:
    """Собрать профиль прогона из настроек провайдера и границ итерации.

    Args:
        settings: Настройки LLM из окружения.
        build_attempts: Бюджет попыток построения модели.
        max_rebuilds: Лимит перестроений.
        explanation_attempts: Бюджет попыток объяснения.
        reasoning: Выбранный режим рассуждений; ``None`` — умолчание провайдера.
        audit_attempts: Бюджет попыток аудита.
        reasoning_plan: Вычисленный план адаптера рассуждений, если передан.

    Returns:
        Профиль генерации без секретов.
    """
    plan = reasoning_plan or plan_from_flag(
        reasoning,
        reasoning_effort=settings.reasoning_effort,
        adapter_name=settings.reasoning_adapter,
    )
    if plan.requested is None:
        reasoning_mode = "provider_default"
    elif plan.requested:
        reasoning_mode = f"enabled:{settings.reasoning_effort}"
    else:
        reasoning_mode = "disabled"

    return GenerationProfile(
        model_schema_version=MODEL_SCHEMA_VERSION,
        agent_logic_version=AGENT_LOGIC_VERSION,
        modeling_prompt_version=MODELING_PROMPT_VERSION,
        explanation_prompt_version=EXPLANATION_PROMPT_VERSION,
        build_attempts=build_attempts,
        max_rebuilds=max_rebuilds,
        explanation_attempts=explanation_attempts,
        llm_model=settings.model,
        llm_provider=settings.base_url,
        llm_structured_mode=settings.structured_mode,
        llm_temperature=0.0,
        llm_reasoning_effort=settings.reasoning_effort,
        llm_reasoning_mode=reasoning_mode,
        llm_max_attempts=settings.max_attempts,
        audit_prompt_version=AUDIT_PROMPT_VERSION,
        auditor_version=AUDITOR_VERSION,
        reasoning_adapter_version=plan.adapter_version,
        audit_attempts=audit_attempts,
        llm_config_id=llm_config_id(settings),
        llm_configuration_version=settings.configuration_version,
        llm_reasoning_effective_mode=plan.effective_mode.value,
        llm_reasoning_parameters=tuple(sorted(plan.provider_parameters.items())),
    )


class RunConfigSnapshot(BaseModel):
    """Неизменяемый несекретный снимок конфигурации прогона (контракт §7.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = RUN_CONFIG_SCHEMA_VERSION
    versions: AlgorithmVersions = Field(default_factory=current_versions)

    project_id: str | None = None
    requirement_id: str | None = None
    requirement_text_sha256: str | None = None

    llm_provider_profile: str
    llm_config_id: str
    llm_model: str
    llm_configuration_version: str
    llm_structured_mode: str
    llm_temperature: float = 0.0

    reasoning_requested: bool | None = None
    reasoning_effective_mode: ReasoningEffectiveMode = ReasoningEffectiveMode.PROVIDER_DEFAULT
    reasoning_capability_state: ReasoningCapabilityState = ReasoningCapabilityState.UNKNOWN
    reasoning_provider_parameters: dict[str, ReasoningScalar] = Field(default_factory=dict)

    build_attempts: int = Field(ge=1)
    audit_attempts: int = Field(default=3, ge=1)
    max_rebuilds: int = Field(ge=0)
    explanation_attempts: int = Field(ge=1)
    analysis_total_timeout_seconds: float | None = Field(default=None, gt=0)
    llm_max_output_tokens: int | None = Field(default=None, ge=1)

    engine_version: str | None = None
    engine_timeout_seconds: int | None = Field(default=None, ge=1)
    engine_state_limit: int | None = Field(default=None, ge=1)
    engine_workers: str | None = None

    def public_dict(self) -> dict[str, Any]:
        """Публичная проекция снимка без секретов."""
        return self.model_dump(mode="json")

    def configuration_payload(self) -> dict[str, Any]:
        """Часть конфигурации анализа без привязки к версии требования (§7.3)."""
        return {
            "schema_version": self.schema_version,
            "versions": self.versions.model_dump(mode="json"),
            "llm": {
                "provider_profile": self.llm_provider_profile,
                "config_id": self.llm_config_id,
                "model": self.llm_model,
                "configuration_version": self.llm_configuration_version,
                "structured_mode": self.llm_structured_mode,
                "temperature": self.llm_temperature,
                "max_output_tokens": self.llm_max_output_tokens,
                "reasoning": {
                    "requested": self.reasoning_requested,
                    "effective_mode": self.reasoning_effective_mode.value,
                    "capability_state": self.reasoning_capability_state.value,
                    "provider_parameters": dict(sorted(self.reasoning_provider_parameters.items())),
                },
            },
            "budgets": {
                "build_attempts": self.build_attempts,
                "audit_attempts": self.audit_attempts,
                "max_rebuilds": self.max_rebuilds,
                "explanation_attempts": self.explanation_attempts,
                "analysis_total_timeout_seconds": self.analysis_total_timeout_seconds,
            },
            "engine": {
                "version": self.engine_version,
                "timeout_seconds": self.engine_timeout_seconds,
                "state_limit": self.engine_state_limit,
                "workers": self.engine_workers,
            },
        }

    def configuration_fingerprint(self) -> str:
        """Отпечаток конфигурации для независимой проверки ``freshness.configuration``."""
        digest = hashlib.sha256(canonical_json(self.configuration_payload())).hexdigest()
        return f"sha256:{digest}"

    def input_key(self) -> str:
        """Канонический ключ входа из того же DTO снимка (контракт §7.1–7.2)."""
        return compute_input_key(
            {
                "algorithm": KEY_ALGORITHM_VERSION,
                "kind": "requirement_analysis",
                "project_id": self.project_id,
                "requirement_id": self.requirement_id,
                "requirement_text_sha256": self.requirement_text_sha256,
                "configuration": self.configuration_payload(),
            }
        )

    def compatibility_mismatches(
        self,
        *,
        current_versions_obj: AlgorithmVersions | None = None,
        settings: LLMSettings | None = None,
    ) -> list[str]:
        """Проверить совместимость снимка с текущей версией кода и профилем провайдера."""
        mismatches: list[str] = []
        if self.schema_version != RUN_CONFIG_SCHEMA_VERSION:
            mismatches.append(
                f"schema_version={self.schema_version!r} != {RUN_CONFIG_SCHEMA_VERSION!r}"
            )
        target = current_versions_obj or current_versions()
        for field_name in target.__class__.model_fields:
            saved_val = getattr(self.versions, field_name)
            actual_val = getattr(target, field_name)
            if saved_val != actual_val:
                mismatches.append(f"versions.{field_name}={saved_val!r} != {actual_val!r}")

        if settings is not None:
            actual_config_id = llm_config_id(settings)
            if self.llm_model != settings.model:
                mismatches.append(f"llm_model={self.llm_model!r} != {settings.model!r}")
            if self.llm_configuration_version != settings.configuration_version:
                mismatches.append(
                    f"llm_configuration_version={self.llm_configuration_version!r}"
                    f" != {settings.configuration_version!r}"
                )
            if self.llm_config_id != actual_config_id:
                mismatches.append(f"llm_config_id={self.llm_config_id!r} != {actual_config_id!r}")
        return mismatches


def build_run_config_snapshot(
    settings: LLMSettings,
    *,
    reasoning_plan: ReasoningPlan | None = None,
    reasoning: bool | None = None,
    build_attempts: int = 3,
    audit_attempts: int = 3,
    max_rebuilds: int = 2,
    explanation_attempts: int = 3,
    analysis_total_timeout_seconds: float | None = None,
    llm_max_output_tokens: int | None = None,
    project_id: str | None = None,
    requirement_id: str | None = None,
    requirement_text_sha256: str | None = None,
    engine_version: str | None = None,
    engine_timeout_seconds: int | None = None,
    engine_state_limit: int | None = None,
    engine_workers: str | None = None,
    versions: AlgorithmVersions | None = None,
) -> RunConfigSnapshot:
    """Собрать канонический снимок запуска для сохранения до постановки в очередь."""
    plan = reasoning_plan or plan_from_flag(
        reasoning,
        reasoning_effort=settings.reasoning_effort,
        adapter_name=settings.reasoning_adapter,
    )
    resolved_max_tokens = (
        llm_max_output_tokens if llm_max_output_tokens is not None else settings.max_output_tokens
    )
    return RunConfigSnapshot(
        versions=versions or current_versions(),
        project_id=project_id,
        requirement_id=requirement_id,
        requirement_text_sha256=requirement_text_sha256,
        llm_provider_profile=settings.base_url,
        llm_config_id=llm_config_id(settings),
        llm_model=settings.model,
        llm_configuration_version=settings.configuration_version,
        llm_structured_mode=settings.structured_mode,
        llm_temperature=0.0,
        reasoning_requested=plan.requested,
        reasoning_effective_mode=plan.effective_mode,
        reasoning_capability_state=plan.capability_state,
        reasoning_provider_parameters=dict(plan.provider_parameters),
        build_attempts=build_attempts,
        audit_attempts=audit_attempts,
        max_rebuilds=max_rebuilds,
        explanation_attempts=explanation_attempts,
        analysis_total_timeout_seconds=analysis_total_timeout_seconds,
        llm_max_output_tokens=resolved_max_tokens,
        engine_version=engine_version,
        engine_timeout_seconds=engine_timeout_seconds,
        engine_state_limit=engine_state_limit,
        engine_workers=engine_workers,
    )


def assert_snapshot_compatible(
    snapshot: RunConfigSnapshot,
    *,
    current_versions_obj: AlgorithmVersions | None = None,
    settings: LLMSettings | None = None,
) -> None:
    """Убедиться, что воркер исполняет совместимый снимок, а не новую конфигурацию."""
    mismatches = snapshot.compatibility_mismatches(
        current_versions_obj=current_versions_obj,
        settings=settings,
    )
    if mismatches:
        raise ConfigurationUnavailableError(mismatches)
