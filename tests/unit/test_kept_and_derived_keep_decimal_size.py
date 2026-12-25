# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9d0cbe09-c83f-46c3-b317-eabc18e92266
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The last two copies to type their columns keep a decimal's declared size as a replica does
(REQ-826, A COPY KEEPS A DECIMAL'S SIZE): a Reversible environment's change log, typed as its
state store lands each column, and a derived node's store table, whose output types come from
its SELECT."""

# Requirements: REQ-826, REQ-970, REQ-1942

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import sqlglot

from provisa.events.lineage import derive_output_schema
from tests.helpers import stand_in_plan

_COLUMNS = [
    {
        "column_name": "id",
        "data_type": "integer",
        "is_primary_key": True,
        "embedding": False,
        "native_type": None,
    },
    {"column_name": "amt", "data_type": "numeric(20,5)", "embedding": False, "native_type": None},
    {"column_name": "rate", "data_type": "numeric", "embedding": False, "native_type": None},
]


async def _kept_types(
    monkeypatch, store_dialect: str, engine_dialect: str, columns=_COLUMNS, row=(1, 2, 3), kept=None
) -> list:
    """The (name, type) columns an UPDATE of a table holding ``_COLUMNS`` is kept in the log by."""
    import provisa.api.app as app
    from provisa.core import env_changes, environments, request_context
    from provisa.executor.result import QueryResult
    from provisa.pgwire import _pipeline
    from provisa.pgwire.kept_mutations import KeptMutation, keep

    typed: list = []

    async def _govern(sql, role_id, *, params=None, parsed, approved=False):
        return stand_in_plan()

    async def _execute(plan, state):
        return QueryResult(rows=[row], column_names=[c["column_name"] for c in columns])

    async def _keep(conn, schema, table_id, types, op, rows, *, by):
        typed.extend(types)
        if kept is not None:
            kept.extend(rows)
        return len(rows)

    async def _rebuild():
        return None

    @asynccontextmanager
    async def _acquire():
        yield object()

    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(app, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(environments, "org_schema", lambda org, env: "org_env")
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")
    state = SimpleNamespace(
        tables=[{"id": 7, "table_name": "orders", "columns": columns}],
        tenant_db=SimpleNamespace(
            acquire=_acquire, capabilities=SimpleNamespace(dialect=store_dialect)
        ),
        federation_engine=SimpleNamespace(dialect=engine_dialect),
        _active_runtime=lambda: SimpleNamespace(kept={7}),
    )
    tree = sqlglot.parse_one(
        "UPDATE sales.orders SET amt = 2, rate = 3 WHERE id = 1", read="postgres"
    )
    await keep(KeptMutation(tree, 7, "writer", None), state)
    return typed


@pytest.mark.asyncio
async def test_a_kept_decimal_keeps_its_declared_size_in_the_change_log(monkeypatch):
    types = dict(await _kept_types(monkeypatch, "postgresql", "duckdb"))
    assert types["amt"] == "numeric(20,5)"


@pytest.mark.asyncio
async def test_the_change_log_is_typed_for_its_state_store_not_the_engine(monkeypatch):
    """A decimal with no size stays exact in a PostgreSQL log, whatever engine reads it: the log
    is a table of the state store, which holds it with none."""
    types = dict(await _kept_types(monkeypatch, "postgresql", "duckdb"))
    assert types == {"id": "integer", "amt": "numeric(20,5)", "rate": "numeric"}


@pytest.mark.asyncio
async def test_a_store_that_holds_no_unsized_decimal_logs_it_as_a_double(monkeypatch):
    """MySQL's bare DECIMAL is DECIMAL(10,0), which would round the value: the log holds a
    decimal with no size as a double there, as a replica landed on that store would."""
    types = dict(await _kept_types(monkeypatch, "mysql", "postgresql"))
    assert types == {"id": "integer", "amt": "numeric(20,5)", "rate": "double"}


_EMBEDDED = [
    {
        "column_name": name,
        "data_type": dtype,
        "native_type": None,
        "is_primary_key": name == "id",
        "embedding": name == "amt",
    }
    for name, dtype in (("id", "integer"), ("amt", "json"), ("rate", "numeric"))
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("engine", "typed", "held"),
    [
        ("postgres", "vector", [1.0, 0.5]),
        ("duckdb", "vector", [1.0, 0.5]),
        ("trino", "text", "[1.0, 0.5]"),
    ],
)
async def test_a_kept_embedding_is_typed_as_the_engines_replica_holds_it(
    monkeypatch, engine, typed, held
):
    """REQ-424: a read unites the log's rows with the replica's, whose embedding is a vector."""
    rows: list = []
    types = await _kept_types(
        monkeypatch, "postgresql", engine, columns=_EMBEDDED, row=(1, [1.0, 0.5], 3), kept=rows
    )
    assert dict(types)["amt"] == typed
    assert rows[0]["amt"] == held


_INPUTS = {"orders": {"id": "bigint", "amt": "numeric(20,5)"}}


def test_a_derived_column_keeps_the_size_its_input_declares():
    assert derive_output_schema("SELECT id, amt FROM orders", _INPUTS) == [
        ("id", "bigint"),
        ("amt", "numeric(20,5)"),
    ]


def test_a_cast_declares_the_size_it_names():
    assert derive_output_schema(
        "SELECT CAST(amt AS numeric(30,2)) AS amt2 FROM orders", _INPUTS
    ) == [("amt2", "numeric(30,2)")]


def test_a_computed_decimal_takes_no_size_it_may_outgrow():
    """SQLGlot gives a sum and a product their input's size; PostgreSQL widens both, so the store
    column declares none."""
    assert derive_output_schema(
        "SELECT id, sum(amt) AS total, max(amt) * 2 AS twice FROM orders GROUP BY id", _INPUTS
    ) == [("id", "bigint"), ("total", "numeric"), ("twice", "numeric")]
