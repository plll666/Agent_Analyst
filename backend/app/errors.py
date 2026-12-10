"""Формат ошибок, общий для всего API."""

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.services.diagnostics import context as diagnostic_context
from app.services.diagnostics import failure

logger = logging.getLogger(__name__)

UNAUTHENTICATED = "UNAUTHENTICATED"
INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
EMAIL_TAKEN = "EMAIL_TAKEN"
NOT_FOUND = "NOT_FOUND"
VALIDATION_ERROR = "VALIDATION_ERROR"
FORBIDDEN = "FORBIDDEN"
METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
INTERNAL_ERROR = "INTERNAL_ERROR"
LLM_UNAVAILABLE = "LLM_UNAVAILABLE"

# Импорт документов (контракт спринта 3, раздел 2.2).
FILE_TOO_LARGE = "FILE_TOO_LARGE"
UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
EMPTY_DOCUMENT = "EMPTY_DOCUMENT"
INVALID_DOCUMENT = "INVALID_DOCUMENT"
UNSUPPORTED_ENCODING = "UNSUPPORTED_ENCODING"
TEXT_TOO_LARGE = "TEXT_TOO_LARGE"

# Отмена прогона (контракт спринта 3, раздел 6).
RUN_ALREADY_FINISHED = "RUN_ALREADY_FINISHED"

HTTP_STATUS_CODES = {
    404: NOT_FOUND,
    405: METHOD_NOT_ALLOWED,
}


class ApiError(Exception):
    """Ошибка с кодом из контракта и телом ``{"detail": {"code", "message"}}``."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        context: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.context = context
        self.headers = headers

    def payload(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if request_id := diagnostic_context.get().get("request_id"):
            detail["request_id"] = request_id
        if self.context is not None:
            detail["context"] = self.context
        return {"detail": detail}


def _envelope(status_code: int, code: str, message: str) -> JSONResponse:
    detail: dict[str, Any] = {"code": code, "message": message}
    if request_id := diagnostic_context.get().get("request_id"):
        detail["request_id"] = request_id
    return JSONResponse(status_code=status_code, content={"detail": detail})


def install_exception_handlers(app: FastAPI) -> None:
    """Свести все ошибки к одному формату ответа."""
    app.add_exception_handler(
        ApiError, lambda _r, exc: JSONResponse(exc.payload(), exc.status_code, headers=exc.headers)
    )

    @app.exception_handler(RequestValidationError)
    async def _on_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'][1:])}: {error['msg']}"
            for error in exc.errors()
        )
        return _envelope(422, VALIDATION_ERROR, problems or "Некорректные данные запроса")

    @app.exception_handler(StarletteHTTPException)
    async def _on_http(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = HTTP_STATUS_CODES.get(exc.status_code, VALIDATION_ERROR)
        return _envelope(exc.status_code, code, str(exc.detail))

    @app.exception_handler(ResponseValidationError)
    async def _on_response_validation(
        _request: Request, exc: ResponseValidationError
    ) -> JSONResponse:
        """Ответ не сошёлся с ``response_model`` — это баг сервера."""
        failure("http.invalid_response", exc)
        return _envelope(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            INTERNAL_ERROR,
            "Внутренняя ошибка сервера: ответ не соответствует контракту",
        )

    @app.exception_handler(Exception)
    async def _on_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        """Конверт держится на любой ошибке."""
        failure("http.unexpected_failure", exc)
        return _envelope(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            INTERNAL_ERROR,
            f"Внутренняя ошибка сервера: {type(exc).__name__}",
        )
