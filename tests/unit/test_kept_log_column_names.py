# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 939ed206-b823-4a54-860b-030d04640868
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A change log holds a table's columns by their stored names, and the overlay reads them by
those names (REQ-1942).

``kept_mutations.keep`` keeps a version under each column's stored (physical) name, as the
store holds it. A read of the table applies the log over its rows (``env_changes.overlay``): it
reads the log's columns by the same stored names, and gives them under the names the table's
rows are read by, so a column whose stored name is not its SQL name (``FareAmt``, read as
``fare_amt``) is read off the log too.

A log is created with the columns registered at the table's first kept write. A column
registered later is added to the log when the model is loaded again (``_load_kept``) and by the
next kept write, so it is never missing from it."""

# Requirements: REQ-1942

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import duckdb
import pytest
import sqlalchemy as sa

from provisa.compiler.naming import apply_sql_name
from tests.unit import test_governed_relation_source_name as source

_REGISTERED = {"trips": [("id", "integer"), ("FareAmt", "integer"), ("name", "varchar")]}
_LOG = ("s", "trips_log")
# The log as kept_mutations.keep writes it: the table's stored names beside the log's own.
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT, name VARCHAR);
INSERT INTO s.trips VALUES (1, 10, 'x'), (2, 20, 'y');
CREATE TABLE s.trips_log(__seq BIGINT, __op VARCHAR, id INT, "FareAmt" INT, name VARCHAR);
INSERT INTO s.trips_log VALUES (1, 'upsert', 3, 30, 'z'), (2, 'upsert', 1, 11, 'x'),
                               (3, 'delete', 2, NULL, NULL);
"""


def _kept(served):
    """The model with trips' change log kept, ``FareAmt`` served under the SQL name."""

    def wrapped(rule, mask):
        state = served(rule, mask)
        context = state.contexts["analyst"]
        context.physical_to_sql[(1, "FareAmt")] = apply_sql_name("FareAmt")
        context.kept = {1: (_LOG, ["id"])}
        for key, meta in list(context.tables.items()):
            context.tables[key] = dataclasses.replace(meta, source_type="postgresql")
        return state

    return wrapped


@pytest.fixture
def kept_model(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _kept(source._served))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rule", "rows"),
    [
        (
            f"SELECT id, {apply_sql_name('FareAmt')} FROM s.trips ORDER BY id",
            None,
            [(1, 11), (3, 30)],
        ),
        ("SELECT id, name FROM s.trips ORDER BY id", None, [(1, "x"), (3, "z")]),
        (
            f"SELECT id FROM s.trips WHERE {apply_sql_name('FareAmt')} > 20 ORDER BY id",
            None,
            [(3,)],
        ),
        # A row rule names the column by either name (REQ-1676), over the base and the log.
        ("SELECT id FROM s.trips ORDER BY id", '"FareAmt" > 20', [(3,)]),
        ("SELECT id FROM s.trips ORDER BY id", f"{apply_sql_name('FareAmt')} > 20", [(3,)]),
        ("SELECT id FROM s.trips ORDER BY id", f"{apply_sql_name('FareAmt')} > 5", [(1,), (3,)]),
    ],
)
async def test_a_column_stored_under_another_name_is_read_off_the_change_log(
    monkeypatch, kept_model, sql, rule, rows
):
    physical = await source._physical(monkeypatch, sql, rule)
    written = source._written(physical, "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(written).fetchall() == rows, written


def _db(control_plane):
    from provisa.core.database import Database

    return Database(control_plane.engine(), "state", holds="state")


async def _log_columns(conn, schema: str, table_id: int) -> list[str]:
    from provisa.core.env_changes import log_name

    rows = (
        await conn.execute_core(
            sa.text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position"
            ).bindparams(s=schema, t=log_name(table_id))
        )
    ).fetchall()
    return [r[0] for r in rows]


_SCHEMA = "kept_log_names"
_FIRST = [("id", "integer"), ("name", "varchar")]
_LATER = [("id", "integer"), ("FareAmt", "integer"), ("name", "varchar")]


def _ir(columns):
    from provisa.core.ir_types import to_ir

    return [(name, to_ir(dtype)) for name, dtype in columns]


@pytest.mark.asyncio
async def test_a_kept_write_after_a_column_is_registered_keeps_it(control_plane):
    from provisa.core import env_changes

    db = _db(control_plane)
    async with db.acquire() as conn:
        await conn.execute_core(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{_SCHEMA}"'))
        await env_changes.keep(
            conn, _SCHEMA, 7, _ir(_FIRST), env_changes.UPSERT, [{"id": 1, "name": "x"}], by="w"
        )
        kept = await env_changes.keep(
            conn,
            _SCHEMA,
            7,
            _ir(_LATER),
            env_changes.UPSERT,
            [{"id": 2, "FareAmt": 20, "name": "y"}],
            by="w",
        )
        assert kept == 1
        assert "FareAmt" in await _log_columns(conn, _SCHEMA, 7)
    await db.close()


@pytest.mark.asyncio
async def test_a_column_registered_after_the_log_was_created_is_added_when_the_model_loads(
    control_plane, monkeypatch
):
    """``_load_kept`` runs on every model load (``_rebuild_schemas``): each log takes the columns
    the model registers for its table that it does not hold yet."""
    import provisa.api.app as app_mod
    from provisa.api import app_loaders
    from provisa.core import env_changes, environments, request_context
    from provisa.core.schema_org import domains, registered_tables, sources, table_columns

    model = control_plane.org()
    with model.engine.begin() as c:
        c.execute(sa.insert(domains).values(id="sales"))
        c.execute(sa.insert(sources).values(id="pg", type="postgresql"))
        c.execute(
            sa.insert(registered_tables).values(
                id=7, source_id="pg", domain_id="sales", schema_name="s", table_name="trips"
            )
        )
        for name, dtype in _LATER:
            c.execute(
                sa.insert(table_columns).values(
                    table_id=7, column_name=name, data_type=dtype, is_primary_key=name == "id"
                )
            )
    state_db = _db(control_plane)
    async with state_db.acquire() as conn:
        await conn.execute_core(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{_SCHEMA}"'))
        await env_changes.keep(
            conn, _SCHEMA, 7, _ir(_FIRST), env_changes.UPSERT, [{"id": 1, "name": "x"}], by="w"
        )

    runtime = SimpleNamespace(env="dev", kept={}, tenant_db=state_db)
    monkeypatch.setattr(
        app_mod, "state", SimpleNamespace(_active_runtime=lambda: runtime), raising=False
    )
    monkeypatch.setattr(environments, "org_schema", lambda org, env: _SCHEMA)
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org")
    async with model.acquire() as conn:
        await app_loaders._load_kept(conn)
    assert runtime.kept == {7: (("provisa_admin", _SCHEMA, env_changes.log_name(7)), ["id"])}
    async with state_db.acquire() as conn:
        assert await _log_columns(conn, _SCHEMA, 7) == [
            env_changes.SEQ,
            env_changes.OP,
            env_changes.AT,
            env_changes.BY,
            "id",
            "name",
            "FareAmt",
        ]
    await state_db.close()
    await model.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("given", [[1.0, 0.5], "[1.0, 0.5]"])
async def test_a_kept_embedding_is_read_with_a_replicas_rows(control_plane, given):
    """REQ-424: a PostgreSQL replica holds an embedding as REAL[]. A log that held it as JSON could
    not be united with it, so every read of the table after a kept write failed."""
    from provisa.core import env_changes
    from provisa.pgwire.kept_mutations import log_types

    db = _db(control_plane)
    state = SimpleNamespace(federation_engine=SimpleNamespace(dialect="postgres"))
    columns = [
        {"column_name": n, "data_type": t, "native_type": None, "embedding": n == "vec"}
        for n, t in (("id", "integer"), ("vec", "json"))
    ]
    async with db.acquire() as conn:
        await conn.execute_core(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{_SCHEMA}"'))
        await env_changes.keep(
            conn,
            _SCHEMA,
            8,
            log_types(columns, db, state),
            env_changes.UPSERT,
            [{"id": 1, "vec": given}, {"id": 2, "vec": None}],
            by="w",
        )
        rows = await conn.execute_core(
            sa.text(
                "SELECT 0 AS id, CAST(ARRAY[0.25] AS REAL[]) AS vec UNION ALL "
                f'SELECT id, vec FROM "{_SCHEMA}"."{env_changes.log_name(8)}" ORDER BY id'
            )
        )
        assert [tuple(r) for r in rows.fetchall()] == [(0, [0.25]), (1, [1.0, 0.5]), (2, None)]
    await db.close()
