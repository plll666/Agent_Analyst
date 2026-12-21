"""Provision separate migration and runtime roles for the application database."""

import asyncio
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

import asyncpg
from sqlalchemy.engine import make_url

_ROLE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def identifier(value: str) -> str:
    """Quote database-owned identifiers without interpolating SQL syntax."""
    return '"' + value.replace('"', '""') + '"'


@dataclass(frozen=True)
class DatabaseRoles:
    runtime: str
    runtime_password: str = field(repr=False)
    migrator: str
    migrator_password: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "DatabaseRoles":
        """Require explicit distinct role credentials outside the runtime process."""
        roles = cls(
            os.environ.get("DATABASE_RUNTIME_USER", "agent_analyst_app"),
            os.environ.get("DATABASE_RUNTIME_PASSWORD", ""),
            os.environ.get("DATABASE_MIGRATION_USER", "agent_analyst_migrator"),
            os.environ.get("DATABASE_MIGRATION_PASSWORD", ""),
        )
        if (
            not _ROLE.fullmatch(roles.runtime)
            or not _ROLE.fullmatch(roles.migrator)
            or roles.runtime == roles.migrator
            or min(len(roles.runtime_password), len(roles.migrator_password)) < 24
            or roles.runtime_password == roles.migrator_password
            or "\x00" in roles.runtime_password + roles.migrator_password
        ):
            raise ValueError("Set distinct database roles and passwords of at least 24 characters")
        return roles


def role_url(admin_url: str, role: str, password: str) -> str:
    """Replace only credentials, preserving the selected database and connection options."""
    return (
        make_url(admin_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )


async def connect(url: str) -> asyncpg.Connection:
    """Use asyncpg without exposing credentials in diagnostics."""
    parsed = make_url(url)
    return await asyncpg.connect(parsed.set(drivername="postgresql").render_as_string(False))


async def configure(admin_url: str, roles: DatabaseRoles) -> None:
    """Apply least privilege atomically within this database, including existing objects."""
    connection = await connect(admin_url)
    try:
        async with connection.transaction():
            current = await connection.fetchval("SELECT current_user")
            database = await connection.fetchval("SELECT current_database()")
            if current in {roles.runtime, roles.migrator}:
                raise ValueError("Bootstrap credentials must be separate from application roles")
            await connection.execute("SET LOCAL standard_conforming_strings = on")
            for role, password in (
                (roles.runtime, roles.runtime_password),
                (roles.migrator, roles.migrator_password),
            ):
                exists = await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role)
                if not exists:
                    await connection.execute(f"CREATE ROLE {identifier(role)}")
                membership = await connection.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r "
                    "ON r.oid=m.member WHERE r.rolname=$1)",
                    role,
                )
                if membership:
                    raise ValueError("Application roles must not inherit or assume other roles")
                literal = "'" + password.replace("'", "''") + "'"
                await connection.execute(
                    f"ALTER ROLE {identifier(role)} WITH LOGIN NOSUPERUSER NOCREATEDB "
                    f"NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {literal}"
                )
            runtime, migrator, db = map(identifier, (roles.runtime, roles.migrator, database))
            owner = await connection.fetchval(
                "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()"
            )
            if owner in {roles.runtime, roles.migrator}:
                raise ValueError("The bootstrap role must retain ownership of the database")
            await connection.execute(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC")
            await connection.execute(f"REVOKE ALL ON DATABASE {db} FROM {runtime}, {migrator}")
            await connection.execute(f"GRANT CONNECT ON DATABASE {db} TO {runtime}, {migrator}")
            await connection.execute(f"REVOKE ALL ON SCHEMA public FROM PUBLIC, {runtime}")
            await connection.execute(f"GRANT USAGE, CREATE ON SCHEMA public TO {migrator}")
            await connection.execute(f"GRANT USAGE ON SCHEMA public TO {runtime}")
            objects = await connection.fetch(
                "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n "
                "ON n.oid=c.relnamespace WHERE n.nspname='public' "
                "AND c.relkind IN ('r','p','v','m','S','f') ORDER BY c.relkind='S'"
            )
            commands = {"v": "VIEW", "m": "MATERIALIZED VIEW", "S": "SEQUENCE"}
            for item in objects:
                kind = commands.get(item["relkind"], "TABLE")
                await connection.execute(
                    f"ALTER {kind} public.{identifier(item['relname'])} OWNER TO {migrator}"
                )
            await connection.execute(
                f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, {runtime}"
            )
            await connection.execute(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {runtime}"
            )
            await connection.execute(
                f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, {runtime}"
            )
            await connection.execute(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {runtime}"
            )
            await connection.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {migrator} IN SCHEMA public "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {runtime}"
            )
            await connection.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {migrator} IN SCHEMA public "
                f"GRANT USAGE, SELECT ON SEQUENCES TO {runtime}"
            )
            await connection.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {migrator} IN SCHEMA public "
                "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
            )
            if await connection.fetchval(
                "SELECT to_regclass('public.alembic_version') IS NOT NULL"
            ):
                await connection.execute(f"REVOKE ALL ON public.alembic_version FROM {runtime}")
                await connection.execute(f"GRANT SELECT ON public.alembic_version TO {runtime}")
    finally:
        await connection.close()


async def verify_runtime(url: str) -> None:
    """Fail if runtime credentials can administer roles, schemas or database objects."""
    connection = await connect(url)
    try:
        privileges = await connection.fetchrow(
            "SELECT r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolreplication, r.rolbypassrls, "
            "has_schema_privilege(current_user,'public','CREATE') AS schema_create, "
            "has_database_privilege(current_user,current_database(),'CREATE') AS database_create, "
            "has_database_privilege(current_user,current_database(),'TEMP') AS temporary, "
            "EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) AS memberships, "
            "EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relowner=r.oid) AS owns_objects "
            "FROM pg_roles r WHERE r.rolname=current_user"
        )
        if privileges is None or any(privileges.values()):
            raise RuntimeError("Runtime database credentials have excessive privileges")
    finally:
        await connection.close()


def main() -> None:
    """Bootstrap roles, migrate as the schema owner, then verify runtime isolation."""
    admin_url = os.environ["DATABASE_ADMIN_URL"]
    roles = DatabaseRoles.from_env()
    asyncio.run(configure(admin_url, roles))
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("POSTGRES_", "DATABASE_"))
    }
    environment["DATABASE_URL"] = role_url(admin_url, roles.migrator, roles.migrator_password)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], env=environment, check=True
    )
    asyncio.run(configure(admin_url, roles))
    asyncio.run(verify_runtime(role_url(admin_url, roles.runtime, roles.runtime_password)))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Database setup failed ({type(error).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
