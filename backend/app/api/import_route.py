"""Authorize document uploads before multipart parsing and cap their incoming stream."""

import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.types import Message

from app.auth import SESSION_COOKIE, get_current_user
from app.config import get_settings
from app.db import get_session
from app.errors import ApiError
from app.services.access import require_project


class ImportRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Gate only the upload endpoint; ordinary read routes retain their normal handler."""
        handler = super().get_route_handler()
        if "POST" not in (self.methods or set()) or not self.path.endswith("/requirement-imports"):
            return handler

        async def guarded(request: Request) -> Response:
            token = request.cookies.get(SESSION_COOKIE)
            if token is None:
                raise ApiError(401, "UNAUTHENTICATED", "Требуется вход")
            try:
                project_id = uuid.UUID(request.path_params["project_id"])
            except (ValueError, TypeError) as error:
                raise ApiError(
                    422, "VALIDATION_ERROR", "Некорректный идентификатор чата"
                ) from error
            provider = cast(
                Callable[[], AsyncIterator[AsyncSession]],
                request.app.dependency_overrides.get(get_session, get_session),
            )
            async with asynccontextmanager(provider)() as session:
                user = await get_current_user(session, token)
                await require_project(session, project_id, user.id, "write")

            settings = get_settings()
            limit = settings.import_max_file_bytes + settings.import_multipart_overhead_bytes
            length = request.headers.get("content-length")
            if length is not None:
                try:
                    declared = int(length)
                    if declared < 0:
                        raise ValueError
                except ValueError as error:
                    raise ApiError(
                        400, "VALIDATION_ERROR", "Некорректный размер запроса"
                    ) from error
                if declared > limit:
                    raise ApiError(413, "FILE_TOO_LARGE", "Запрос превышает допустимый размер")

            received = 0
            exceeded = False

            async def receive() -> Message:
                nonlocal received, exceeded
                message = await request.receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > limit:
                        exceeded = True
                        raise MultiPartException("Upload exceeds the request size limit")
                return message

            try:
                return await handler(Request(request.scope, receive))
            except (HTTPException, MultiPartException) as error:
                if exceeded:
                    raise ApiError(
                        413, "FILE_TOO_LARGE", "Запрос превышает допустимый размер"
                    ) from error
                raise

        return guarded
