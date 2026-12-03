# Copyright (c) 2026 Kenneth Stott
# Canary: e3dbd82e-e3f6-447e-91b7-7c55abafd27a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A control plane laid out before the library kept one embedding still has
reference_documents.embedding_model and reference_passages.vector, both NOT NULL. schema.sql
drops them (maintainer decision 2026-12-02, REQ-2185 / REQ-2282), so a document and a passage
insert there afterwards. The old vector column is TEXT here: the NOT NULL is what blocks the
insert, and the embedded test server carries no pgvector."""

# Requirements: REQ-2185, REQ-2282

import pytest

from provisa.core import model_change
from provisa.core.database import Database
from provisa.core.db import init_schema
from tests.pg_control_plane import SCHEMA_SQL

_SCHEMA = "org_old_library"


async def _columns(conn, table):
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = $1 AND table_name = $2",
        _SCHEMA,
        table,
    )
    return {r[0] for r in rows}


@pytest.mark.asyncio
async def test_schema_sql_drops_the_retired_library_columns_so_inserts_succeed(control_plane):
    db = Database(control_plane.engine(), name="old_library")
    await init_schema(db, SCHEMA_SQL, org_id="old_library")
    async with db.acquire() as conn:
        await conn.execute(f"SET search_path TO {_SCHEMA}")
        await conn.execute(
            "ALTER TABLE reference_documents ADD COLUMN embedding_model TEXT NOT NULL"
        )
        await conn.execute("ALTER TABLE reference_passages ADD COLUMN vector TEXT NOT NULL")
        with pytest.raises(Exception):
            await conn.execute(
                "INSERT INTO reference_documents "
                "(title, source_kind, source, media_type, content_sha256, status) "
                "VALUES ('T', 'file', 't.pdf', 'application/pdf', 'abc', 'kept')"
            )
    async with db.acquire() as conn:
        await conn.execute(f"SET search_path TO {_SCHEMA}")
        for _ in range(2):  # idempotent
            async with model_change.layout():
                await conn.execute(SCHEMA_SQL)
        assert "embedding_model" not in await _columns(conn, "reference_documents")
        assert "vector" not in await _columns(conn, "reference_passages")
        doc_id = await conn.fetchval(
            "INSERT INTO reference_documents "
            "(title, source_kind, source, media_type, content_sha256, status) "
            "VALUES ('T', 'file', 't.pdf', 'application/pdf', 'abc', 'kept') RETURNING id"
        )
        await conn.execute(
            "INSERT INTO reference_passages (document_id, ordinal, text) VALUES ($1, 0, 'p')",
            doc_id,
        )
        assert await conn.fetchval("SELECT count(*) FROM reference_passages") == 1
