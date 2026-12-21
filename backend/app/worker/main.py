"""Фоновые задачи arq: проверка модели, объяснение и запись результата.

Задача получает идентификатор строки ``verifications``, а не саму модель: модель
читается из БД по ``model_version_id``, поэтому воркер работает ровно с тем
документом, который агент положил в базу, и не может проверить другую версию.

Движок и агент остаются разными компонентами: ``ModelChecker`` не знает про LLM,
а объяснение вызывается уже после того, как статус получен. Если LLM недоступна,
результат движка всё равно записывается с честным шаблонным текстом — проверка не
должна пропадать из-за провайдера.

Каждая задача идемпотентна и защищена finalizer'ом:

* ``job_id`` равен идентификатору прогона, поэтому потерянный прогон можно
  перевставить без дублей;
* задача тянет прогон только в статусе ``PENDING`` — повтор постановки после
  сбое не запускает работу заново;
* неожиданное исключение или снятие задачи по ``job_timeout`` записывает
  ``ENGINE_ERROR`` в строку прогона, а не молча завершает задачу;
* свип-цикл переводит в ``ENGINE_ERROR`` строки, которые задача не обработала.
"""

import asyncio
import contextlib
import hashlib
import logging
import os
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from arq.connections import RedisSettings
from arq.jobs import Job, JobStatus
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.auditor import AuditReport as AgentAuditReport
from app.agent.budget import AnalysisBudget
from app.agent.errors import public_llm_error
from app.agent.explainer import explain_result
from app.agent.fix_proposals import validate_fix_proposal
from app.agent.llm import LLMClient, LLMError, LLMSettings, OpenAILLMClient, client_from_env
from app.agent.orchestrator import (
    ENGINE_WHEN_AGENT_FAILED,
    AgentEvent,
    CycleLimits,
    generation_profile,
    run_iteration,
)
from app.agent.reasoning import ReasoningCapabilityState, resolve_reasoning_plan
from app.agent.stages import (
    REASON_GATE_REJECTED,
    REASON_MODEL_INTERPRETATION_ERROR,
)
from app.agent.telemetry import CallTrace, active_trace
from app.config import get_settings
from app.database.models import (
    FixProposal,
    RunDelivery,
    Verification,
    VerificationEvent,
    WorkerState,
)
from app.database.session import create_engine_and_sessionmaker, get_database_url
from app.domain.audit import AuditReport as StoredAuditReport
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.explanation import summary_for
from app.domain.stages import (
    AGENT_REBUILD,
    STAGE_UPDATED,
    Stage,
    StageScope,
    StageState,
    stage_event_data,
)
from app.domain.verdict import combine
from app.domain.verification import (
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)
from app.repositories import runs
from app.services import proposals
from app.services.database_setup import verify_runtime
from app.services.diagnostics import (
    bind as diagnostic_bind,
)
from app.services.diagnostics import (
    context as diagnostic_context,
)
from app.services.diagnostics import (
    event as diagnostic_event,
)
from app.services.diagnostics import (
    failure as diagnostic_failure,
)
from app.services.llm_capacity import CapacityLLMClient
from app.services.run_key import (
    analysis_input_key,
    executable_snapshot,
    llm_config_id,
    model_check_config_snapshot,
    model_check_input_key,
)
from app.services.storage import StorageUnavailableError
from app.worker.artifacts import (
    DurableArtifactStore,
    LocalArtifactStore,
    RunArtifacts,
    StoredArtifact,
)
from app.worker.leases import LeaseLostError, ownership, session_scope
from app.worker.model_checker import EngineSettings, ModelChecker
from app.worker.proposals import automatically_request, generate_proposal, sweep_proposals
from app.worker.repository import (
    AnalysisContext,
    RunContext,
    VerificationNotFoundError,
    attach_model_version,
    load_analysis_context,
    load_run_context,
    save_artifact_rows,
    save_audited_model,
    save_llm_metrics,
    save_property_result,
    save_result,
)

# Без этого INFO-логи приложения (вызовы LLM, версии промптов, токены) теряются:
# arq настраивает только свои логгеры, а корень остаётся на WARNING.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger(__name__)

# Внутри Compose переменная задана (redis://redis:6379/0), локальный запуск
# по умолчанию ходит на localhost — как и в docker compose сервиса redis.
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
ENGINE_WHEN_NOT_RUN = "TLC"
ENGINE_WHEN_CRASHED = "NONE"
MAX_REBUILDS = 2

_ENGINE_KEY = "model_checker"
_STORE_KEY = "artifact_store"
_SESSIONS_KEY = "db_sessionmaker"
_LLM_KEY = "llm_client"
_SWEEP_TASK_KEY = "pending_sweep_task"

_SWEEP_INTERVAL_SECONDS = 30.0
# Свежий прогон не трогаем: постановка задачи ещё в полёте после коммита.
_SWEEP_MIN_AGE_SECONDS = 45.0
# Порог ENGINE_ERROR выше job_timeout (900 с), чтобы не считать активную задачу зависшей.
_SWEEP_DEADLINE_SECONDS = 2 * 900.0


class CheckBehaviorError(RuntimeError):
    """Проверку выполнить нельзя и записать результат некуда.

    Отдельный тип нужен, чтобы arq пометил задачу как упавшую: молчаливый выход
    оставил бы строку в ``PENDING`` навсегда, и фронт опрашивал бы её до
    бесконечности.
    """


async def ping(_ctx: dict[str, Any]) -> str:
    """Проверка живости очереди: задача доходит до воркера и возвращает результат."""
    return "pong"


async def run_analysis(
    ctx: dict[str, Any], verification_id: str, reasoning: bool | None = None
) -> str:
    """Провести итерацию агента: построить модель, проверить, объяснить, записать.

    Итерация целиком живёт в воркере: HTTP-запрос отвечает сразу, а агент
    работает в фоне. Модель сохраняется сразу после ворот — пользователь видит
    её, пока движок ещё перебирает состояния.

    Задача защищена finalizer'ом. Неожиданное исключение или снятие по
    ``job_timeout`` записывает ``ENGINE_ERROR`` в строку прогона, поэтому
    «вечно ожидающих» строк не остаётся. После обычного исключения задача
    перезапускается arq: идемпотентная проверка статуса запрещает работу
    повторно.

    Args:
        ctx: Контекст arq с адаптерами, подготовленными в :func:`startup`.
        verification_id: Идентификатор строки ``verifications``.
        reasoning: Рассуждать ли модели до ответа; ``None`` — умолчание провайдера.

    Returns:
        Терминальный статус строкой.

    Raises:
        CheckBehaviorError: если строки прогона нет либо сохранить результат не
            удалось.
    """
    identifier = uuid.UUID(verification_id)
    sessions = ctx[_SESSIONS_KEY]
    try:
        result = await _run_cancellable(
            sessions, identifier, _run_agent_iteration(ctx, identifier, reasoning)
        )
        ownership.set(None)
        await automatically_request(ctx, identifier)
        return result
    except (CheckBehaviorError, LeaseLostError):
        raise
    except (asyncio.CancelledError, TimeoutError):
        # arq ждёт нас по job_timeout, снятие по рестарту прерывает работу
        # в произвольной точке — результат должен появиться в БД.
        await _finalize_crashed(
            sessions,
            identifier,
            "итерация прервана: снята по job_timeout или при остановке воркера",
        )
        raise
    except Exception as error:
        # В строке прогона — честный отказ, а не висящее PENDING: воркер
        # обязан описать, что упало, иначе фронт показывал бы «идёт анализ».
        await _finalize_crashed(sessions, identifier, f"итерация упала: {error!r}")
        raise
    finally:
        ownership.set(None)
        diagnostic_context.set({})


async def _run_agent_iteration(
    ctx: dict[str, Any], identifier: uuid.UUID, reasoning: bool | None
) -> str:
    """Тело задачи :func:`run_analysis` без finalizer'а."""
    sessionmaker = ctx[_SESSIONS_KEY]
    checker: ModelChecker = ctx[_ENGINE_KEY]
    store: LocalArtifactStore = ctx[_STORE_KEY]
    client: LLMClient | None = ctx.get(_LLM_KEY)

    try:
        context = await load_analysis_context(sessionmaker, identifier)
    except VerificationNotFoundError as missing:
        raise CheckBehaviorError(str(missing)) from missing

    async with session_scope(sessionmaker) as session:
        stored_run = await session.get(Verification, identifier)
        assert stored_run is not None
        expected_key = stored_run.input_key
        snapshot = stored_run.run_config
        deadline_at = stored_run.deadline_at
        proposal = None
        source = None
        draft = None
        if stored_run.fix_proposal_id:
            proposal = await session.get(FixProposal, stored_run.fix_proposal_id)
            if proposal is None or proposal.validation_verification_id != identifier:
                raise CheckBehaviorError("Предложение не связано с этим прогоном")
            source_run = await session.get(Verification, proposal.source_verification_id)
            assert source_run is not None
            source = await proposals.source_for(
                session, source_run, proposal.source_property_result_id
            )
            draft = proposals.verified_candidate(proposal, source.requirement)
    if expected_key and context.requirement_id and context.requirement_text:
        if (
            not snapshot
            or not executable_snapshot(snapshot)
            or not await _engine_binary_available(EngineSettings.from_env())
            or (
                proposals.validation_key(snapshot, proposal, context.requirement_text, reasoning)
                if proposal is not None
                else analysis_input_key(
                    project_id=context.project_id,
                    requirement_id=context.requirement_id,
                    requirement_text=context.requirement_text,
                    reasoning=reasoning,
                    snapshot=snapshot,
                )
            )
            != expected_key
        ):
            async with session_scope(sessionmaker) as session:
                row = await session.get(Verification, identifier)
                assert row is not None
                row.reason_code = "CONFIGURATION_UNAVAILABLE"
            await _finalize_crashed(
                sessionmaker, identifier, "Сохранённая конфигурация недоступна этому воркеру"
            )
            return str(VerificationStatus.ENGINE_ERROR)
        engine = snapshot["engine"]
        checker = ModelChecker(
            replace(
                EngineSettings.from_env(),
                timeout_seconds=engine["timeout_seconds"],
                state_limit=engine["state_limit"],
                workers=engine["workers"],
            )
        )
        reasoning = snapshot["llm"].get("send_reasoning", snapshot["llm"]["reasoning"])

    if client is None:
        return await _fail_without_llm(sessionmaker, context)
    if not context.requirement_text:
        return await _fail_without_llm(
            sessionmaker, context, "у проекта нет текста требования: строить модель не из чего"
        )

    # Ключ — путь файла: при перестройке модели свойство проверяется повторно,
    # и последняя версия артефактов должна заменить предыдущую, а не задвоиться.
    artifacts: dict[str, StoredArtifact] = {}
    active_check: Stage | None = None
    storage_failed = False

    async def check_property(model: BehavioralModel, prop: Property) -> VerificationResult:
        async def emit_core(stage: Stage) -> None:
            if active_check is not None:
                stage = stage.model_copy(
                    update={
                        "parent_stage_id": active_check.stage_id,
                        "build_index": active_check.build_index,
                    }
                )
            await emit_stage(stage)

        outcome = await checker.check(model, prop, emit_stage=emit_core)
        await save_property_result(
            sessionmaker,
            context,
            active_check.build_index if active_check else 0,
            prop.id,
            prop.description,
            outcome.result,
        )
        nonlocal storage_failed
        try:
            stored_files = await asyncio.to_thread(
                store.save_run,
                str(context.verification_id),
                [
                    RunArtifacts(
                        property_id=prop.id,
                        spec=outcome.spec.tla,
                        cfg=outcome.spec.cfg,
                        output=outcome.output,
                    )
                ],
                project_id=context.project_id,
                model_version_id=context.model_version_id,
                build_index=active_check.build_index if active_check else 0,
            )
        except StorageUnavailableError:
            storage_failed = True
            raise
        for stored in stored_files:
            artifacts[stored.storage_uri] = stored
        return outcome.result

    async def on_audit(model: BehavioralModel, report: AgentAuditReport) -> None:
        nonlocal context
        payload = report.as_dict()
        payload.pop("build_index", None)
        payload.pop("error_detail", None)
        stored = StoredAuditReport.model_validate(payload)
        version_id = await save_audited_model(
            sessionmaker, context, model, report.build_index, stored
        )
        if report.status == "PASSED":
            await attach_model_version(sessionmaker, context.verification_id, version_id)
            context = replace(context, model_version_id=version_id)

    async def emit_stage(event: AgentEvent) -> None:
        """Записать событие прогона в историю и связать его с текущим этапом.

        Воркер делает две вещи, которых не делает агент: добавляет идентичность
        прогона и сохраняет событие так, чтобы история осталась после
        перезапуска. Здесь же он вкладывает этапы ядра в текущий ``agent/check``
        и превращает отказ ворот или объяснения в событие ``agent.rebuild``:
        граф сообщает причину, а воркер решает, как она выглядит в истории.
        """
        nonlocal active_check
        if isinstance(event, Stage):
            if event.scope == "agent" and event.state == "RUNNING":
                diagnostic_bind(stage=event.name, build_index=str(event.build_index or 0))
            diagnostic_event(
                "stage.updated",
                stage_id=event.stage_id,
                stage=event.name,
                state=str(event.state),
                duration_ms=event.duration_ms,
            )
        if isinstance(event, Stage):
            if event.scope is StageScope.AGENT and event.name == "check":
                active_check = event if event.state is StageState.RUNNING else None
            kind = "stage.statistics" if event.statistics else STAGE_UPDATED
            async with session_scope(sessionmaker) as session:
                if event.state is StageState.RUNNING:
                    await _ensure_not_cancelled(session, identifier)
                await runs.append_event(
                    session,
                    identifier,
                    kind,
                    stage_event_data(event),
                    event.stage_id,
                )
                if event.scope is StageScope.AGENT and event.reason_code in {
                    REASON_GATE_REJECTED,
                    REASON_MODEL_INTERPRETATION_ERROR,
                }:
                    await runs.append_event(
                        session,
                        identifier,
                        AGENT_REBUILD,
                        {
                            "from_build_index": event.build_index,
                            "to_build_index": event.build_index + 1,
                            "reason_code": event.reason_code,
                            "message": "Агент перестраивает модель после замечаний",
                        },
                    )
            return
        async with session_scope(sessionmaker) as session:
            await runs.append_event(
                session,
                identifier,
                AGENT_REBUILD,
                event.model_dump(mode="json"),
                None,
            )

    settings = LLMSettings.from_env()
    if snapshot and snapshot.get("schema_version") == 2:
        llm = snapshot["llm"]
        settings = replace(
            settings,
            timeout_seconds=llm["timeout_seconds"],
            max_attempts=snapshot["agent"]["build_attempts"],
            structured_mode=llm["structured_mode"],
            transport_retries=llm["transport_retries"],
            transport_backoff_seconds=llm["transport_backoff_seconds"],
            reasoning_effort=llm["configured_reasoning_effort"],
            reasoning_supported=llm["reasoning_supported"],
            max_output_tokens=llm.get("max_output_tokens"),
            token_limit_parameter=llm.get("token_limit_parameter"),
            reasoning_adapter=llm.get("reasoning_adapter", "auto"),
            configuration_version=llm.get("configuration_version", "1"),
        )
    owned_client = None
    if snapshot and snapshot.get("schema_version") == 2:
        owned_client = OpenAILLMClient(settings)
        client = (
            CapacityLLMClient(owned_client, sessionmaker, deadline_at)
            if deadline_at
            else owned_client
        )
    saved_limits = snapshot.get("agent", {}) if snapshot else {}
    limits = CycleLimits(
        build_attempts=saved_limits.get("build_attempts", settings.max_attempts),
        max_rebuilds=saved_limits.get("max_rebuilds", MAX_REBUILDS),
        explanation_attempts=saved_limits.get("explanation_attempts", settings.max_attempts),
        audit_attempts=saved_limits.get("audit_attempts", settings.max_attempts),
    )
    generation = generation_profile(
        settings,
        build_attempts=limits.build_attempts,
        max_rebuilds=limits.max_rebuilds,
        explanation_attempts=limits.explanation_attempts,
        reasoning=reasoning,
    )
    logger.info("прогон %s: профиль генерации %s", identifier, generation.fingerprint())

    trace = CallTrace((snapshot or {}).get("llm", {}).get("config_id"), stored_run.reasoning_info)
    trace_marker = active_trace.set(trace)
    info = stored_run.reasoning_info
    reasoning_plan = None
    if info is not None:
        reasoning_plan = resolve_reasoning_plan(
            requested=info.get("requested"),
            capability_state=ReasoningCapabilityState(info["capability_state"]),
            reasoning_effort=settings.reasoning_effort,
            adapter_name=settings.reasoning_adapter,
        )
    budget = (
        AnalysisBudget.from_deadline(deadline_at, max_output_tokens=settings.max_output_tokens)
        if deadline_at
        else None
    )
    validation_outcome = None
    try:
        if proposal is not None:
            assert draft is not None and source is not None
            validation = await validate_fix_proposal(
                client=client,
                proposal=draft,
                original_requirement=source.requirement.raw_text,
                original_property=source.property,
                original_result=source.result,
                check_property=check_property,
                limits=limits,
                on_audit=on_audit,
                reasoning=reasoning,
                emit_stage=emit_stage,
                generation=generation,
                reasoning_plan=reasoning_plan,
                budget=budget,
            )
            iteration = validation.iteration
            validation_outcome = validation.outcome.as_dict()
        else:
            iteration = await run_iteration(
                client=client,
                requirement_text=context.requirement_text,
                check_property=check_property,
                limits=limits,
                on_audit=on_audit,
                reasoning=reasoning,
                emit_stage=emit_stage,
                generation=generation,
                reasoning_plan=reasoning_plan,
                budget=budget,
            )
    finally:
        try:
            if owned_client is not None:
                await owned_client.aclose()
        finally:
            try:
                if trace.rows:
                    await save_llm_metrics(sessionmaker, context, trace.public_rows())
            finally:
                active_trace.reset(trace_marker)

    async with session_scope(sessionmaker) as session:
        row = await session.get(Verification, identifier, with_for_update=True)
        assert row is not None
        if iteration.reasoning_info is not None:
            row.reasoning_info = iteration.reasoning_info.as_dict()
        row.reason_code = iteration.reason_code
    if artifacts:
        await save_artifact_rows(sessionmaker, context, list(artifacts.values()))
    if storage_failed:
        async with session_scope(sessionmaker) as session:
            row = await session.get(Verification, identifier, with_for_update=True)
            assert row is not None
            row.reason_code = "STORAGE_UNAVAILABLE"
        await _finalize_crashed(sessionmaker, identifier, "Обязательные артефакты не сохранены")
        return str(VerificationStatus.ENGINE_ERROR)
    if proposal is not None and validation_outcome is not None:
        async with session_scope(sessionmaker) as session:
            record = await session.get(FixProposal, proposal.id, with_for_update=True)
            if (
                record
                and record.status == "VALIDATING"
                and record.validation_verification_id == identifier
            ):
                record.validation_outcome = validation_outcome
    if iteration.result is not None:
        await save_result(sessionmaker, context, iteration.result, iteration.explanation)

    logger.info(
        "итерация %s: статус %s, решение %s, перестроений %s, замечаний %s, рассуждения %s",
        identifier,
        iteration.status,
        iteration.decision,
        iteration.rebuilds,
        len(iteration.gate_problems),
        reasoning,
    )
    return str(iteration.status)


async def check_behavior(ctx: dict[str, Any], verification_id: str) -> str:
    """Проверить свойства модели, объяснить результат и записать его.

    Свойства проверяются по одному: у результата одно поле ``property_id``, и по
    пачке свойств нельзя честно сказать, какое именно сработало. Прогоны сводятся
    в один результат по правилам ``app.domain.verdict``.

    Args:
        ctx: Контекст arq с адаптерами, подготовленными в :func:`startup`.
        verification_id: Идентификатор строки ``verifications``.

    Returns:
        Терминальный статус строкой: он же попадает в лог задачи, и по нему видно,
        чем закончился прогон, не открывая БД.

    Raises:
        CheckBehaviorError: если строки прогона нет либо сохранить результат не
            удалось. В обоих случаях результат записать некуда, и arq должен
            увидеть падение, а не тихий успех.
    """
    identifier = uuid.UUID(verification_id)
    sessions = ctx[_SESSIONS_KEY]
    try:
        return await _run_cancellable(sessions, identifier, _check_and_save(ctx, identifier))
    except (CheckBehaviorError, LeaseLostError):
        raise
    except (asyncio.CancelledError, TimeoutError):
        await _finalize_crashed(
            sessions,
            identifier,
            "проверка прервана: снята по job_timeout или при остановке воркера",
        )
        raise
    except Exception as error:
        await _finalize_crashed(sessions, identifier, f"проверка упала: {error!r}")
        raise
    finally:
        ownership.set(None)
        diagnostic_context.set({})


async def _check_and_save(ctx: dict[str, Any], identifier: uuid.UUID) -> str:
    """Тело задачи :func:`check_behavior` без finalizer'а."""
    sessionmaker = ctx[_SESSIONS_KEY]
    checker: ModelChecker = ctx[_ENGINE_KEY]
    store: LocalArtifactStore = ctx[_STORE_KEY]

    try:
        run = await load_run_context(sessionmaker, identifier)
    except VerificationNotFoundError as missing:
        raise CheckBehaviorError(str(missing)) from missing

    async with session_scope(sessionmaker) as session:
        stored_run = await session.get(Verification, identifier)
        assert stored_run is not None
        snapshot = stored_run.run_config
        expected_key = stored_run.input_key
    if expected_key:
        current = model_check_config_snapshot()
        compatible = (
            snapshot is not None
            and snapshot.get("schema_version") == 2
            and snapshot.get("model_schema") == current["model_schema"]
            and all(
                snapshot.get("engine", {}).get(key) == current["engine"][key]
                for key in ("compiler", "parser", "version", "binary_sha256")
            )
        )
        explanation_compatible = (
            not snapshot
            or not snapshot.get("explanation_enabled")
            or (executable_snapshot(snapshot) and LLMSettings.from_env().is_configured)
        )
        if (
            not compatible
            or not explanation_compatible
            or not await _engine_binary_available(EngineSettings.from_env())
            or snapshot is None
            or model_check_input_key(
                project_id=run.project_id, model_version_id=run.model_version_id, snapshot=snapshot
            )
            != expected_key
        ):
            async with session_scope(sessionmaker) as session:
                row = await session.get(Verification, identifier)
                assert row is not None
                row.reason_code = "CONFIGURATION_UNAVAILABLE"
            await _finalize_crashed(
                sessionmaker, identifier, "Сохранённая конфигурация TLC недоступна"
            )
            return str(VerificationStatus.ENGINE_ERROR)
        engine_config = snapshot["engine"]
        checker = ModelChecker(
            replace(
                EngineSettings.from_env(),
                timeout_seconds=engine_config["timeout_seconds"],
                state_limit=engine_config["state_limit"],
                workers=engine_config["workers"],
            )
        )

    async def emit_core(stage: Stage) -> None:
        diagnostic_event(
            "stage.updated",
            stage_id=stage.stage_id,
            stage=stage.name,
            state=str(stage.state),
            duration_ms=stage.duration_ms,
        )
        async with session_scope(sessionmaker) as session:
            if stage.state == StageState.RUNNING:
                await _ensure_not_cancelled(session, identifier)
            await runs.append_event(
                session,
                identifier,
                "stage.statistics" if stage.statistics else "stage.updated",
                stage_event_data(stage),
                stage.stage_id,
            )

    result = await _check_model(sessionmaker, checker, store, run, emit_core)
    diagnostic_bind(stage="explain", build_index="0")
    trace = CallTrace(
        snapshot.get("llm", {}).get("config_id")
        if expected_key and snapshot
        else llm_config_id(LLMSettings.from_env())
        if ctx.get(_LLM_KEY)
        else None,
        stored_run.reasoning_info,
    )
    marker = active_trace.set(trace)
    explanation_ctx = dict(ctx)
    owned_client = None
    if expected_key:
        # A keyed historical run must never silently use new worker defaults.
        explanation_ctx[_LLM_KEY] = None
        if (
            snapshot
            and snapshot.get("explanation_enabled")
            and result.status == "PROPERTY_VIOLATED"
        ):
            saved = snapshot["llm"]
            settings = replace(
                LLMSettings.from_env(),
                timeout_seconds=saved["timeout_seconds"],
                max_attempts=snapshot["agent"]["explanation_attempts"],
                structured_mode=saved["structured_mode"],
                transport_retries=saved["transport_retries"],
                transport_backoff_seconds=saved["transport_backoff_seconds"],
                reasoning_effort=saved["configured_reasoning_effort"],
                reasoning_supported=saved["reasoning_supported"],
                max_output_tokens=saved.get("max_output_tokens"),
                token_limit_parameter=saved.get("token_limit_parameter"),
            )
            owned_client = OpenAILLMClient(settings)
            explanation_ctx[_LLM_KEY] = owned_client
            explanation_ctx["explanation_attempts"] = settings.max_attempts
    if explanation_ctx.get(_LLM_KEY) is not None and stored_run.deadline_at is not None:
        explanation_ctx[_LLM_KEY] = CapacityLLMClient(
            explanation_ctx[_LLM_KEY], sessionmaker, stored_run.deadline_at
        )
    try:
        result, explanation = await _explain(explanation_ctx, run, result)
    finally:
        try:
            if owned_client is not None:
                await owned_client.aclose()
            if trace.rows:
                await save_llm_metrics(sessionmaker, run, trace.public_rows())
        finally:
            active_trace.reset(marker)
    try:
        await save_result(sessionmaker, run, result, explanation)
    except VerificationNotFoundError as missing:
        raise CheckBehaviorError(str(missing)) from missing

    logger.info(
        "прогон %s: статус %s, свойство %s",
        identifier,
        result.status,
        result.property_id,
    )
    return str(result.status)


async def _check_run_is_pending(
    sessionmaker: async_sessionmaker[AsyncSession], verification_id: uuid.UUID
) -> str | None:
    """Отказаться от прогона, который уже не находится в статусе ``PENDING``.

    Задача становится идемпотентной: повторная постановка после сбоя или свип
    не запускает работу для прогона, у которого результат уже записан.

    Raises:
        CheckBehaviorError: если строки прогона нет — сохранять результат некуда.
    """
    async with session_scope(sessionmaker) as session:
        row = await session.scalar(
            select(Verification).where(Verification.id == verification_id).with_for_update()
        )
        if row is None:
            raise CheckBehaviorError(f"прогон {verification_id} не найден")
        if row.status != VerificationStatus.PENDING:
            logger.info("прогон %s пропущен: статус %s уже записан", verification_id, row.status)
            return str(row.status)
        if row.deadline_at is not None and row.deadline_at <= datetime.now(UTC):
            row.reason_code = "ANALYSIS_BUDGET_EXCEEDED"
            await runs.save_result(
                session,
                row.id,
                status="TIMEOUT",
                engine=ENGINE_WHEN_CRASHED,
                business_summary="Исчерпан общий бюджет времени анализа",
            )
            return "TIMEOUT"
        if row.execution_status != "QUEUED":
            raise CheckBehaviorError(f"прогон {verification_id} уже выполняется или отменяется")
        row.execution_status = "RUNNING"
        row.attempt += 1
        row.lease_token = uuid.uuid4()
        row.lease_until = datetime.now(UTC) + timedelta(seconds=get_settings().worker_lease_seconds)
        token = row.lease_token
        diagnostic_bind(
            request_id=str(row.request_id) if row.request_id else None,
            project_id=str(row.project_id),
            verification_id=str(row.id),
            job_id=str(row.id),
            attempt_id=str(token),
        )
        diagnostic_event("worker.claimed", attempt=row.attempt)
        row.started_at = datetime.now().astimezone()
        row.last_event_seq += 1
        session.add(
            VerificationEvent(
                id=uuid.uuid4(),
                verification_id=row.id,
                seq=row.last_event_seq,
                type="run.updated",
                stage_id=None,
                data={"execution_status": "RUNNING", "status": "PENDING"},
                occurred_at=row.started_at,
            )
        )
    ownership.set((verification_id, token))
    return None


async def _ensure_not_cancelled(session: AsyncSession, verification_id: uuid.UUID) -> None:
    """Проверить отмену до запуска следующего этапа."""
    state = await session.scalar(
        select(Verification.execution_status)
        .where(Verification.id == verification_id)
        .with_for_update()
    )
    if state in {"CANCELLING", "CANCELLED"}:
        raise asyncio.CancelledError()


async def _run_cancellable(
    sessionmaker: async_sessionmaker[AsyncSession],
    verification_id: uuid.UUID,
    work: Coroutine[Any, Any, str],
) -> str:
    """Следить за запросом отмены, пока локальная задача выполняется."""
    try:
        existing = await _check_run_is_pending(sessionmaker, verification_id)
    except BaseException:
        work.close()
        raise
    if existing is not None:
        work.close()
        return existing
    task = asyncio.create_task(work)
    last_heartbeat = asyncio.get_running_loop().time()
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            if task.done():
                break
            async with session_scope(sessionmaker) as session:
                row = await session.get(Verification, verification_id)
                assert row is not None
                state: str | None = row.execution_status
                budget_exceeded = row.deadline_at is not None and row.deadline_at <= datetime.now(
                    UTC
                )
                now = asyncio.get_running_loop().time()
                if now - last_heartbeat >= get_settings().worker_heartbeat_seconds:
                    row.lease_until = datetime.now(UTC) + timedelta(
                        seconds=get_settings().worker_lease_seconds
                    )
                    last_heartbeat = now
            if budget_exceeded:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                await _finish_budget(sessionmaker, verification_id)
                return "TIMEOUT"
            if state == "CANCELLING":
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                await _finish_cancelled(sessionmaker, verification_id)
                return "CANCELLED"
        async with session_scope(sessionmaker) as session:
            state = await session.scalar(
                select(Verification.execution_status).where(Verification.id == verification_id)
            )
            saved_status = await session.scalar(
                select(Verification.status).where(Verification.id == verification_id)
            )
        if state == "CANCELLING":
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            await _finish_cancelled(sessionmaker, verification_id)
            return "CANCELLED"
        task_result = await task
        return saved_status if saved_status and saved_status != "PENDING" else task_result
    except BaseException:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        raise


async def _finish_cancelled(
    sessionmaker: async_sessionmaker[AsyncSession], verification_id: uuid.UUID
) -> None:
    async with session_scope(sessionmaker) as session:
        row = await session.scalar(
            select(Verification).where(Verification.id == verification_id).with_for_update()
        )
        if row is None or row.execution_status != "CANCELLING":
            return
        row.execution_status = "CANCELLED"
        row.status = "CANCELLED"
        row.counterexample = None
        row.question = None
        row.root_cause = None
        row.business_summary = "Анализ отменён пользователем"
        row.finished_at = datetime.now().astimezone()
        events = list(
            await session.scalars(
                select(VerificationEvent)
                .where(
                    VerificationEvent.verification_id == row.id,
                    VerificationEvent.stage_id.is_not(None),
                )
                .order_by(VerificationEvent.seq.desc())
            )
        )
        seen: set[str] = set()
        for event in events:
            if event.stage_id is None or event.stage_id in seen:
                continue
            seen.add(event.stage_id)
            snapshot = event.data.get("stage")
            if snapshot is None or snapshot.get("state") != "RUNNING":
                continue
            stage = Stage.model_validate(snapshot)
            closed = stage.model_copy(
                update={
                    "state": StageState.CANCELLED,
                    "finished_at": row.finished_at,
                    "duration_ms": max(
                        0, int((row.finished_at - stage.started_at).total_seconds() * 1000)
                    )
                    if stage.started_at is not None
                    else None,
                    "reason_code": "CANCEL_REQUESTED",
                }
            )
            row.last_event_seq += 1
            session.add(
                VerificationEvent(
                    id=uuid.uuid4(),
                    verification_id=row.id,
                    seq=row.last_event_seq,
                    type="stage.updated",
                    stage_id=stage.stage_id,
                    data=stage_event_data(closed),
                    occurred_at=row.finished_at,
                )
            )
        row.last_event_seq += 1
        session.add(
            VerificationEvent(
                id=uuid.uuid4(),
                verification_id=row.id,
                seq=row.last_event_seq,
                type="run.finished",
                stage_id=None,
                data={"execution_status": "CANCELLED", "status": "CANCELLED"},
                occurred_at=row.finished_at,
            )
        )


async def _finalize_crashed(
    sessionmaker: async_sessionmaker[AsyncSession], verification_id: uuid.UUID, detail: str
) -> None:
    """Записать отказ упавшей задачи под защитой щита.

    Отмена задачи не должна отменить запись: результат должен быть честным и для
    прогона, снятого по ``job_timeout``. Запись защищена :func:`asyncio.shield`,
    а её неудача не скрывается — свип всё равно догонит строку по дедлайнуу.

    Args:
        sessionmaker: Фабрика сессий воркера.
        verification_id: Идентификатор строки ``verifications``.
        detail: Причина отказа — попадает в ``error_detail`` и лог.
    """

    async def write() -> None:
        async with session_scope(sessionmaker) as session:
            await runs.save_result(
                session,
                verification_id,
                status=str(VerificationStatus.ENGINE_ERROR),
                engine=ENGINE_WHEN_CRASHED,
                business_summary=summary_for(VerificationStatus.ENGINE_ERROR),
                error_detail=detail,
            )

    try:
        await asyncio.wait_for(asyncio.shield(write()), timeout=10.0)
    except Exception as shield_error:  # noqa: BLE001 - запись не должна прервать задачу
        logger.error("прогон %s: не удалось записать отказ в БД: %s", verification_id, shield_error)
    else:
        logger.warning("прогон %s: %s", verification_id, detail)


async def _fail_without_llm(
    sessionmaker: async_sessionmaker[AsyncSession],
    context: AnalysisContext,
    detail: str = "LLM не настроена: не заданы LLM_BASE_URL, LLM_API_KEY или LLM_MODEL",
) -> str:
    """Записать отказ агента, когда провайдер недоступен."""
    result = VerificationResult(
        status=VerificationStatus.AGENT_ERROR,
        engine=ENGINE_WHEN_AGENT_FAILED,
        error_detail=detail,
    )
    explanation = VerificationExplanation(
        business_summary=summary_for(VerificationStatus.AGENT_ERROR)
    )
    await save_result(sessionmaker, context, result, explanation)
    logger.warning("итерация %s: %s", context.verification_id, detail)
    return str(result.status)


async def _check_model(
    sessionmaker: async_sessionmaker[AsyncSession],
    checker: ModelChecker,
    store: LocalArtifactStore,
    run: RunContext,
    emit_stage: Callable[[Stage], Awaitable[None]] | None = None,
) -> VerificationResult:
    """Прогнать движок по каждому свойству, сохранить артефакты и свести результаты."""
    try:
        model = BehavioralModel.model_validate(run.document)
    except ValidationError as invalid:
        return VerificationResult(
            status=VerificationStatus.MODEL_INVALID,
            engine=ENGINE_WHEN_NOT_RUN,
            error_detail=f"документ модели не прошёл валидацию: {invalid}",
        )

    outcomes = []
    for prop in model.properties:
        outcome = await checker.check(model, prop, emit_stage=emit_stage)
        await save_property_result(sessionmaker, run, 0, prop.id, prop.description, outcome.result)
        outcomes.append(outcome)
    stored = await asyncio.to_thread(
        store.save_run,
        str(run.verification_id),
        [
            RunArtifacts(
                property_id=prop.id,
                spec=outcome.spec.tla,
                cfg=outcome.spec.cfg,
                output=outcome.output,
            )
            for prop, outcome in zip(model.properties, outcomes, strict=True)
        ],
        project_id=run.project_id,
        model_version_id=run.model_version_id,
        build_index=0,
    )
    await save_artifact_rows(sessionmaker, run, stored)
    return combine([outcome.result for outcome in outcomes])


async def _explain(
    ctx: dict[str, Any], run: RunContext, result: VerificationResult
) -> tuple[VerificationResult, VerificationExplanation]:
    """Объяснить нарушение на языке требований либо вернуть честный шаблон.

    LLM вызывается только при ``PROPERTY_VIOLATED``. Для остальных статусов
    сценария не существует: ``PROPERTY_HOLDS`` — это отсутствие нарушений в
    конечной модели, а таймаут и ошибка движка вообще не результат. Отдавать их
    модели на пересказ значило бы дать ей возможность выдать отказ за успех.

    Returns:
        Результат, дополненный ссылками на требования, и объяснение.
    """
    fallback = VerificationExplanation(business_summary=summary_for(result.status))
    client: LLMClient | None = ctx.get(_LLM_KEY)
    if result.status is not VerificationStatus.PROPERTY_VIOLATED or client is None:
        return result, fallback
    if not run.requirement_text:
        logger.warning(
            "у прогона %s нет текста требования: объяснение остаётся шаблонным",
            run.verification_id,
        )
        return result, fallback

    try:
        model = BehavioralModel.model_validate(run.document)
        answered = await explain_result(
            client,
            requirement_text=run.requirement_text,
            model=model,
            result=result,
            attempts=ctx.get("explanation_attempts", LLMSettings.from_env().max_attempts),
        )
    except (LLMError, ValidationError) as error:
        logger.warning("объяснение контрпримера не получено: %s", public_llm_error(error))
        return result, fallback
    enriched = result.model_copy(update={"related_requirements": answered.related_requirements})
    return enriched, answered.explanation


async def _sweep_pending(ctx: dict[str, Any]) -> int:
    """Перевставить потерянные прогоны и остановить «вечно ожидаемые».

    Строка прогона в статусе ``PENDING`` — собственный «outbox» задачи: постановка
    в broker не входит в транзакцию записи, поэтому постановка может потеряться
    между коммитом и ``enqueue_job``. Свип восстанавливает такие прогоны: задача
    перевставляется по ``job_id``, и повторов не бывает — arq не заводит дубль
    для существующего идентификатора, а идемпотентный обработчик отказывается
    повторять завершённый прогон.

    Returns:
        Сколько прогонов потребовали вмешательства: перевставлены или завершены.
    """
    pool = ctx.get("redis")
    sessions: async_sessionmaker[AsyncSession] = ctx[_SESSIONS_KEY]

    # Прогоны без активной задачи: их можно перевставить или закрыть.
    handled = 0
    horizon = datetime.now().astimezone() - timedelta(seconds=_SWEEP_MIN_AGE_SECONDS)
    async with session_scope(sessions) as session:
        cancelling = list(
            await session.scalars(
                select(Verification).where(
                    Verification.execution_status == "CANCELLING",
                    Verification.created_at <= horizon,
                )
            )
        )
    for row in cancelling:
        job_status = await _job_status(pool, str(row.id))
        if job_status not in (JobStatus.queued, JobStatus.in_progress, JobStatus.deferred):
            await _finish_cancelled(sessions, row.id)
            handled += 1
    for row in await _pending_rows(sessions, horizon):
        if row.deadline_at is not None and row.deadline_at <= datetime.now(UTC):
            await _finish_budget(sessions, row.id)
            handled += 1
            continue
        job_id = str(row.id)
        if row.lease_until is not None and row.lease_until <= datetime.now(UTC):
            handled += await _finalize_stale(sessions, row)
            continue
        job_status = await _job_status(pool, job_id)
        if job_status in (JobStatus.queued, JobStatus.in_progress, JobStatus.deferred):
            continue

        age = (datetime.now().astimezone() - row.created_at).total_seconds()
        if age > _SWEEP_DEADLINE_SECONDS:
            handled += await _finalize_stale(sessions, row)
            continue

        async with session_scope(sessions) as session:
            delivery = await session.get(RunDelivery, row.id)
        try:
            pushed = await _push(pool, row, delivery)
        except Exception:
            logger.warning("Delivery remains pending for verification %s", row.id)
            continue
        if pushed:
            handled += 1
            logger.info("прогон %s перевставлен: задача прогона %s", job_id, job_status)

    return handled + await sweep_proposals(ctx)


async def _pending_rows(
    sessionmaker: async_sessionmaker[AsyncSession], older_than: datetime
) -> list[Verification]:
    """Прогоны ``PENDING`` не старше «свежих»: постановка ещё могла не быть выполнена."""
    async with session_scope(sessionmaker) as session:
        statement = select(Verification).where(
            Verification.status == VerificationStatus.PENDING,
            Verification.execution_status.in_(("QUEUED", "RUNNING")),
            Verification.created_at <= older_than,
        )
        return list((await session.scalars(statement)).all())


async def _job_status(pool: Any, job_id: str) -> JobStatus | None:
    """Статус задачи по ``job_id``; недоступный broker не останавливает свип."""
    try:
        return await Job(job_id=job_id, redis=pool).status()
    except Exception as error:  # noqa: BLE001 - redis недоступен, надо ждать
        logger.warning("не удалось опросить задачу %s: %s", job_id, error)
        return None


async def _push(pool: Any, row: Verification, delivery: RunDelivery | None = None) -> bool:
    """Перевставить задачу прогона: агентная для строк без модели, движковая — с.

    Returns:
        ``True``, если arq создал новую задачу; ``False`` — задача уже стоит
        или выполняется, вмешательства не было.
    """
    if delivery is not None:
        job = await pool.enqueue_job(
            delivery.task_name, str(row.id), _job_id=str(row.id), **delivery.payload
        )
    elif row.model_version_id is None or (row.run_config and "prompts" in row.run_config):
        job = await pool.enqueue_job(
            "run_analysis", str(row.id), _job_id=str(row.id), reasoning=row.reasoning
        )
    else:
        job = await pool.enqueue_job("check_behavior", str(row.id), _job_id=str(row.id))
    return job is not None


async def _finalize_stale(
    sessionmaker: async_sessionmaker[AsyncSession], row: Verification
) -> bool:
    """Закрыть «вечно ожидаемый» прогон как ENGINE_ERROR.

    Свип не перезаписывает терминальный статус: задача могла завершиться
    между выборкой и записью, — проверяется ``WHERE status = 'PENDING'``.

    Returns:
        ``True``, если прогон закрыт; ``False`` — он уже завершился сам.
    """
    detail = (
        f"задача не завершилась за {int(_SWEEP_DEADLINE_SECONDS)} с: воркер не записал результат"
    )
    async with session_scope(sessionmaker) as session:
        pending = await session.scalar(
            select(Verification.id).where(
                Verification.id == row.id,
                Verification.status == VerificationStatus.PENDING,
            )
        )
        if pending is None:
            logger.info("прогон %s уже завершён, свип не трогает", row.id)
            return False
        record = await session.get(Verification, row.id, with_for_update=True)
        if record is None or record.status != VerificationStatus.PENDING:
            return False
        record.reason_code = "WORKER_LOST"
        await runs.save_result(
            session,
            row.id,
            status=str(VerificationStatus.ENGINE_ERROR),
            engine=ENGINE_WHEN_CRASHED,
            business_summary=summary_for(VerificationStatus.ENGINE_ERROR),
            error_detail=detail,
        )
    logger.warning("прогон %s закрыт свипом: %s", row.id, detail)
    return True


async def _sweep_loop(ctx: dict[str, Any]) -> None:
    """Периодическое восстановление прогонов: переводит строки из «PENDING»."""
    while True:
        try:
            await asyncio.sleep(_SWEEP_INTERVAL_SECONDS)
            try:
                await _report_worker(ctx)
            except Exception as error:
                diagnostic_failure("worker.health_report_failed", error)
            await _sweep_pending(ctx)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - свип не должен падать
            logger.warning("свип PENDING не выполнен: %s", error)


async def startup(ctx: dict[str, Any]) -> None:
    """Подключение к брокеру и подготовка адаптеров.

    Свип запускается фоново и перевставляет потерянные прогоны: его период и
    дедлайн зависят от ``job_timeout``, а не от типа задачи.
    """
    logging.getLogger("instructor").setLevel(logging.CRITICAL)
    get_settings().verify_deployment()
    engine, sessionmaker = create_engine_and_sessionmaker()
    try:
        await verify_runtime(get_database_url())
    except BaseException:
        await engine.dispose()
        raise
    ctx["db_engine"] = engine
    ctx[_SESSIONS_KEY] = sessionmaker
    ctx[_ENGINE_KEY] = ModelChecker(EngineSettings.from_env())
    ctx[_STORE_KEY] = DurableArtifactStore.from_env()
    ctx[_LLM_KEY] = client_from_env() if LLMSettings.from_env().is_configured else None
    ctx["worker_id"] = uuid.uuid4()
    await _report_worker(ctx)
    ctx[_SWEEP_TASK_KEY] = asyncio.create_task(_sweep_loop(ctx))
    ctx["started"] = True


async def shutdown(ctx: dict[str, Any]) -> None:
    """Аккуратное завершение: отпустить соединения и остановить свип перед остановкой."""
    sweep: asyncio.Task[None] | None = ctx.pop(_SWEEP_TASK_KEY, None)
    if sweep is not None and not sweep.done():
        sweep.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweep
    client: LLMClient | None = ctx.pop(_LLM_KEY, None)
    if client is not None:
        await client.aclose()
    engine: AsyncEngine | None = ctx.pop("db_engine", None)
    if engine is not None:
        await engine.dispose()
    ctx["started"] = False


class WorkerSettings:
    """Настройки arq. Загружаются командой `arq app.worker.main.WorkerSettings`."""

    functions: list[Any] = [ping, run_analysis, check_behavior, generate_proposal]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(REDIS_URL)
    max_jobs = 1
    job_timeout = 900


async def _finish_budget(sessions: async_sessionmaker[AsyncSession], identifier: uuid.UUID) -> None:
    """Use a separate finalization transaction after cancelling local work."""
    async with session_scope(sessions) as session:
        row = await session.get(Verification, identifier, with_for_update=True)
        if row is not None and row.status == "PENDING":
            row.reason_code = "ANALYSIS_BUDGET_EXCEEDED"
            await runs.save_result(
                session,
                identifier,
                status="TIMEOUT",
                engine=ENGINE_WHEN_CRASHED,
                business_summary="Исчерпан общий бюджет времени анализа",
            )


async def _engine_binary_available(settings: EngineSettings) -> bool:
    """The executable JAR must match the binary identity used in the cache key."""

    def matches() -> bool:
        try:
            with settings.jar.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest() == settings.binary_sha256
        except OSError:
            return False

    return await asyncio.to_thread(matches)


async def _report_worker(ctx: dict[str, Any]) -> None:
    """Persist nonsecret worker capabilities for the protected operator endpoint."""
    available = await _engine_binary_available(ctx[_ENGINE_KEY].settings)
    try:
        queue_available = (
            bool(await asyncio.wait_for(ctx["redis"].ping(), 1)) if ctx.get("redis") else False
        )
    except Exception:
        queue_available = False
    payload = {
        "tlc_binary_verified": available,
        "llm_configured": LLMSettings.from_env().is_configured,
        "queue_available": queue_available,
    }
    async with session_scope(ctx[_SESSIONS_KEY]) as session:
        statement = insert(WorkerState).values(
            id=ctx["worker_id"], updated_at=datetime.now(UTC), capabilities=payload
        )
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[WorkerState.id],
                set_={
                    "updated_at": statement.excluded.updated_at,
                    "capabilities": statement.excluded.capabilities,
                },
            )
        )
