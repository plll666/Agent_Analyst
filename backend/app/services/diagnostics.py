"""Safe structured correlation fields shared by HTTP, workers and adapters."""

import json
import logging
import traceback
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from types import MappingProxyType
from typing import Any

context: ContextVar[Mapping[str, str]] = ContextVar(
    "diagnostic_context", default=MappingProxyType({})
)
logger = logging.getLogger("app.diagnostics")


def bind(**fields: str | None) -> None:
    """Add identifiers only; callers never pass prompts, file bytes or credentials."""
    context.set(
        {**context.get(), **{key: value for key, value in fields.items() if value is not None}}
    )


def event(name: str, **fields: Any) -> None:
    """Emit bounded operational fields without exception messages or request bodies."""
    logger.info(
        json.dumps({"event": name, **context.get(), **fields}, ensure_ascii=True, sort_keys=True)
    )


def failure(name: str, error: BaseException) -> None:
    """Retain useful stack locations without SQL parameters or provider error bodies."""
    frames = [
        {"module": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
        for frame in traceback.extract_tb(error.__traceback__)
    ]
    logger.error(
        json.dumps(
            {"event": name, **context.get(), "error_type": type(error).__name__, "frames": frames},
            ensure_ascii=True,
            sort_keys=True,
        )
    )
