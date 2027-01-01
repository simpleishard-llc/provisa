# Copyright (c) 2026 Kenneth Stott
# Canary: aa322ebd-5ec0-4aed-b285-70626edbfc9b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tables a server builds its schemas from say which columns may not be empty: the DELETE of a
relationship a foreign key gives is refused by name by it (REQ-665, amended 2026-12-29)."""

# Requirements: REQ-665

from __future__ import annotations

from collections import defaultdict

import pytest

from provisa.api.admin.db_queries import fetch_tables

pytestmark = pytest.mark.unit


class _Conn:
    """Answers fetch_tables' statements from one stored table, a column's field only where the
    statement names it."""

    async def fetch(self, sql: str, *args):
        if "FROM table_write_grants" in sql:
            return []
        row = defaultdict(lambda: None)
        if "FROM table_columns" not in sql:
            row.update(id=1, source_id="pg", domain_id="d", schema_name="s", table_name="pets")
            return [row]
        held = {"id": True, "owner_id": False}
        named = " not_null," in sql
        return [
            defaultdict(lambda: None, table_id=1, column_name=c, not_null=v if named else None)
            for c, v in held.items()
        ]


@pytest.mark.asyncio
async def test_each_column_is_fetched_with_whether_it_may_be_empty():
    (table,) = await fetch_tables(_Conn())  # type: ignore[arg-type]
    assert {c["column_name"]: c["not_null"] for c in table["columns"]} == {
        "id": True,
        "owner_id": False,
    }
