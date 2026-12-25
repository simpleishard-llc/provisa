# Copyright (c) 2026 Kenneth Stott
# Canary: b0d3c5a7-6e42-4f19-9a78-c1f25e8d7b64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the approval hook's filter reads is the model's, and a write in steps is asked for once
(REQ-203). A table a subquery of the filter names is the registered one, whatever the statement or
its session calls by that name. A code table's update or delete reads its keys under the filter the
write was given, on every surface. A view is told with its columns in any letter case."""

# Requirements: REQ-203, REQ-2100

from __future__ import annotations

import copy
import dataclasses
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from graphql import parse

from provisa.auth.approval_hook import ApprovalResponse
from provisa.compiler.directives import NO_CACHE_HINT
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.sql_text import entry_statement
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _PATHS,
    _Hook,
    _every_path,
    _install,
    two,
    viewed,
)
from tests.unit.test_cypher_mutations import _label_map, _node
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.write_governance import grants_over

_PAID = "id IN (SELECT id FROM payments WHERE amount > 5)"
_QUALIFIED = "id IN (SELECT payments.id FROM payments WHERE payments.amount > 5)"


def _rows(sql: str, *, schema: str = "sales") -> list[int]:
    """The ids ``sql`` answers over orders 1, 2 and 3, of which order 1 alone is paid above 5.
    ``schema``: what the tables are stored under; ``main`` is SQLite's own database."""
    with sqlite3.connect(":memory:") as db:
        if schema != "main":
            db.execute(f"ATTACH ':memory:' AS {schema}")
        db.execute(f"CREATE TABLE {schema}.orders (id, region, note)")
        db.execute(f"CREATE TABLE {schema}.payments (id, amount)")
        db.executemany(
            f"INSERT INTO {schema}.orders VALUES (?, 'east', 'n')",  # noqa: S608
            [(1,), (2,), (3,)],
        )
        db.execute(f"INSERT INTO {schema}.payments VALUES (1, 10), (2, 1)")  # noqa: S608
        return sorted(r[0] for r in db.execute(sql))


_OWN_PAYMENTS = "AS (SELECT 2 AS id, 100 AS amount UNION ALL SELECT 3, 100)"
_SHADOWED = {
    "nothing": "SELECT id FROM sales.orders",
    "a CTE": f"WITH payments {_OWN_PAYMENTS} SELECT id FROM sales.orders",
    "a CTE in other letters": f"WITH PAYMENTS {_OWN_PAYMENTS} SELECT id FROM sales.orders",
    "a quoted CTE": f'WITH "Payments" {_OWN_PAYMENTS} SELECT id FROM sales.orders',
    "a CTE of a subquery": (
        f"SELECT id FROM (WITH payments {_OWN_PAYMENTS} SELECT id FROM sales.orders) AS x"
    ),
    "a recursive CTE": (
        "WITH RECURSIVE payments AS (SELECT 2 AS id, 100 AS amount UNION ALL "
        "SELECT id + 1, amount FROM payments WHERE id < 3) SELECT id FROM sales.orders"
    ),
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("predicate", [_PAID, _QUALIFIED])
@pytest.mark.parametrize("shadow", list(_SHADOWED))
async def test_a_name_the_statement_defines_is_not_the_filters_table(
    two,  # noqa: F811
    path,
    shadow,
    predicate,  # noqa: F811
):
    _install(two.state, _Hook(additional_filter=predicate), (1,))
    assert _rows(await _PATHS[path](two, _SHADOWED[shadow])) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("predicate", [_PAID, _QUALIFIED])
async def test_a_temporary_table_is_not_the_filters_table(
    two,  # noqa: F811
    path,
    predicate,
    monkeypatch,  # noqa: F811
):
    from provisa.compiler import temp_tables

    _install(two.state, _Hook(additional_filter=predicate), (1,))
    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"payments"}))
    governed = await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert '"sales"."payments"' in governed and _rows(governed) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("shadow", list(_SHADOWED))
@pytest.mark.parametrize(
    "predicate", [_PAID, "id IN (SELECT id FROM sales.payments WHERE amount > 5)"]
)
async def test_a_source_with_no_schemas_reads_the_filters_table(
    two,  # noqa: F811
    path,
    shadow,
    predicate,  # noqa: F811
):
    """SQLite's statements name no schema, where a CTE would be read for the table."""
    from provisa.transpiler.sqlite_direct import FileDeclared
    from provisa.transpiler.router import Route, RouteDecision

    async def _to_sqlite(exec_sql, *_args, **_named):
        decision = RouteDecision(
            route=Route.DIRECT,
            source_id="pg",
            dialect="sqlite",
            reason="t",
            declared=FileDeclared({}, 0),  # REQ-1660: read, of no types
        )
        return exec_sql, decision, False, {"pg"}, (), {}

    two.mod._optimize_and_route.side_effect = _to_sqlite
    two.state.source_types = {**two.state.source_types, "pg": "sqlite"}
    _install(two.state, _Hook(additional_filter=predicate), (1,))
    assert _rows(await _PATHS[path](two, _SHADOWED[shadow]), schema="main") == [1]


_OF_THE_FILTER = {
    "its own CTE": "id IN (WITH p AS (SELECT id FROM payments WHERE amount > 5) SELECT p.id FROM p)",
    "its own CTE, named as the table": (
        "id IN (WITH payments AS (SELECT id FROM payments WHERE amount > 5) "
        "SELECT payments.id FROM payments)"
    ),
    "an alias": "id IN (SELECT p.id FROM payments AS p WHERE p.amount > 5)",
    "a subquery in its subquery": (
        "id IN (SELECT id FROM orders WHERE id IN (SELECT id FROM payments WHERE amount > 5))"
    ),
    "a column qualified by the domain": (
        "id IN (SELECT sales.payments.id FROM sales.payments WHERE sales.payments.amount > 5)"
    ),
    "the table in other letters": "id IN (SELECT id FROM Payments WHERE amount > 5)",
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("case", list(_OF_THE_FILTER))
async def test_a_filters_subquery_reads_what_it_says(two, path, case):  # noqa: F811
    _install(two.state, _Hook(additional_filter=_OF_THE_FILTER[case]), (1,))
    assert _rows(await _PATHS[path](two, _SHADOWED["a CTE"])) == [1]


@pytest.mark.asyncio
@_every_path
async def test_a_column_in_other_letters_inside_the_filters_subquery_is_refused_by_name(two, path):  # noqa: F811
    """REQ-263: a bare name inside a rule's subquery is read as written, so ``ID`` is no stored
    column of ``payments``; an engine that binds names in any letter case (DuckDB) would read it of
    ``payments`` and PostgreSQL looks past it to the row, so the filter is refused, naming the
    column to write."""
    _install(
        two.state, _Hook(additional_filter="id IN (SELECT ID FROM Payments WHERE AMOUNT > 5)"), (1,)
    )
    with pytest.raises(
        two.mod.ApprovalDenied, match=r"'ID' inside a subquery .* Write Payments\.\"id\""
    ):
        await _PATHS[path](two, _SHADOWED["a CTE"])


def _payments_of_hr(p) -> None:
    """``hr.payments`` beside ``sales.payments``."""
    state = p.state
    other = copy.deepcopy(state.tables[1])
    other.update(id=7, domain_id="hr", schema_name="hr")
    state.tables.append(other)
    context = state.contexts["analyst"]
    context.tables["hr__payments"] = dataclasses.replace(
        context.tables["payments"],
        table_id=7,
        domain_id="hr",
        schema_name="hr",
        field_name="hr__payments",
    )


@pytest.mark.asyncio
@_every_path
async def test_a_name_two_tables_have_is_refused_and_the_qualified_one_is_not(two, path):  # noqa: F811
    _payments_of_hr(two)
    _install(two.state, _Hook(additional_filter=_PAID), (1,))
    with pytest.raises(two.mod.ApprovalDenied, match="'payments', a name more than one"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")
    qualified = _PAID.replace("payments", "sales.payments")
    _install(two.state, _Hook(additional_filter=qualified), (1,))
    assert _rows(await _PATHS[path](two, _SHADOWED["a CTE"])) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("name", ["ledger", "hr.payments", "pg_class"])
async def test_a_name_no_table_is_registered_under_is_refused(two, path, name):  # noqa: F811
    _install(two.state, _Hook(additional_filter=f"id IN (SELECT id FROM {name})"), (1,))
    own = "WITH ledger AS (SELECT 2 AS id) SELECT id FROM sales.orders"
    with pytest.raises(two.mod.ApprovalDenied, match=f"'{name}', which is no registered table"):
        await _PATHS[path](two, own)


def test_a_class_named_as_its_table_leaves_the_bare_name_the_tables():
    """REQ-2163: a Class is named only under the ontology schema."""
    from provisa.compiler.approval_filter import filter_rules
    from provisa.compiler.ontology_classes import class_table_id
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = {"sales.orders": 1, "sales.payments": 2, "ontology.payments": class_table_id(9)}
    gov.all_columns = {1: [("id", "integer")], 2: [("id", "integer"), ("amount", "integer")]}
    rule = filter_rules(_PAID, gov, covered={1}, read={1})[1]
    assert '"sales"."payments"' in rule.sql(dialect="postgres")


def test_a_kept_tables_rows_are_under_a_name_the_statement_does_not_use():
    """A table answered from its kept rows is read from a CTE the pipeline adds."""
    from provisa.cache.values_cte import InlineRows, with_values_ctes
    from tests.sql_text import statement_tree

    tree = statement_tree(
        "SELECT id FROM (WITH _hot_payments AS (SELECT 2 AS id) SELECT id FROM sales.payments) AS x"
    )
    kept = InlineRows(rows=[{"id": 1}], column_names=["id"], column_types={"id": "integer"})
    written = with_values_ctes(tree, {"payments": kept}).sql(dialect="sqlite")
    with sqlite3.connect(":memory:") as db:
        assert db.execute(written).fetchall() == [(1,)]


# --- a code table's update and delete ------------------------------------------------------------


class _OnWrites(_Hook):
    """Adds its filter to a mutation alone."""

    async def evaluate(self, request):
        self.asked.append(request)
        added = "region = 'east'" if request.operation == "mutation" else None
        return ApprovalResponse(True, "", added)


async def _raw_write(p, sql, _graphql, _cypher):
    return await p.mod._govern_and_route(sql, "analyst")


async def _compiled_write(p, sql, _graphql, _cypher):
    return await p.mod._govern_and_route_compiled(
        entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


async def _graphql_write(p, _sql, graphql, _cypher):
    from provisa.api.data.mutations import _planned_write
    from provisa.compiler.mutation_gen import compile_mutation

    context = p.state.contexts["analyst"]
    (mutation,) = compile_mutation(parse(graphql), context, {"pg": "postgresql"})
    return await _planned_write(mutation, "analyst", p.state)


async def _cypher_write(p, _sql, _graphql, cypher):
    from provisa.api.rest.graph_write import governed_statement
    from provisa.cypher.write_translator import WriteTranslator, parse_cypher_write, written

    meta = p.state.contexts["analyst"].tables["orders"]
    columns = {name: name for name in ("id", "region", "note")}
    node = _node(
        "Orders",
        table_id=1,
        schema=meta.schema_name,
        table="orders",
        catalog=meta.catalog_name,
        props=columns,
    )
    label_map = _label_map(node)
    plans = []

    async def _planned(plan, _state):
        plans.append(plan)
        return SimpleNamespace(column_names=[], rows=[], rowcount=1)

    async def _write(statement, bound):
        done = await governed_statement(statement, bound, "analyst", p.state, label_map)
        return done.column_names, done.rows, done.rowcount

    p.execute(_planned)
    translator = WriteTranslator(label_map)
    await written(parse_cypher_write(cypher), translator, {}, AsyncMock(), _write)
    (plan,) = plans
    return plan


_WRITERS = {
    "raw": _raw_write,
    "compiled": _compiled_write,
    "graphql": _graphql_write,
    "cypher": _cypher_write,
}
_CODE_WRITES = {
    "delete": (
        "DELETE FROM sales.orders WHERE id = 1",
        "mutation { deleteOrders(where: {id: {eq: 1}}) { affected_rows } }",
        "MATCH (n:Orders) WHERE n.id = 1 DELETE n",
    ),
    "update": (
        "UPDATE sales.orders SET note = 'x' WHERE id = 1",
        'mutation { updateOrders(set: {note: "x"}, where: {id: {eq: 1}}) { affected_rows } }',
        "MATCH (n:Orders) WHERE n.id = 1 SET n.note = 'x'",
    ),
}


@pytest.fixture
def code_orders(two, monkeypatch):  # noqa: F811
    """``sales.orders`` a code table the analyst may write, its command's binding stood in."""
    from provisa.codesource import writes
    from provisa.codesource.mutations import key_select

    state = two.state
    table = state.tables[0]
    table["write_grants"] = list(grants_over("analyst", ["id", "region", "note"]).values())
    table.update(write_ops=["insert", "update", "delete"], write_returns_rows=True)
    table["write_refused_forms"] = []
    state._active_runtime = lambda: SimpleNamespace(mutation_handling="none", kept={})
    role = state.roles["analyst"]
    role["capabilities"] = [*(role.get("capabilities") or []), "write"]
    monkeypatch.setattr(writes, "is_code_table", lambda _state, table_id: table_id == 1)

    async def _bound(_state, _table_id, tree, _params):
        read, columns = key_select(tree, ["id"])
        return SimpleNamespace(read=read, columns=columns, table=table, rows=None)

    monkeypatch.setattr(writes, "plan", _bound)
    two.execute = lambda run: monkeypatch.setattr(two.mod, "_execute_plan", run)
    return two


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", list(_WRITERS))
@pytest.mark.parametrize("op", list(_CODE_WRITES))
async def test_a_code_table_write_reads_its_keys_under_the_writes_filter(code_orders, surface, op):
    hook = _install(code_orders.state, _OnWrites(), (1,))
    plan = await _WRITERS[surface](code_orders, *_CODE_WRITES[op])
    _write, keys = plan.code_write
    assert "'east'" in keys.sql, keys.sql
    assert "LIMIT" not in keys.sql, keys.sql  # every row the write names, not a page of them
    assert [asked.operation for asked in hook.asked] == ["mutation"]


# --- a view named in other letters ----------------------------------------------------------------


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("kind", ["plain", "stored", "bitemporal", "home copy"])
@pytest.mark.parametrize("name", ["sales.v", "SALES.V", "Sales.v", "v", "V"])
async def test_the_hook_is_told_a_views_columns_in_any_letter_case(viewed, path, kind, name):  # noqa: F811
    p = viewed(kind)
    hook = _install(p.state, _Hook(approved=False))
    with pytest.raises(p.mod.ApprovalDenied):
        await _PATHS[path](p, f"SELECT id FROM {name}")
    (asked,) = hook.asked
    assert (asked.tables, asked.columns) == (["1", "3"], ["id"])


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("kind", ["stored", "bitemporal", "home copy"])
async def test_a_view_in_other_letters_is_read_by_the_columns_it_qualifies(viewed, path, kind):  # noqa: F811
    p = viewed(kind)
    hook = _install(p.state, _Hook(approved=False))
    for sql in ("SELECT V.id FROM SALES.V", "SELECT V.ID FROM SALES.V WHERE V.Id = 1"):
        with pytest.raises(p.mod.ApprovalDenied):
            await _PATHS[path](p, sql)
    assert [asked.columns for asked in hook.asked] == [["id"], ["id"]]


@pytest.mark.parametrize("name", ["v", "V"])
def test_a_temporary_table_is_not_taken_for_the_view_of_its_name(name, monkeypatch):
    """REQ-615: the session's own table is read ahead of the model's."""
    from provisa.compiler import temp_tables
    from provisa.pgwire._pipeline import _name_views_as_registered
    from tests.sql_text import statement_tree

    gov = SimpleNamespace(table_map={"sales.v": 3})
    views = {"sales.v": "SELECT 1 AS id"}
    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"v"}))
    assert not _name_views_as_registered(statement_tree(f"SELECT id FROM {name}"), views, gov)
    qualified = statement_tree("SELECT id FROM SALES.V")
    assert _name_views_as_registered(qualified, views, gov)
    assert '"sales"."v"' in qualified.sql(dialect="postgres")
