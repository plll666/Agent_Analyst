"""Сборка ключа входа прогона из конфигурации запуска.

Контракт спринта 3, раздел 3.1: ключ складывается из версии алгоритма,
проекта и выбранной версии требования с хэшем текста, версии схемы модели,
версий промптов и логики агента с лимитами, идентификатора конфигурации
провайдера и модели со всеми фактическими параметрами генерации, а также
версий ядра и лимитов проверки.

Секреты (API-ключ) в ключ не входят: конфигурация провайдера попадает в
ключ только своим хэшем. Изменение любого значимого поля даёт другой ключ,
и прежний результат не переиспользуется молча.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from typing import Any

from pydantic import ValidationError

from app.agent.graph import AGENT_LOGIC_VERSION, MAX_REBUILDS
from app.agent.llm import LLMSettings
from app.agent.prompts import EXPLANATION_PROMPT_VERSION, MODELING_PROMPT_VERSION
from app.config import get_settings
from app.domain.behavioral_model import MODEL_SCHEMA_VERSION
from app.domain.input_key import (
    canonical_json,
    compute_input_key,
    text_digest,
)
from app.domain.run_snapshot import RunSnapshot
from app.worker.model_checker import EngineSettings

# Версии алгоритмов ядра: их меняют вместе с ``app.domain.tla`` и
# ``app.domain.tlc_output`` — другой разбор вывода даёт другие статусы.
TLA_COMPILER_VERSION = "tla-compiler-1"
TLC_PARSER_VERSION = "tlc-output-1"

# Фактические параметры генерации: temperature зашит в клиенте LLM
# (``app.agent.llm``) и одинаков для всех вызовов, поэтому входит в ключ
# константой, а не читается из окружения.
GENERATION_SETTINGS: dict[str, Any] = {"temperature": 0}


def analysis_config_snapshot(reasoning: bool | None) -> dict[str, Any]:
    """Параметры генерации и проверки, сохранённые вместе с прогоном."""
    llm = LLMSettings.from_env()
    engine = EngineSettings.from_env()
    return RunSnapshot.model_validate(
        {
            "schema_version": 2,
            "analysis_budget_seconds": get_settings().analysis_deadline_seconds,
            "kind": "analysis",
            "agent": {
                "max_rebuilds": MAX_REBUILDS,
                "build_attempts": llm.max_attempts,
                "explanation_attempts": llm.max_attempts,
            },
            "prompts": {
                "modeling": MODELING_PROMPT_VERSION,
                "explanation": EXPLANATION_PROMPT_VERSION,
            },
            "agent_logic": AGENT_LOGIC_VERSION,
            "model_schema": MODEL_SCHEMA_VERSION,
            "llm_max_input_chars": get_settings().llm_max_input_chars,
            "llm": {
                "model": llm.model,
                "config_id": llm_config_id(llm),
                "provider_ref": provider_ref(llm),
                "timeout_seconds": llm.timeout_seconds,
                "transport_retries": llm.transport_retries,
                "transport_backoff_seconds": llm.transport_backoff_seconds,
                "reasoning_supported": llm.reasoning_supported,
                "configured_reasoning_effort": llm.reasoning_effort,
                "max_output_tokens": llm.max_output_tokens,
                "token_limit_parameter": llm.token_limit_parameter,
                "reasoning": reasoning,
                "send_reasoning": reasoning,
                "reasoning_effort": llm.reasoning_effort
                if reasoning
                else "none"
                if reasoning is False
                else None,
                "structured_mode": llm.structured_mode,
                **GENERATION_SETTINGS,
            },
            "engine": _engine_part(engine),
        }
    ).model_dump(mode="json", exclude_unset=True)


def model_check_config_snapshot() -> dict[str, Any]:
    """Capture TLC and optional explanation settings before queue submission."""
    if LLMSettings.from_env().is_configured:
        snapshot = analysis_config_snapshot(None)
        snapshot.update(kind="model_check", explanation_enabled=True)
        return RunSnapshot.model_validate(snapshot).model_dump(mode="json", exclude_unset=True)
    return RunSnapshot.model_validate(
        {
            "schema_version": 2,
            "kind": "model_check",
            "explanation_enabled": False,
            "model_schema": MODEL_SCHEMA_VERSION,
            "analysis_budget_seconds": get_settings().analysis_deadline_seconds,
            "engine": _engine_part(EngineSettings.from_env()),
        }
    ).model_dump(mode="json", exclude_unset=True)


def llm_config_id(settings: LLMSettings) -> str:
    """Идентификатор конфигурации провайдера без секретов.

    Хэш складывается из адреса, модели, режима структурного ответа и усилия
    рассуждения: смена модели по изменяемому алиасу или смена умолчаний
    провайдера меняет идентификатор, и прежний результат не переиспользуется.

    Args:
        settings: Настройки клиента LLM.

    Returns:
        Строка ``sha256:<hex>``.
    """
    digest = hashlib.sha256(
        canonical_json(
            {
                "base_url": settings.base_url,
                "model": settings.model,
                "structured_mode": settings.structured_mode,
                "max_output_tokens": settings.max_output_tokens,
                "token_limit_parameter": settings.token_limit_parameter,
                "reasoning_effort": settings.reasoning_effort,
                "reasoning_supported": settings.reasoning_supported,
                "timeout_seconds": settings.timeout_seconds,
                "transport_retries": settings.transport_retries,
                "transport_backoff_seconds": settings.transport_backoff_seconds,
                "configuration_version": os.getenv("LLM_CONFIGURATION_VERSION", "1"),
            }
        )
    ).hexdigest()
    return f"sha256:{digest}"


def analysis_input_key(
    *,
    project_id: uuid.UUID,
    requirement_id: uuid.UUID,
    requirement_text: str,
    reasoning: bool | None,
    snapshot: dict[str, Any] | None = None,
) -> str:
    """Ключ входа итерации агента.

    Args:
        project_id: Проект, в котором запускается анализ.
        requirement_id: Зафиксированная версия требования: новая версия —
            новый вход, даже при совпадающем тексте.
        requirement_text: Точный сохранённый текст требования.
        snapshot: Previously captured configuration, read once by the submitting API.
        reasoning: Режим рассуждений запроса; ``None`` — умолчание провайдера.

    Returns:
        Строка ``sha256:<hex>``.
    """
    config = dict(snapshot if snapshot is not None else analysis_config_snapshot(reasoning))
    config["input"] = {
        "project_id": str(project_id),
        "requirement_id": str(requirement_id),
        "text_sha256": text_digest(requirement_text),
    }
    return compute_input_key(
        {
            "algorithm": "input-key-2",
            "project_id": str(project_id),
            "requirement": {
                "id": str(requirement_id),
                "text_sha256": text_digest(requirement_text),
            },
            "configuration": config,
        }
    )


def model_check_input_key(
    *, project_id: uuid.UUID, model_version_id: uuid.UUID, snapshot: dict[str, Any] | None = None
) -> str:
    """Ключ входа прогона, проверяющего уже построенную модель.

    Отдельная ветка API (``POST /verifications``) не переиспользует результаты
    по ключу, но поле ``input_key`` обязано быть заполнено и у неё: вход такого
    прогона — конкретная версия модели и конфигурация ядра.

    Args:
        project_id: Проект.
        model_version_id: Версия модели, которую проверяют.
        snapshot: Configuration captured once by the submitting API.

    Returns:
        Строка ``sha256:<hex>``.
    """
    config = snapshot if snapshot is not None else model_check_config_snapshot()
    return compute_input_key(
        {
            "algorithm": "input-key-2",
            "kind": "model_check",
            "project_id": str(project_id),
            "model_version_id": str(model_version_id),
            "configuration": config,
        }
    )


def _engine_part(engine: EngineSettings) -> dict[str, Any]:
    """Версии и лимиты проверки — общая часть обоих ключей."""
    return {
        "binary_sha256": engine.binary_sha256,
        "compiler": TLA_COMPILER_VERSION,
        "parser": TLC_PARSER_VERSION,
        "version": engine.version,
        "timeout_seconds": engine.timeout_seconds,
        "state_limit": engine.state_limit,
        "workers": engine.workers,
    }


def provider_ref(settings: LLMSettings) -> str:
    """Resolve immutable provider profile separately from generation budgets and secrets."""
    return (
        "sha256:"
        + hashlib.sha256(
            canonical_json(
                {
                    "base_url": settings.base_url,
                    "model": settings.model,
                    "revision": os.getenv("LLM_CONFIGURATION_VERSION", "1"),
                }
            )
        ).hexdigest()
    )


def executable_snapshot(snapshot: dict[str, Any]) -> bool:
    """Check code/provider identity while preserving saved execution parameters."""
    try:
        RunSnapshot.model_validate(snapshot)
    except ValidationError:
        return False
    current = analysis_config_snapshot(snapshot.get("llm", {}).get("reasoning"))
    return (
        snapshot.get("schema_version") == 2
        and all(
            snapshot.get(key) == current.get(key)
            for key in ("prompts", "agent_logic", "model_schema")
        )
        and snapshot.get("llm", {}).get("provider_ref") == current["llm"]["provider_ref"]
        and all(
            snapshot.get("engine", {}).get(key) == current["engine"][key]
            for key in ("compiler", "parser", "version", "binary_sha256")
        )
    )


def bind_input(snapshot: dict[str, Any], project_id: uuid.UUID, requirement: Any) -> dict[str, Any]:
    """Bind exact immutable input to the persisted execution snapshot."""
    return {
        **snapshot,
        "input": {
            "project_id": str(project_id),
            "requirement_id": str(requirement.id),
            "text_sha256": text_digest(requirement.raw_text),
        },
    }
