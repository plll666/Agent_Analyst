"""Export and restore referenced objects alongside an operator-created PostgreSQL dump.

Stop API and workers before pg_dump and keep them stopped until export completes.
Restore the dump into a separate database before restoring objects.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select, text

from app.config import get_settings
from app.database.models import Artifact, RequirementImport
from app.database.session import create_engine_and_sessionmaker, session_scope
from app.services.storage import S3ObjectStore, verified_file


def file_digest(path: Path) -> str:
    """Hash files in bounded memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(65536):
            digest.update(block)
    return digest.hexdigest()


async def export_objects(directory: Path, database_dump: Path) -> dict[str, Any]:
    """Create a manifest only after all referenced bytes have been verified."""
    started = datetime.now(UTC)
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    objects = directory / "objects"
    await asyncio.to_thread(objects.mkdir)
    await asyncio.to_thread(shutil.copyfile, database_dump, directory / "database.dump")
    engine, sessions = create_engine_and_sessionmaker()
    entries = []
    try:
        async with session_scope(sessions) as session:
            schema = await session.scalar(text("SELECT version_num FROM alembic_version"))
            for model in (RequirementImport, Artifact):
                rows = list(await session.scalars(select(model)))
                for untyped_row in rows:
                    row = cast(RequirementImport | Artifact, untyped_row)
                    destination = objects / row.sha256
                    if not destination.exists():
                        spool = await asyncio.to_thread(
                            verified_file, row.storage_uri, row.sha256, row.size_bytes
                        )
                        try:
                            with destination.open("xb") as target:
                                await asyncio.to_thread(shutil.copyfileobj, spool, target, 65536)
                        finally:
                            spool.close()
                    entries.append(
                        {
                            "table": model.__tablename__,
                            "id": str(row.id),
                            "uri": row.storage_uri,
                            "sha256": row.sha256,
                            "size_bytes": row.size_bytes,
                            "object_file": f"objects/{row.sha256}",
                        }
                    )
        finished = datetime.now(UTC)
        manifest = {
            "schema_version": 1,
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "duration_seconds": (finished - started).total_seconds(),
            "application_version": os.environ.get("APP_VERSION", "0.1.0"),
            "database_schema": schema,
            "dump_file": "database.dump",
            "dump_sha256": await asyncio.to_thread(file_digest, directory / "database.dump"),
            "file_count": len(entries),
            "unique_objects": len({entry["sha256"] for entry in entries}),
            "objects": entries,
        }
        (directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=True, indent=2), encoding="utf-8"
        )
        return manifest
    finally:
        await engine.dispose()


async def restore_objects(directory: Path, expected_database: str) -> int:
    """Verify backup and restore S3 references only in the explicitly named restore database."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if await asyncio.to_thread(file_digest, directory / "database.dump") != manifest["dump_sha256"]:
        raise ValueError("Database dump checksum mismatch")
    # Validate every object before making changes to the target.
    for entry in manifest["objects"]:
        if not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise ValueError("Invalid object digest in backup manifest")
        path = directory / "objects" / entry["sha256"]
        if (
            path.stat().st_size != entry["size_bytes"]
            or await asyncio.to_thread(file_digest, path) != entry["sha256"]
        ):
            raise ValueError("Backup object checksum mismatch")
    engine, sessions = create_engine_and_sessionmaker()
    try:
        async with session_scope(sessions) as session:
            actual_database = await session.scalar(text("SELECT current_database()"))
            if actual_database != expected_database:
                raise ValueError("Restore target database does not match explicit target")
            schema = await session.scalar(text("SELECT version_num FROM alembic_version"))
            if schema != manifest["database_schema"]:
                raise ValueError("Restore schema does not match backup")
            # Prevent restored queued jobs from automatically issuing paid external calls.
            await session.execute(
                text(
                    "UPDATE verifications SET status='ENGINE_ERROR', execution_status='FAILED', "
                    "reason_code='RESTORED_JOB_BLOCKED', finished_at=now() "
                    "WHERE execution_status IN ('QUEUED','RUNNING','CANCELLING')"
                )
            )
        async with session_scope(sessions) as session:
            store = await asyncio.to_thread(S3ObjectStore, get_settings())
            for model in (RequirementImport, Artifact):
                rows = list(await session.scalars(select(model).with_for_update()))
                indexed = {
                    str(cast(RequirementImport | Artifact, row).id): cast(
                        RequirementImport | Artifact, row
                    )
                    for row in rows
                }
                for entry in manifest["objects"]:
                    if entry["table"] != model.__tablename__:
                        continue
                    row = indexed.get(entry["id"])
                    if (
                        row is None
                        or row.sha256 != entry["sha256"]
                        or row.size_bytes != entry["size_bytes"]
                    ):
                        raise ValueError("Restored database reference does not match backup")
                    data = await asyncio.to_thread(
                        (directory / "objects" / entry["sha256"]).read_bytes
                    )
                    key = f"restored/{model.__tablename__}/{row.id}/{row.sha256}"
                    uri = await asyncio.to_thread(store.put, key, data)
                    await asyncio.to_thread(store.read, uri, row.sha256, row.size_bytes)
                    row.storage_uri = uri
        return len(manifest["objects"])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    export = subparsers.add_parser("export")
    export.add_argument("--directory", type=Path, required=True)
    export.add_argument("--database-dump", type=Path, required=True)
    restore = subparsers.add_parser("restore")
    restore.add_argument("--directory", type=Path, required=True)
    restore.add_argument("--target-database", required=True)
    arguments = parser.parse_args()
    if arguments.command == "export":
        result = asyncio.run(export_objects(arguments.directory, arguments.database_dump))
        print(
            json.dumps(
                {"file_count": result["file_count"], "duration_seconds": result["duration_seconds"]}
            )
        )
    else:
        print(
            json.dumps(
                {
                    "restored_files": asyncio.run(
                        restore_objects(arguments.directory, arguments.target_database)
                    )
                }
            )
        )
