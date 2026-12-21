import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database.models import (
    Artifact,
    ModelVersion,
    Project,
    RunDelivery,
    Verification,
    VerificationEvent,
)
from app.domain.verification import (
    Counterexample,
    RelatedRequirement,
    RootCause,
    Statistics,
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)
from app.domain.verification import (
    Verification as DomainVerification,
)
from app.errors import ApiError
from app.services.access import accessible_projects
from app.services.diagnostics import context as diagnostic_context


async def create_model_version(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    version: int,
    source: str,
    document: dict[str, Any],
    schema_hash: str,
    validation_status: str,
    validation_errors: list[str] | None = None,
    parent_version_id: uuid.UUID | None = None,
    requirement_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
) -> ModelVersion:
    """Сохранить интерпретацию агента как объект."""
    record = ModelVersion(
        id=uuid.uuid4(),
        project_id=project_id,
        parent_version_id=parent_version_id,
        requirement_id=requirement_id,
        version=version,
        source=source,
        document=document,
        schema_hash=schema_hash,
        validation_status=validation_status,
        validation_errors=validation_errors or [],
        created_by=created_by,
        created_at=datetime.now().astimezone(),
    )
    session.add(record)
    await session.flush()
    return record


async def create_next_model_version(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    source: str,
    document: dict[str, Any],
    schema_hash: str,
    validation_status: str,
    validation_errors: list[str] | None = None,
    requirement_id: uuid.UUID | None = None,
    parent_version_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
) -> ModelVersion | None:
    """Создать следующую версию модели, заблокировав проект.

    Без блокировки два параллельных запроса прочитали бы один и тот же максимум и
    выдали две версии с одинаковым номером: уникального индекса на
    ``(project_id, version)`` нет.

    Args:
        session: Открытая сессия.
        project_id: Проект, к которому относится модель.
        source: ``agent`` или ``manual``.
        document: Проверенный документ модели.
        schema_hash: Хэш документа.
        validation_status: ``VALID`` или ``INVALID``.
        validation_errors: Список нарушений для невалидной модели.
        requirement_id: Версия требования, по которой построена модель.
        parent_version_id: Предыдущая версия при уточнении.
        created_by: Автор версии.

    Returns:
        Созданная версия либо ``None``, если проекта нет.
    """
    locked = await session.scalar(
        select(Project.id).where(Project.id == project_id).with_for_update()
    )
    if locked is None:
        return None
    current = await session.scalar(
        select(func.max(ModelVersion.version)).where(ModelVersion.project_id == project_id)
    )
    return await create_model_version(
        session,
        project_id,
        version=(current or 0) + 1,
        source=source,
        document=document,
        schema_hash=schema_hash,
        validation_status=validation_status,
        validation_errors=validation_errors,
        requirement_id=requirement_id,
        parent_version_id=parent_version_id,
        created_by=created_by,
    )


async def latest_model_version(
    session: AsyncSession, project_id: uuid.UUID, owner_id: uuid.UUID
) -> ModelVersion | None:
    """Последняя версия модели проекта."""
    statement = (
        select(ModelVersion)
        .join(Project, Project.id == ModelVersion.project_id)
        .where(
            ModelVersion.project_id == project_id,
            ModelVersion.fix_proposal_id.is_(None),
            accessible_projects(owner_id),
        )
        .order_by(ModelVersion.version.desc())
        .limit(1)
    )
    return await session.scalar(statement)


async def list_models_for_owner(
    session: AsyncSession,
    project_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    limit: int = 50,
    before: int | None = None,
) -> list[ModelVersion]:
    """Версии модели по убыванию."""
    statement = (
        select(ModelVersion)
        .join(Project, Project.id == ModelVersion.project_id)
        .where(ModelVersion.project_id == project_id, accessible_projects(owner_id))
        .order_by(ModelVersion.version.desc())
        .limit(limit)
    )
    if before is not None:
        statement = statement.where(ModelVersion.version < before)
    return list(await session.scalars(statement))


async def create_pending_verification(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    model_version_id: uuid.UUID | None,
    engine: str,
    requirement_id: uuid.UUID | None = None,
    reasoning: bool | None = None,
    reasoning_info: dict[str, Any] | None = None,
    input_key: str | None = None,
    run_config: dict[str, Any] | None = None,
    created_by: uuid.UUID | None = None,
    parent_verification_id: uuid.UUID | None = None,
) -> Verification:
    """Завести прогон в статусе ``PENDING``; ``business_summary`` пока пуст.

    ``model_version_id`` может быть пустым: в агентном цикле прогон заводится до
    того, как модель построена, — её строит агент внутри задачи.

    ``requirement_id`` — выбранный на момент запуска текст. Прогон хранит его
    сам: иначе воркер читал бы «текущую» версию проекта, и вход поставленной
    задачи менялся бы от того, что пользователь сохранит, пока задача ждёт.
    """
    await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    active = await session.scalar(
        select(func.count())
        .select_from(Verification)
        .where(
            Verification.project_id == project_id,
            Verification.execution_status.in_(("QUEUED", "RUNNING", "CANCELLING")),
        )
    )
    limit = get_settings().project_max_active_runs
    if (active or 0) >= limit:
        raise ApiError(
            429,
            "ANALYSIS_LIMIT_REACHED",
            "Достигнут лимит активных прогонов проекта",
            {"limit": limit, "active": active},
            headers={"Retry-After": "5"},
        )
    record = Verification(
        id=uuid.uuid4(),
        project_id=project_id,
        model_version_id=model_version_id,
        requirement_id=requirement_id,
        status="PENDING",
        engine=engine,
        reasoning=reasoning,
        reasoning_info=reasoning_info,
        created_by=created_by,
        parent_verification_id=parent_verification_id,
        input_key=input_key,
        run_config=run_config,
        execution_status="QUEUED",
        request_id=uuid.UUID(diagnostic_context.get()["request_id"])
        if diagnostic_context.get().get("request_id")
        else None,
        deadline_at=datetime.now(UTC)
        + timedelta(
            seconds=(run_config or {}).get(
                "analysis_budget_seconds", get_settings().analysis_deadline_seconds
            )
        ),
        business_summary="",
        created_at=datetime.now().astimezone(),
    )
    session.add(record)
    await session.flush()
    session.add(
        RunDelivery(
            verification_id=record.id,
            task_name="run_analysis" if model_version_id is None else "check_behavior",
            payload={"reasoning": reasoning} if model_version_id is None else {},
        )
    )
    await session.flush()
    return record


async def list_verifications(
    session: AsyncSession,
    project_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    limit: int = 50,
    before: uuid.UUID | None = None,
) -> list[Verification]:
    """Прогоны проекта, новые сверху."""
    statement = (
        select(Verification)
        .join(Project, Project.id == Verification.project_id)
        .where(Verification.project_id == project_id, accessible_projects(owner_id))
        .order_by(Verification.created_at.desc(), Verification.id.desc())
        .limit(limit)
    )
    if before is not None:
        anchor = await session.get(Verification, before)
        if anchor is None or anchor.project_id != project_id:
            raise ApiError(422, "VALIDATION_ERROR", "Неверный курсор прогонов")
        statement = statement.where(
            tuple_(Verification.created_at, Verification.id) < (anchor.created_at, anchor.id)
        )
    return list(await session.scalars(statement))


async def get_verification_for_owner(
    session: AsyncSession, verification_id: uuid.UUID, owner_id: uuid.UUID
) -> Verification | None:
    """Прогон по id и владельцу проекта."""
    statement = (
        select(Verification)
        .join(Project, Project.id == Verification.project_id)
        .where(Verification.id == verification_id, accessible_projects(owner_id))
    )
    return await session.scalar(statement)


async def get_verification(
    session: AsyncSession, verification_id: uuid.UUID
) -> Verification | None:
    """Прогон без проверки владельца: вызывается воркером, у которого её нет."""
    return await session.get(Verification, verification_id)


async def append_event(
    session: AsyncSession,
    verification_id: uuid.UUID,
    event_type: str,
    data: dict[str, Any],
    stage_id: str | None = None,
) -> VerificationEvent | None:
    """Атомарно назначить номер событию внутри прогона."""
    record = await session.scalar(
        select(Verification).where(Verification.id == verification_id).with_for_update()
    )
    if record is None or record.execution_status in {"COMPLETED", "FAILED", "CANCELLED"}:
        return None
    record.last_event_seq += 1
    event = VerificationEvent(
        id=uuid.uuid4(),
        verification_id=verification_id,
        seq=record.last_event_seq,
        type=event_type,
        stage_id=stage_id,
        data=data,
        occurred_at=datetime.now().astimezone(),
    )
    session.add(event)
    await session.flush()
    return event


async def save_result(
    session: AsyncSession,
    verification_id: uuid.UUID,
    *,
    status: str,
    engine: str,
    business_summary: str,
    property_id: str | None = None,
    engine_version: str | None = None,
    statistics: dict[str, Any] | None = None,
    counterexample: dict[str, Any] | None = None,
    related_requirements: list[dict[str, Any]] | None = None,
    duration_ms: int | None = None,
    error_detail: str | None = None,
    hypothesis: str | None = None,
    question: str | None = None,
    root_cause: str | None = None,
) -> Verification | None:
    """Записать результат проверки в строку прогона."""
    record = await session.scalar(
        select(Verification).where(Verification.id == verification_id).with_for_update()
    )
    if record is None:
        return None
    if record.execution_status in {"CANCELLING", "CANCELLED", "COMPLETED", "FAILED"}:
        return None

    if record.deadline_at is not None and record.deadline_at <= datetime.now(UTC):
        status = "TIMEOUT"
        property_id = None
        counterexample = None
        related_requirements = None
        hypothesis = question = root_cause = None
        business_summary = "Исчерпан общий бюджет времени анализа"
        record.reason_code = "ANALYSIS_BUDGET_EXCEEDED"
    record.status = status
    record.engine = engine
    record.property_id = property_id
    record.engine_version = engine_version
    record.statistics = statistics
    record.counterexample = counterexample
    record.related_requirements = related_requirements
    record.duration_ms = duration_ms
    record.error_detail = error_detail
    record.business_summary = business_summary
    record.hypothesis = hypothesis
    record.question = question
    record.root_cause = root_cause
    record.execution_status = (
        "COMPLETED" if status in {"PROPERTY_HOLDS", "PROPERTY_VIOLATED"} else "FAILED"
    )
    record.finished_at = datetime.now().astimezone()
    record.last_event_seq += 1
    session.add(
        VerificationEvent(
            id=uuid.uuid4(),
            verification_id=record.id,
            seq=record.last_event_seq,
            type="run.finished",
            stage_id=None,
            data={"execution_status": record.execution_status, "status": record.status},
            occurred_at=record.finished_at,
        )
    )

    await session.flush()
    return record


async def create_artifact(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    kind: str,
    storage_uri: str,
    sha256: str,
    size_bytes: int,
    model_version_id: uuid.UUID | None = None,
    verification_id: uuid.UUID | None = None,
) -> Artifact:
    """Привязать артефакт прогона: ``.tla``, ``.cfg`` или трассу."""
    record = Artifact(
        id=uuid.uuid4(),
        project_id=project_id,
        model_version_id=model_version_id,
        verification_id=verification_id,
        kind=kind,
        storage_uri=storage_uri,
        sha256=sha256,
        size_bytes=size_bytes,
        created_at=datetime.now().astimezone(),
    )
    session.add(record)
    await session.flush()
    return record


def verification_to_domain(record: Verification) -> DomainVerification:
    """Собрать доменный агрегат из строки прогона."""
    result = VerificationResult(
        status=VerificationStatus(record.status),
        property_id=record.property_id,
        engine=record.engine,
        engine_version=record.engine_version,
        statistics=Statistics.model_validate(record.statistics) if record.statistics else None,
        counterexample=(
            Counterexample.model_validate(record.counterexample) if record.counterexample else None
        ),
        related_requirements=(
            tuple(RelatedRequirement.model_validate(item) for item in record.related_requirements)
            if record.related_requirements
            else None
        ),
        duration_ms=record.duration_ms,
        error_detail=record.error_detail,
        reason_code=record.reason_code,
    )
    explanation = VerificationExplanation(
        business_summary=record.business_summary,
        hypothesis=record.hypothesis,
        question=record.question,
        root_cause=RootCause(record.root_cause) if record.root_cause else None,
    )
    return DomainVerification(result=result, explanation=explanation)
