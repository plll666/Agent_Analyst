"""Idempotent local-to-S3 migration. Local originals are never deleted."""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select

from app.config import get_settings
from app.database.models import Artifact, RequirementImport
from app.database.session import create_engine_and_sessionmaker, session_scope
from app.services.storage import ObjectMissingError, S3ObjectStore, StorageUnavailableError, verify


async def migrate(*, dry_run: bool) -> list[dict[str, Any]]:
    """Upload and verify before atomically replacing each database reference."""
    engine, sessions = create_engine_and_sessionmaker()
    report = []
    try:
        store = None if dry_run else await asyncio.to_thread(S3ObjectStore, get_settings())
        for model in (RequirementImport, Artifact):
            async with session_scope(sessions) as session:
                identifiers = list(await session.scalars(select(model.id)))
            for identifier in identifiers:
                async with session_scope(sessions) as session:
                    row = await session.get(model, identifier, with_for_update=True)
                    row = cast(RequirementImport | Artifact | None, row)
                    if row is None:
                        continue
                    entry = {"kind": model.__tablename__, "id": str(identifier)}
                    report.append(entry)
                    try:
                        if row.storage_uri.startswith("s3://"):
                            if store:
                                await asyncio.to_thread(
                                    store.read, row.storage_uri, row.sha256, row.size_bytes
                                )
                            entry["status"] = "ALREADY_MIGRATED"
                            continue
                        data = await asyncio.to_thread(Path(row.storage_uri).read_bytes)
                        verify(data, row.sha256, row.size_bytes)
                        if dry_run:
                            entry["status"] = "WOULD_MIGRATE"
                            continue
                        assert store is not None
                        suffix = "source" if model is RequirementImport else "artifact"
                        key = (
                            f"projects/{row.project_id}/migrated/{model.__tablename__}/"
                            f"{identifier}/{suffix}"
                        )
                        uri = await asyncio.to_thread(store.put, key, data)
                        await asyncio.to_thread(store.read, uri, row.sha256, row.size_bytes)
                        row.storage_uri = uri
                        entry["status"] = "MIGRATED"
                    except (FileNotFoundError, ObjectMissingError):
                        entry["status"] = "MISSING"
                    except (OSError, StorageUnavailableError):
                        entry["status"] = "FAILED"
        return report
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Perform migration (default: dry-run)")
    arguments = parser.parse_args()
    print(
        json.dumps(asyncio.run(migrate(dry_run=not arguments.apply)), ensure_ascii=True, indent=2)
    )
