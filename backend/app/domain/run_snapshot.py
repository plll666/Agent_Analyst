"""Typed, secret-free execution snapshots shared by submission and workers."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SnapshotModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EngineSnapshot(SnapshotModel):
    binary_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    compiler: str
    parser: str
    version: str
    timeout_seconds: float = Field(gt=0)
    state_limit: int = Field(gt=0)
    workers: str


class AgentBudgets(SnapshotModel):
    max_rebuilds: int = Field(ge=0)
    build_attempts: int = Field(ge=1)
    explanation_attempts: int = Field(ge=1)
    audit_attempts: int = Field(default=3, ge=1)


class LLMSnapshot(SnapshotModel):
    model: str
    config_id: str
    provider_ref: str
    timeout_seconds: float = Field(gt=0)
    transport_retries: int = Field(ge=0)
    transport_backoff_seconds: float = Field(ge=0)
    reasoning_supported: str
    configured_reasoning_effort: str
    reasoning_adapter: str = "auto"
    configuration_version: str = "1"
    reasoning_provider_parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)
    reasoning_capability_state: str | None = None
    send_reasoning: bool | None = None
    reasoning: bool | None
    reasoning_effort: str | None
    structured_mode: str
    temperature: float
    max_output_tokens: int | None = Field(default=None, gt=0)
    token_limit_parameter: Literal["max_tokens", "max_completion_tokens"] | None = None


class RunInput(SnapshotModel):
    project_id: uuid.UUID
    requirement_id: uuid.UUID
    text_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RunSnapshot(SnapshotModel):
    schema_version: Literal[2]
    kind: Literal["analysis", "model_check"]
    analysis_budget_seconds: int = Field(gt=0)
    model_schema: str
    engine: EngineSnapshot
    agent: AgentBudgets | None = None
    prompts: dict[str, str] | None = None
    agent_logic: str | None = None
    auditor_version: str | None = None
    reasoning_adapter_version: str | None = None
    llm_max_input_chars: int | None = Field(default=None, gt=0)
    llm: LLMSnapshot | None = None
    explanation_enabled: bool | None = None
    input: RunInput | None = None

    @model_validator(mode="after")
    def validate_analysis(self) -> "RunSnapshot":
        """Analysis snapshots include all generation limits and versions."""
        if self.kind == "analysis" and any(
            value is None
            for value in (
                self.agent,
                self.prompts,
                self.agent_logic,
                self.llm_max_input_chars,
                self.llm,
            )
        ):
            raise ValueError("Incomplete analysis snapshot")
        return self
