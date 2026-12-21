"""Пул arq: HTTP-слой кладёт сюда задачи на проверку."""

import logging
from typing import Any

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from redis.exceptions import RedisError

from app.config import get_settings

logger = logging.getLogger(__name__)

CHECK_BEHAVIOR = "check_behavior"
RUN_ANALYSIS = "run_analysis"

_pool: ArqRedis | None = None


async def open_queue() -> None:
    """Подключиться к брокеру."""
    global _pool
    settings = get_settings()
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    redis_settings.conn_timeout = 1
    redis_settings.conn_retries = 1
    redis_settings.conn_retry_delay = 1
    try:
        _pool = await create_pool(redis_settings)
    except (RedisError, OSError, TimeoutError):
        logger.warning("Redis unavailable; persisted deliveries will be retried")
        _pool = None


async def close_queue() -> None:
    """Закрыть соединение с брокером."""
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None


async def enqueue_check(verification_id: str, **kwargs: Any) -> None:
    """Поставить прогон в очередь по его идентификатору.

    ``job_id`` равен идентификатору прогона: повторная постановка не создаст
    дубль задачи, поэтому потерянный воркером прогон можно перевставить.
    """
    if _pool is None:
        await open_queue()
    if _pool is None:
        raise RuntimeError("очередь не открыта: open_queue() не вызван")
    job = await _pool.enqueue_job(
        CHECK_BEHAVIOR, verification_id, _job_id=verification_id, **kwargs
    )
    if job is not None:
        logger.info("прогон %s поставлен в очередь", verification_id)


async def enqueue_analysis(verification_id: str, **kwargs: Any) -> None:
    """Поставить итерацию агента в очередь по идентификатору прогона.

    ``job_id`` равен идентификатору прогона: повторная постановка не создаст
    дубль задачи, поэтому потерянный воркером прогон можно перевставить.
    """
    if _pool is None:
        await open_queue()
    if _pool is None:
        raise RuntimeError("очередь не открыта: open_queue() не вызван")
    job = await _pool.enqueue_job(RUN_ANALYSIS, verification_id, _job_id=verification_id, **kwargs)
    if job is not None:
        logger.info("итерация агента по прогону %s поставлена в очередь", verification_id)


async def enqueue_proposal(proposal_id: str, *, delivery_seq: int = 0) -> None:
    """Deliver a durable draft generation without colliding with verification job IDs."""
    if _pool is None:
        await open_queue()
    if _pool is None:
        raise RuntimeError("Queue unavailable")
    await _pool.enqueue_job(
        "generate_proposal",
        proposal_id,
        delivery_seq=delivery_seq,
        _job_id=f"fix-proposal:{proposal_id}:{delivery_seq}",
    )
