# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d4e19-6a2c-4f85-b3e1-9c5d28a7f604
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view's or materialized view's SQL is lowered as governance reads a client's (REQ-039): a
left-deep group, ``(a JOIN b ON ..) LEFT JOIN c ON ..``, is a JOIN after a JOIN, its JOINs kept,
and the schema build lowers it without stopping. A form no lowering writes out as it reads -- a
group on the right of a join or under an alias, a JOIN written on a joined item, a PIVOT -- is
refused by name when the view is saved, and nothing of the save is stored."""

# Requirements: REQ-039

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import select

from provisa.api.admin import schema_mutation
from provisa.compiler.sql_gen import CompilationContext
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables
from provisa.api.admin.types import ColumnInput
from tests.unit.table_version import as_read
from tests.unit.test_table_save_atomic import (  # noqa: F401  (the fixtures)
    EVERYTHING,
    _info,
    _input,
    _register,
    _served,
    _stored,
    plane,
)

#: The review's view: zones joined to x, then trips. Main lowered it without ``JOIN s.x``.
_LEFT_DEEP = (
    "SELECT z.id FROM (s.zones z JOIN s.x x ON x.id = z.id) LEFT JOIN s.trips t ON t.id = z.id"
)


def _ids(physical: str) -> list[int]:
    """The ids the lowered view ``physical`` reads on DuckDB over zones 1-3, x 1-2, trips 1."""
    db = duckdb.connect()
    db.execute(
        "CREATE SCHEMA s;"
        "CREATE TABLE s.zones (id INTEGER);"
        "CREATE TABLE s.x (id INTEGER);"
        "CREATE TABLE s.trips (id INTEGER);"
        "INSERT INTO s.zones VALUES (1), (2), (3);"
        "INSERT INTO s.x VALUES (1), (2);"
        "INSERT INTO s.trips VALUES (1);"
    )
    return sorted(row[0] for row in db.execute(physical).fetchall())


def test_a_left_deep_view_lowers_with_its_join_kept():
    """Zone 3 is in no x: the view reads zones 1 and 2. With ``JOIN s.x`` dropped (main) it
    read 1, 2 and 3."""
    from provisa.api.app_rebuild import compile_view_sql_to_physical

    assert _ids(compile_view_sql_to_physical(_LEFT_DEEP, CompilationContext())) == [1, 2]


def test_a_left_deep_materialized_view_lowers_with_its_join_kept():
    from provisa.api.app_rebuild import compile_registry_mvs_to_physical
    from provisa.mv.models import MVDefinition
    from provisa.mv.registry import MVRegistry

    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id="v",
            source_tables=[],
            target_catalog="mat_store",
            target_schema="views",
            sql=_LEFT_DEEP,
        )
    )
    compile_registry_mvs_to_physical(registry, CompilationContext())
    mv = registry.get("v")
    assert mv is not None and mv.sql is not None
    assert _ids(mv.sql) == [1, 2]


def test_the_schema_build_lowers_a_saved_left_deep_view(monkeypatch):
    from provisa.api import app_rebuild

    monkeypatch.setattr(app_rebuild, "_restate_definitions", lambda _state: None)
    state = SimpleNamespace(
        contexts={"r": CompilationContext()},
        view_context=CompilationContext(),
        view_sql_map={"s.v": _LEFT_DEEP},
        bitemporal_view_reads={},
        stored_view_reads=set(),
    )
    app_rebuild.lower_view_sql(state)
    assert _ids(state.view_sql_map["s.v"]) == [1, 2]


#: Each form no lowering writes out as it reads, and the words its refusal names it by.
_REFUSED = {
    "a group on the right of a join": (
        "SELECT a.id FROM s.zones a JOIN (s.x b JOIN s.trips c ON b.id = c.id) ON a.id = b.id",
        "is a parenthesised FROM item",
    ),
    "a group under an alias": (
        "SELECT g.id FROM (s.zones a JOIN s.x b ON a.id = b.id) g",
        "is a parenthesised FROM item",
    ),
    "a join on a joined item": (
        "SELECT a.id FROM s.zones a JOIN s.x b JOIN s.trips c ON b.id = c.id ON a.id = b.id",
        "holds the join 'JOIN s.trips AS c ON b.id = c.id' written on it",
    ),
    "a join on a joined LATERAL": (
        "SELECT a.id FROM s.zones a JOIN LATERAL (SELECT 1 AS k) l"
        " JOIN s.trips c ON c.id = l.k ON TRUE",
        "holds the join 'JOIN s.trips AS c ON c.id = l.k' written on it",
    ),
    "a PIVOT": (
        "SELECT * FROM s.zones PIVOT (SUM(id) FOR name IN ('a', 'b'))",
        "carries a PIVOT or UNPIVOT",
    ),
}


def _view(sql: str) -> dict:
    return {
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": "views",
        "view_sql": sql,
        "columns": [ColumnInput(name="id", data_type="integer", visible_to=["support"])],
    }


async def _view_rows(db) -> list:
    async with db.acquire() as conn:
        return (await conn.execute_core(select(registered_tables.c.id))).fetchall()


@pytest.mark.parametrize("form", list(_REFUSED))
async def test_a_view_of_the_form_is_refused_at_its_registration_and_not_stored(plane, form):  # noqa: F811
    sql, said = _REFUSED[form]
    result = await _register(**_view(sql))
    assert result.success is False
    assert result.message.startswith("[V006] view 'orders': ") and said in result.message, (
        result.message
    )
    assert await _view_rows(plane) == []


@pytest.mark.parametrize("form", list(_REFUSED))
async def test_a_view_of_the_form_is_refused_at_its_update_and_not_stored(plane, form):  # noqa: F811
    assert (await _register(**EVERYTHING)).success
    before = await _stored(plane)
    sql, said = _REFUSED[form]
    changed = _input(**{**EVERYTHING, "view_sql": sql})
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(plane, changed))
    assert result.success is False
    assert result.message.startswith("[V006] view 'orders': ") and said in result.message, (
        result.message
    )
    assert await _stored(plane) == before


async def test_a_left_deep_view_is_registered(plane):  # noqa: F811
    result = await _register(**_view(_LEFT_DEEP))
    assert result.success, result.message
    assert len(await _view_rows(plane)) == 1
