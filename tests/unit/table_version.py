# Copyright (c) 2026 Kenneth Stott
# Canary: 2c8e60d7-5f1b-4a94-b3e7-8d40f6a91c25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a test that saves a table through ``updateTable`` reads first, as an editor does: the
version of the table it changes (REQ-2307)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from provisa.core.repositories.table import table_version
from provisa.core.schema_org import registered_tables


#: What an editor over HTTP reads the version with: the body of an ``/admin/graphql`` request.
VERSIONS_QUERY = "{ tables { sourceId tableName version } }"


def version_in(answer: dict, source_id: str, table_name: str) -> int:
    """The version of ``table_name`` in the answer to ``VERSIONS_QUERY``."""
    [version] = [
        t["version"]
        for t in answer["data"]["tables"]
        if (t["sourceId"], t["tableName"]) == (source_id, table_name)
    ]
    return version


async def as_read(db: Any, input_: Any) -> Any:
    """``input_`` with the version its table is stored at now."""
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(table_version()).where(
                    registered_tables.c.source_id == input_.source_id,
                    registered_tables.c.schema_name == input_.schema_name,
                    registered_tables.c.table_name == input_.table_name,
                )
            )
        ).fetchone()
    assert row is not None, f"{input_.table_name} is not registered"
    input_.version = row.version
    return input_
