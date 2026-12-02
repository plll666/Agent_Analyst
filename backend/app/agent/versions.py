"""Единый реестр версий алгоритмов и контрактов агента (AG-04 P0).

Константы версий объявлены здесь как единственный источник истины: профиль
генерации, снимок запуска ``RunConfigSnapshot`` и граф DAG читают одни и те
же значения, что исключает расходящиеся дубли.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.agent.prompts import (
    AUDIT_PROMPT_VERSION,
    EXPLANATION_PROMPT_VERSION,
    MODELING_PROMPT_VERSION,
)
from app.agent.reasoning import REASONING_ADAPTER_VERSION
from app.domain.behavioral_model import MODEL_SCHEMA_VERSION

RUN_CONFIG_SCHEMA_VERSION = "run-config-2"
"""Версия формата несекретного снимка конфигурации прогона."""

AGENT_LOGIC_VERSION = "agent-dag-2"
"""Версия логики DAG (построение -> ворота -> аудит -> проверка -> объяснение)."""

AUDITOR_VERSION = "auditor-1"
"""Версия алгоритма сопоставления и валидации отчёта аудита."""

TLA_COMPILER_VERSION = "tla-compiler-1"
"""Версия компилятора JSON-модели в спецификацию TLA+."""

TLC_PARSER_VERSION = "tlc-output-1"
"""Версия разбора вывода моделчекера TLC."""

__all__ = [
    "AGENT_LOGIC_VERSION",
    "AUDITOR_VERSION",
    "AUDIT_PROMPT_VERSION",
    "AlgorithmVersions",
    "EXPLANATION_PROMPT_VERSION",
    "MODELING_PROMPT_VERSION",
    "MODEL_SCHEMA_VERSION",
    "REASONING_ADAPTER_VERSION",
    "RUN_CONFIG_SCHEMA_VERSION",
    "TLA_COMPILER_VERSION",
    "TLC_PARSER_VERSION",
    "current_versions",
]


class AlgorithmVersions(BaseModel):
    """Версии всех алгоритмов агента и формального ядра, входящих в ключ прогона."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_schema: str = MODEL_SCHEMA_VERSION
    agent_logic: str = AGENT_LOGIC_VERSION
    modeling_prompt: str = MODELING_PROMPT_VERSION
    audit_prompt: str = AUDIT_PROMPT_VERSION
    explanation_prompt: str = EXPLANATION_PROMPT_VERSION
    auditor: str = AUDITOR_VERSION
    reasoning_adapter: str = REASONING_ADAPTER_VERSION
    tla_compiler: str = TLA_COMPILER_VERSION
    tlc_parser: str = TLC_PARSER_VERSION


def current_versions() -> AlgorithmVersions:
    """Собрать актуальный снимок версий текущего кода процесса."""
    return AlgorithmVersions()
