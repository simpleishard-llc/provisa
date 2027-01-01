# Copyright (c) 2026 Kenneth Stott
# Canary: 9b1f4c7a-3e58-4d26-a7c0-51d8e6f2b934
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view's definition names its tables as the model does, whoever reads it.

A name in a definition is the registered table it is built from, in a FROM or given to a command,
in any letter case, whatever the session of its reader holds. The reader's own statement is read
in its session, as ever (REQ-615)."""

# Requirements: REQ-039, REQ-203, REQ-615, REQ-1163, REQ-1921, REQ-2131, REQ-2249

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import temp_tables
from provisa.core.view_builds import view_build_id
from provisa.mv.view_inputs import InputUnresolved
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _PATHS,
    _Hook,
    _install,
    _no_rebuild,
    commanded,
    pipeline,
    two,
    viewed,
)

_every_path = pytest.mark.parametrize("path", list(_PATHS))


@pytest.fixture(params=[False, True], ids=["no temporary table", "a temporary table"])
def session(request):
    """The reader's session, with and without a temporary table ``orders`` of its own."""
    held = temp_tables.TempSession()
    if request.param:
        held.tables["orders"] = temp_tables.TempTable("orders", [("id", "integer")])
    token = temp_tables.bind(held)
    yield held
    temp_tables.unbind(token)


_BODIES = {
    "command": "SELECT r.id FROM rank_orders('orders') AS r",
    "command, qualified": "SELECT r.id FROM rank_orders('sales.orders') AS r",
    "command, upper case": "SELECT r.id FROM rank_orders('SALES.ORDERS') AS r",
    "from": "SELECT id FROM orders",
    "from, qualified": "SELECT id FROM sales.orders",
    "from, upper case": "SELECT id FROM SALES.ORDERS",
    "from, its columns qualified": "SELECT sales.orders.id FROM sales.orders",
    "from a subquery": "SELECT id FROM (SELECT id FROM ORDERS) AS s",
}
_every_body = pytest.mark.parametrize("body", list(_BODIES))


def _define(p, body: str) -> None:
    """Define the stored view ``sales.v`` as ``body``, its stored rows built from it."""
    mv = p.state.mv_registry.get(view_build_id("sales", "v"))
    mv.sql = mv.semantic_sql = body
    mv.built = mv.definition


def _from_another_region(monkeypatch, p) -> None:
    stored = p.state.mv_registry.get(view_build_id("sales", "v")).stored_table()
    monkeypatch.setattr(
        "provisa.mv.view_read._home_copy", lambda view, _s: stored if view == "sales.v" else None
    )


@pytest.mark.asyncio
@_every_path
@_every_body
@pytest.mark.parametrize("kept", ["here", "in another region"])
@pytest.mark.parametrize("view, tables", [("v", ["1", "3"]), ("w", ["1", "3", "4"])])
async def test_the_hook_is_told_the_tables_a_definition_names(
    commanded,  # noqa: F811
    monkeypatch,
    session,
    path,
    body,
    kept,
    view,
    tables,  # noqa: F811
):
    p = commanded("orders")
    _define(p, _BODIES[body])
    if kept == "in another region":
        _from_another_region(monkeypatch, p)
    hook = _install(p.state, _Hook(approved=False))
    with pytest.raises(p.mod.ApprovalDenied, match="said so"):
        await _PATHS[path](p, f"SELECT id FROM sales.{view}")
    assert [asked.tables for asked in hook.asked] == [tables]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("body", [b for b in _BODIES if b.startswith("from")])
async def test_the_hook_is_told_the_tables_a_bitemporal_definition_names(
    viewed,  # noqa: F811
    session,
    path,
    body,  # noqa: F811
):
    p = viewed("bitemporal")
    _define(p, _BODIES[body])
    hook = _install(p.state, _Hook(approved=False))
    with pytest.raises(p.mod.ApprovalDenied, match="said so"):
        await _PATHS[path](p, "SELECT id FROM sales.v")
    assert [asked.tables for asked in hook.asked] == [["1", "3"]]


@pytest.mark.asyncio
@_every_path
@_every_body
@pytest.mark.parametrize("view", ["v", "w"])
async def test_a_row_rule_holds_on_the_table_a_definition_names(
    commanded,  # noqa: F811
    monkeypatch,
    session,
    path,
    body,
    view,  # noqa: F811
):
    """The rule reads a column the stored rows do not hold, so the read is refused."""
    from provisa.compiler.rls import RLSContext

    p = commanded("orders")
    _define(p, _BODIES[body])
    rule = sqlglot.parse_one("region = 'east'")
    p.state.rls_contexts["analyst"] = RLSContext(rules={1: rule})
    p.state.relationships = []

    async def _none_kept(*_a):
        return frozenset()

    monkeypatch.setattr("provisa.mv.transform_view_rules.stored_rule_inputs", _none_kept)
    with pytest.raises(PermissionError, match=r"V003.*(cannot filter view|stored without input)"):
        await _PATHS[path](p, f"SELECT id FROM sales.{view}")


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("body", ["SELECT note AS id FROM orders", "SELECT note AS id FROM ORDERS"])
async def test_a_column_the_reader_is_not_served_is_judged_in_a_definition(
    commanded,  # noqa: F811
    session,
    path,
    body,  # noqa: F811
):
    p = commanded("orders")
    _define(p, body)
    (note,) = [c for c in p.state.tables[0]["columns"] if c["column_name"] == "note"]
    note["visible_to"] = []
    with pytest.raises(PermissionError, match="V003"):
        await _PATHS[path](p, "SELECT id FROM sales.v")


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "body", ["SELECT id FROM gone", "SELECT r.id FROM rank_orders('gone') AS r"]
)
@pytest.mark.parametrize("beside", ["", "WITH gone AS (SELECT 1 AS id) "])
@pytest.mark.parametrize("view", ["v", "w"])
async def test_a_name_the_model_has_not_is_no_other_relation(
    commanded,  # noqa: F811
    session,
    path,
    body,
    beside,
    view,
):
    """Not the reader's temporary table, nor a CTE of its statement."""
    p = commanded("orders")
    _define(p, body)
    if session.tables:
        session.tables["gone"] = temp_tables.TempTable("gone", [("id", "integer")])
    with pytest.raises(PermissionError, match="V006.*'gone'"):
        await _PATHS[path](p, f"{beside}SELECT id FROM sales.{view}")


@pytest.mark.asyncio
@_every_path
async def test_the_readers_own_name_is_its_sessions(two, path):  # noqa: F811
    """A bare name in the statement itself is the temporary table; a qualified one the model's."""
    held = temp_tables.TempSession()
    held.tables["orders"] = temp_tables.TempTable("orders", [("id", "integer")])
    token = temp_tables.bind(held)
    hook = _install(two.state, _Hook(approved=False), (1, 2))
    try:
        with pytest.raises(two.mod.ApprovalDenied):
            await _PATHS[path](two, "SELECT id FROM orders UNION ALL SELECT id FROM sales.payments")
        with pytest.raises(two.mod.ApprovalDenied):
            await _PATHS[path](two, "SELECT id FROM sales.orders")
    finally:
        temp_tables.unbind(token)
    assert [asked.tables for asked in hook.asked] == [["2"], ["1"]]


# --- the definition itself ------------------------------------------------------------------------


def _model(*tables: tuple[int, str, str, str]):
    """A model of ``(id, source, schema, table)``, each in domain sales."""
    from provisa.compiler.sql_gen import CompilationContext, TableMeta

    ctx = CompilationContext()
    ctx.tables = {
        f"{schema}_{name}": TableMeta(
            table_id=table_id,
            field_name=f"{schema}_{name}",
            type_name=f"{schema}_{name}".title(),
            source_id=source,
            catalog_name=source,
            schema_name=schema,
            table_name=name,
            domain_id="sales",
        )
        for table_id, source, schema, name in tables
    }
    return ctx


_RANK = {"rank_it": {"name": "rank_it", "arguments": [{"name": "t", "arg_kind": "table_ref"}]}}


def _named(sql: str, ctx) -> str:
    from provisa.mv.view_inputs import model_definition

    return model_definition("sales.v", sql, ctx, _RANK)


@pytest.mark.parametrize(
    "sql, named",
    [
        ("SELECT id FROM Orders", 'SELECT id FROM "pg"."public"."orders" AS Orders'),
        ("SELECT o.id FROM orders AS o", 'SELECT o.id FROM "pg"."public"."orders" AS o'),
        (
            "SELECT * FROM Rank_it('ORDERS') AS r",
            'SELECT * FROM Rank_it(\'"pg"."public"."orders"\') AS r',
        ),
        (
            "WITH orders AS (SELECT 1 AS id) SELECT id FROM orders",
            "WITH orders AS (SELECT 1 AS id) SELECT id FROM orders",
        ),
        ("SELECT id FROM gone", "SELECT id FROM gone"),
        ("SELECT * FROM rank_it('gone') AS r", "SELECT * FROM rank_it('gone') AS r"),
    ],
)
def test_a_definition_names_the_models_tables(session, sql, named):
    assert _named(sql, _model((1, "pg", "public", "orders"))) == named


def test_a_definition_names_a_table_by_its_alias():
    ctx = _model((1, "pg", "public", "orders_v2"))
    meta = ctx.tables["public_orders_v2"]
    ctx.tables["public_orders_v2"] = dataclasses.replace(meta, display_name="orders")
    assert _named("SELECT id FROM orders", ctx).startswith(
        'SELECT id FROM "pg"."public"."orders_v2"'
    )


@pytest.mark.parametrize("sql", ["SELECT id FROM orders", "SELECT * FROM rank_it('orders') AS r"])
def test_a_name_two_tables_have_is_refused(session, sql):
    ctx = _model((1, "pg", "east", "orders"), (2, "pg", "west", "orders"))
    with pytest.raises(InputUnresolved, match="more than one table"):
        _named(sql, ctx)


def test_one_such_view_refuses_no_other_statement(session):
    from provisa.mv.view_read import _definitions

    mv = SimpleNamespace(
        view="sales.v",
        semantic_sql="SELECT id FROM orders",
        bitemporal=None,
        read_sources=frozenset({"pg"}),
    )
    state = SimpleNamespace(
        federation_engine=SimpleNamespace(dialect="duckdb"),
        stored_view_reads={"sales.v"},
        mv_registry=SimpleNamespace(get=lambda _id: mv),
        view_context=_model((1, "pg", "east", "orders"), (2, "pg", "west", "orders")),
    )
    definitions = _definitions({"sales.v": "SELECT 1", "sales.u": "SELECT 2"}, state)
    assert definitions["sales.u"] == "SELECT 2"
    with pytest.raises(InputUnresolved, match="sales.v"):
        definitions["sales.v"]


def test_a_model_is_lowered_in_no_session(session):
    from provisa.api.app_rebuild import compile_view_sql_to_physical, lower_mv_to_physical
    from provisa.mv.models import MVDefinition

    ctx = _model((1, "pg", "public", "orders"))
    assert '"pg"."public"."orders"' in compile_view_sql_to_physical("SELECT id FROM orders", ctx)
    mv = MVDefinition(
        id="view-sales.v",
        source_tables=[],
        target_catalog="store",
        target_schema="store",
        target_table="mv_v",
        sql="SELECT id FROM orders",
    )
    lower_mv_to_physical(mv, ctx)
    assert mv.tree.find(exp.Table).catalog == "pg"


@pytest.mark.asyncio
@pytest.mark.parametrize("build", ["view_build_sql", "view_shape_sql", "view_build_rows"])
async def test_a_view_is_built_in_no_session(session, monkeypatch, build):
    from provisa.mv import governed_build

    held: list = []

    async def _plan(*_a, **_k):
        held.append(temp_tables.current())
        raise LookupError("planned")

    monkeypatch.setattr(governed_build, "require_built_here", lambda _mv: None)
    monkeypatch.setattr(governed_build, "_governed_plan", _plan)
    with pytest.raises(LookupError, match="planned"):
        await getattr(governed_build, build)(SimpleNamespace(id="view-sales.v"), None)
    assert held == [None]
    assert temp_tables.current() is session
