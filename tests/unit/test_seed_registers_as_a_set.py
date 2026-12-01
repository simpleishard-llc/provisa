# Copyright (c) 2026 Kenneth Stott
# Canary: 3946e281-ce55-4d4c-bda4-74a06f208603
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the boot's built-in tables are registered as a set, in a fixed number of statements.

Written a row at a time, the meta domain's few hundred views and their thousands of columns were an
UPDATE, a SAVEPOINT and an INSERT each: 42 s of a demo template's cold boot on cloud, with every
template booting at once after a reset. The set is now read once and written with one statement
per kind of change, whatever its size, and a second pass over what it wrote changes nothing.
"""

# Requirements: REQ-2006

from __future__ import annotations

import pytest
from sqlalchemy import event, insert, select

from provisa.api.startup_seed import _register_seeded_tables, _SeededColumn, _SeededTable

#: The statements one registration may take: two reads of the tables, one of the columns, and
#: one write for each kind of change (tables inserted, updated; columns removed, inserted, filled).
_STATEMENTS_A_PASS = 8


def _table(name: str, columns: int, domain: str = "meta") -> _SeededTable:
    return _SeededTable(
        domain_id=domain,
        table_name=name,
        description=f"the {name} table",
        visible_to=("Viewer",),
        columns=tuple(
            _SeededColumn(f"c{i}", "text", i == 0, f"column {i}") for i in range(columns)
        ),
    )


def _statements(conn):
    seen = {"n": 0}

    def _count(_c, _cursor, _statement, _params, _context, _executemany):
        seen["n"] += 1

    event.listen(conn._sc.engine, "before_cursor_execute", _count)
    return seen, lambda: event.remove(conn._sc.engine, "before_cursor_execute", _count)


@pytest.mark.asyncio
async def test_a_set_is_written_in_a_fixed_number_of_statements(control_plane):
    from provisa.core.schema_org import sources, table_columns

    tables = [_table(f"t{i}", 20) for i in range(50)]
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="provisa-admin", type="postgresql"))
        seen, stop = _statements(conn)
        try:
            await _register_seeded_tables(conn, "provisa-admin", "s", tables, prune_columns=True)
        finally:
            stop()
        written = (await conn.execute_core(select(table_columns.c.id))).all()
    assert len(written) == 50 * 20
    # psycopg's executemany sends a pipelined batch; SQLAlchemy reports it as one statement.
    assert seen["n"] <= _STATEMENTS_A_PASS, f"{seen['n']} statements for 50 tables of 20 columns"


@pytest.mark.asyncio
async def test_a_second_pass_converges_what_changed_and_nothing_else(control_plane):
    from provisa.core.schema_org import registered_tables, sources, table_columns

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="provisa-admin", type="postgresql"))
        await _register_seeded_tables(
            conn, "provisa-admin", "s", [_table("t", 3)], prune_columns=True
        )
        ids_before = dict(
            (await conn.execute_core(select(table_columns.c.column_name, table_columns.c.id))).all()
        )
        # The table moved domain, lost its last column and gained another.
        moved = _SeededTable(
            domain_id="ops",
            table_name="t",
            description="the t table",
            visible_to=("Viewer",),
            columns=(*_table("t", 2).columns, _SeededColumn("d", "text", False, "column d")),
        )
        await _register_seeded_tables(conn, "provisa-admin", "s", [moved], prune_columns=True)
        domain = (await conn.execute_core(select(registered_tables.c.domain_id))).scalars().all()
        ids_after = dict(
            (await conn.execute_core(select(table_columns.c.column_name, table_columns.c.id))).all()
        )
    assert domain == ["ops"]
    assert set(ids_after) == {"c0", "c1", "d"}
    # A kept column is the same row: its grants and edits stay with it.
    assert ids_after["c0"] == ids_before["c0"] and ids_after["c1"] == ids_before["c1"]


@pytest.mark.asyncio
async def test_without_pruning_a_column_no_longer_declared_is_kept(control_plane):
    from provisa.core.schema_org import sources, table_columns

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="provisa-otel", type="postgresql"))
        await _register_seeded_tables(
            conn, "provisa-otel", "signals", [_table("t", 3, "ops")], prune_columns=False
        )
        await _register_seeded_tables(
            conn, "provisa-otel", "signals", [_table("t", 1, "ops")], prune_columns=False
        )
        names = (await conn.execute_core(select(table_columns.c.column_name))).scalars().all()
    assert sorted(names) == ["c0", "c1", "c2"]
