# Copyright (c) 2026 Kenneth Stott
# Canary: b581d6d2-b912-4ae3-827c-0e8009846a34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What Register Table offers of a MongoDB source on an engine that holds no attach of it (REQ-1730):
its database as the one schema (every database, for a source that names none, as its loader reads
the table's schema then), its collections as tables, and a collection's columns as its documents
suggest them, nested fields flattened with their path. An engine that attaches the source lists it
through its own catalog."""

from __future__ import annotations

import asyncio
from typing import Any

# Documents read to suggest a collection's columns.
SAMPLE_DOCUMENTS = 20

# The server's own databases, and the collection Trino's connector keeps its table definitions in
# (mongodb.source.generate_catalog_properties): neither holds the user's documents.
_SERVER_DATABASES = frozenset({"admin", "config", "local"})
_TRINO_DEFINITIONS = "_schema"


async def _read(state: Any, source_id: str, read: Any) -> Any:
    """``read`` of the source and its connection, in a thread; None for an unregistered id. The
    connection's secrets are resolved in the vault of the request's org (REQ-1695)."""
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.federation.registry_view import registered_sources
    from provisa.mongodb.fetch import MongoConnection

    source = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if source is None:
        return None
    async with bound_to_request_org():
        return await asyncio.to_thread(lambda: read(source, MongoConnection.from_source(source)))


async def schemas(state: Any, source_id: str) -> list[str] | None:
    def read(source: Any, conn: Any) -> list[str]:
        from provisa.core.secrets import resolve_secrets

        if source.database:
            return [resolve_secrets(source.database)]
        with conn.client() as client:
            return sorted(set(client.list_database_names()) - _SERVER_DATABASES)

    return await _read(state, source_id, read)


async def collections(state: Any, source_id: str, database: str) -> list[str] | None:
    def read(source: Any, conn: Any) -> list[str]:
        with conn.client() as client:
            names = client[database].list_collection_names()
        return sorted(n for n in names if n != _TRINO_DEFINITIONS and not n.startswith("system."))

    return await _read(state, source_id, read)


async def columns(state: Any, source_id: str, database: str, collection: str) -> list[Any] | None:
    """The suggested columns of ``collection`` (``pipeline_rows.OutputColumn``)."""
    from provisa.mongodb.pipeline_rows import infer_columns

    def read(source: Any, conn: Any) -> list[Any]:
        with conn.client() as client:
            return infer_columns(list(client[database][collection].find().limit(SAMPLE_DOCUMENTS)))

    return await _read(state, source_id, read)
