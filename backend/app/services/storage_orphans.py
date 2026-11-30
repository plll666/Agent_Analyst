"""Read-only orphan report with a minimum 24-hour protection window."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.database.models import Artifact, RequirementImport
from app.database.session import create_engine_and_sessionmaker, session_scope
from app.services.storage import S3ObjectStore


async def report_orphans() -> dict[str, Any]:
    """Report old unreferenced keys; never automatically delete source or run objects."""
    settings = get_settings()
    engine, sessions = create_engine_and_sessionmaker()
    referenced: set[str] = set()
    try:
        async with session_scope(sessions) as session:
            for model in (RequirementImport, Artifact):
                referenced.update(await session.scalars(select(model.storage_uri)))
    finally:
        await engine.dispose()
    store = await asyncio.to_thread(S3ObjectStore, settings)
    cutoff = datetime.now(UTC) - timedelta(hours=24)

    def scan() -> dict[str, Any]:
        candidates = []
        protected_recent = 0
        for page in store.client.get_paginator("list_objects_v2").paginate(Bucket=store.bucket):
            for item in page.get("Contents", []):
                uri = f"s3://{store.bucket}/{item['Key']}"
                if uri in referenced:
                    continue
                if item["LastModified"] >= cutoff:
                    protected_recent += 1
                    continue
                candidates.append(
                    {
                        "uri": uri,
                        "size_bytes": item["Size"],
                        "last_modified": item["LastModified"].isoformat(),
                    }
                )
        return {
            "dry_run": True,
            "protection_hours": 24,
            "protected_recent_objects": protected_recent,
            "candidates": candidates,
        }

    return await asyncio.to_thread(scan)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(report_orphans()), ensure_ascii=True, indent=2))
