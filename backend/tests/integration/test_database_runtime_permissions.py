"""Exercise the runtime-role boundary against an explicitly configured isolated database."""

import os

import asyncpg
import pytest

from app.services.database_setup import connect, verify_runtime

pytestmark = pytest.mark.integration


def runtime_url() -> str:
    url = os.environ.get("TEST_RUNTIME_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_RUNTIME_DATABASE_URL to an isolated database with restricted roles")
    return url


async def test_runtime_startup_accepts_restricted_credentials() -> None:
    await verify_runtime(runtime_url())


async def test_migration_credentials_are_rejected_for_runtime() -> None:
    url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_MIGRATION_DATABASE_URL for the isolated database")
    with pytest.raises(RuntimeError, match="excessive privileges"):
        await verify_runtime(url)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE public.forbidden_probe(id integer)",
        "CREATE TEMP TABLE forbidden_probe(id integer)",
        "ALTER TABLE users ADD COLUMN forbidden_probe integer",
        "DROP TABLE users",
        "TRUNCATE users CASCADE",
        "SELECT rolpassword FROM pg_authid",
        "SELECT pg_read_file('PG_VERSION',0,16)",
        "UPDATE alembic_version SET version_num='forbidden'",
    ],
)
async def test_runtime_cannot_administer_database(sql: str) -> None:
    connection = await connect(runtime_url())
    transaction = connection.transaction()
    await transaction.start()
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute(sql)
    finally:
        await transaction.rollback()
        await connection.close()
