import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from app.api import (
    analysis,
    artifacts,
    auth,
    diagnostics,
    members,
    process_graph,
    profile,
    projects,
    property_results,
    requirement_imports,
)
from app.db import dispose_engine, open_database
from app.errors import ApiError, install_exception_handlers
from app.queue import close_queue, open_queue
from app.services.diagnostics import bind, event, failure
from app.services.diagnostics import context as diagnostic_context

API_PREFIX = "/api"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Поднять пул БД и брокер, оба закрыть при остановке процесса."""
    logging.getLogger("instructor").setLevel(logging.CRITICAL)
    open_database()
    await open_queue()
    yield
    await close_queue()
    await dispose_engine()


app = FastAPI(
    title="Agent Analyst API",
    version="0.1.0",
    description="Трек agent analyst: интерпретация требований и объяснение контрпримера.",
    docs_url=f"{API_PREFIX}/docs",
    openapi_url=f"{API_PREFIX}/openapi.json",
    lifespan=lifespan,
)


@app.middleware("http")
async def correlate(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Give each HTTP request a safe correlation ID, including unexpected failures."""
    request_id = str(uuid.uuid4())
    marker = diagnostic_context.set({"request_id": request_id})
    parts = request.url.path.split("/")
    for resource, field in (
        ("projects", "project_id"),
        ("verifications", "verification_id"),
        ("analyses", "verification_id"),
    ):
        if resource in parts:
            index = parts.index(resource) + 1
            if index < len(parts):
                with suppress(ValueError):
                    bind(**{field: str(uuid.UUID(parts[index]))})
    try:
        try:
            response = await call_next(request)
        except Exception as error:
            failure("http.failed", error)
            response = JSONResponse(
                ApiError(500, "INTERNAL_ERROR", "Внутренняя ошибка сервера").payload(),
                status_code=500,
            )
        response.headers["X-Request-ID"] = request_id
        event("http.finished", method=request.method, status_code=response.status_code)
        return response
    finally:
        diagnostic_context.reset(marker)


install_exception_handlers(app)

for router in (
    diagnostics.router,
    process_graph.router,
    property_results.router,
    artifacts.router,
    members.router,
    auth.router,
    projects.router,
    requirement_imports.router,
    analysis.router,
    profile.router,
):
    app.include_router(router, prefix=API_PREFIX)


@app.get("/health", tags=["service"])
async def health() -> dict[str, str]:
    """Проверка живости: отвечает — значит процесс поднялся и uvicorn слушает."""
    return {"status": "ok"}
