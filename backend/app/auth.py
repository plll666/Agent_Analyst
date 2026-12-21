import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Cookie, Depends, Response
from jwt import InvalidTokenError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database.models import AuthSession, User
from app.db import get_session
from app.errors import UNAUTHENTICATED, ApiError

SESSION_COOKIE = "session"
MIN_PASSWORD_LENGTH = 8

_hasher = PasswordHasher()

# Хеш настоящего пароля, никогда не выдаваемый за чей-то: им проверяют пароль при
# попытке входа с несуществующим email, чтобы обе ветки занимали одинаковое время.
PASSWORD_DUMMY_HASH = _hasher.hash("пароль-не-существует-ни-у-кого")


def hash_password(password: str) -> str:
    """Argon2id в формате PHC: соль и параметры внутри хеша."""
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Битый хеш считается неверным паролем, а не ошибкой разбора."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


@dataclass(frozen=True, slots=True)
class SessionIdentity:
    user_id: uuid.UUID
    session_id: uuid.UUID


def create_access_token(user_id: uuid.UUID, session_id: uuid.UUID, expires_at: datetime) -> str:
    """Sign the identity of a persisted session using the established JWT implementation."""
    return jwt.encode(
        {"sub": str(user_id), "sid": str(session_id), "iat": datetime.now(UTC), "exp": expires_at},
        get_settings().secret_key,
        algorithm="HS256",
    )


def read_access_token(token: str) -> SessionIdentity | None:
    """Validate claims; legacy tokens without a persisted session are no longer accepted."""
    try:
        payload = jwt.decode(
            token,
            get_settings().secret_key,
            algorithms=["HS256"],
            options={"require": ["sub", "sid", "exp"]},
        )
        return SessionIdentity(uuid.UUID(payload["sub"]), uuid.UUID(payload["sid"]))
    except (InvalidTokenError, KeyError, ValueError, TypeError, AttributeError):
        return None


async def set_session_cookie(
    response: Response, user_id: uuid.UUID, session: AsyncSession
) -> None:
    """Persist a separate login session before returning its HttpOnly cookie."""
    settings = get_settings()
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=settings.access_token_ttl_minutes)
    await session.execute(
        delete(AuthSession).where(AuthSession.user_id == user_id, AuthSession.expires_at <= now)
    )
    record = AuthSession(id=uuid.uuid4(), user_id=user_id, expires_at=expires)
    session.add(record)
    await session.flush()
    response.set_cookie(
        key=SESSION_COOKIE,
        value=create_access_token(user_id, record.id, expires),
        httponly=True,
        samesite="lax",
        path="/",
        secure=settings.cookie_secure,
        max_age=settings.access_token_ttl_minutes * 60,
    )


async def revoke_session(session: AsyncSession, token: str | None) -> None:
    """Revoke only the presented session; missing and expired cookies are harmless."""
    identity = read_access_token(token) if token else None
    if identity is not None:
        await session.execute(
            delete(AuthSession).where(
                AuthSession.id == identity.session_id, AuthSession.user_id == identity.user_id
            )
        )


def clear_session_cookie(response: Response) -> None:
    """Сбросить cookie сессии с теми же атрибутами, что и при выдаче."""
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        secure=get_settings().cookie_secure,
        httponly=True,
        samesite="lax",
    )


async def get_current_user(
    session: Annotated[AsyncSession, Depends(get_session)],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> User:
    """Текущий пользователь по cookie. Без валидного токена — 401."""
    if session_token is None:
        raise ApiError(401, UNAUTHENTICATED, "Требуется вход")
    identity = read_access_token(session_token)
    if identity is None:
        raise ApiError(401, UNAUTHENTICATED, "Сессия истекла или повреждена")
    user = await session.scalar(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == identity.user_id,
            User.is_active.is_(True),
            AuthSession.id == identity.session_id,
            AuthSession.expires_at > datetime.now(UTC),
        )
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise ApiError(401, UNAUTHENTICATED, "Сессия истекла или повреждена")
    return user
