# Copyright (c) 2026 Kenneth Stott
# Canary: 4c8e2f71-9a3d-4b56-8e1c-7d20b9f6a513
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table an administrator's rule reads is the registered one (REQ-039). A row rule, a write
grant's rows and a U or D rule are named against the model when they are read, never in the scope
of the statement they stand in, so a name the caller gives a CTE or a temporary table is never the
rule's table. A name no registered table has, or more than one has, is refused when the rule is
saved and, for a rule already saved, refuses the read by name."""

# Requirements: REQ-039, REQ-041, REQ-1676, REQ-2074, REQ-2188

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
from graphql import parse
from sqlglot import exp

from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.rls import RLSContext, read_rule
from provisa.compiler.sql_validator import GovernanceRefused
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_filter_names import (
    _OWN_PAYMENTS,
    _SHADOWED,
    _cypher_write,
    _graphql_write,
    _payments_of_hr,
    _rows,
)
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two, viewed  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.write_governance import grants_over

_PAID = "id IN (SELECT id FROM payments WHERE amount > 5)"
_QUALIFIED = "id IN (SELECT payments.id FROM payments WHERE payments.amount > 5)"
#: The form the Hasura importer wrote: an aliased EXISTS over the bare name.
_EXISTS = "EXISTS (SELECT 1 FROM payments AS _r1 WHERE _r1.id = orders.id AND _r1.amount > 5)"

_SHADOWS = {
    **_SHADOWED,
    "a CTE in upper case": f"WITH PAYMENTS {_OWN_PAYMENTS} SELECT id FROM sales.orders",
    "a nested CTE": (
        f"SELECT id FROM sales.orders WHERE id IN "
        f"(WITH payments {_OWN_PAYMENTS} SELECT id FROM sales.orders)"
    ),
}


def _ruled(p, rule: str) -> None:
    p.state.rls_contexts["analyst"] = RLSContext({1: read_rule(rule)})


def _reads_only_the_registered_table(sql: str) -> None:
    """Every ``payments`` the governed statement reads as a table is ``sales.payments``."""
    tree = sqlglot.parse_one(sql, read="postgres")
    read = [t for t in tree.find_all(exp.Table) if t.name.lower() == "payments"]
    assert read, sql
    for table in read:
        assert table.db == "sales", sql


# --- a row rule, on a read -----------------------------------------------------------------------


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("rule", [_PAID, _QUALIFIED, _EXISTS])
@pytest.mark.parametrize("shadow", list(_SHADOWS))
async def test_a_name_the_statement_defines_is_not_the_rules_table(two, path, shadow, rule):  # noqa: F811
    _ruled(two, rule)
    assert _rows(await _PATHS[path](two, _SHADOWS[shadow])) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("rule", [_PAID, _QUALIFIED, _EXISTS])
async def test_a_temporary_table_is_not_the_rules_table(two, path, rule, monkeypatch):  # noqa: F811
    from provisa.compiler import temp_tables

    _ruled(two, rule)
    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"payments", "PAYMENTS"}))
    governed = await _PATHS[path](two, "SELECT id FROM sales.orders")
    _reads_only_the_registered_table(governed)
    assert _rows(governed) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [_PAID, _EXISTS])
async def test_a_graphql_read_under_a_temporary_table_reads_the_rules_table(
    two,  # noqa: F811
    rule,
    monkeypatch,
):
    from provisa.compiler import temp_tables
    from provisa.compiler.sql_gen import compile_query

    _ruled(two, rule)
    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"payments"}))
    # The pipeline fixture serves sales.orders under its domain-prefixed root field.
    (compiled,) = compile_query(parse("{ sa__orders { id } }"), two.state.contexts["analyst"])
    plan = await two.mod._govern_and_route_compiled(
        compiled.pipeline_statement(),
        "analyst",
        state=two.state,
        cache_hint=NO_CACHE_HINT,
        compiled=compiled,
        sdl_joins=True,
    )
    _reads_only_the_registered_table(plan.sql)


@pytest.mark.asyncio
@_every_path
async def test_a_saved_rule_on_a_name_two_tables_have_refuses_the_read_by_name(two, path):  # noqa: F811
    from provisa.compiler.rls import RuleTableUnresolved

    _payments_of_hr(two)
    _ruled(two, _PAID)
    with pytest.raises(RuleTableUnresolved, match="'payments', a name more than one"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")
    _ruled(two, _PAID.replace("payments", "sales.payments"))
    assert _rows(await _PATHS[path](two, _SHADOWS["a CTE"])) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("name", ["ledger", "hr.payments"])
async def test_a_saved_rule_on_a_name_no_table_has_refuses_the_read_by_name(two, path, name):  # noqa: F811
    from provisa.compiler.rls import RuleTableUnresolved

    _ruled(two, f"id IN (SELECT id FROM {name})")
    own = "WITH ledger AS (SELECT 2 AS id) SELECT id FROM sales.orders"
    with pytest.raises(RuleTableUnresolved, match=f"'{name}', which is no registered table"):
        await _PATHS[path](two, own)


@pytest.mark.asyncio
@_every_path
async def test_a_rule_on_another_table_is_still_read(two, path):  # noqa: F811
    """A rule that cannot be named refuses only the reads it is put into."""
    two.state.rls_contexts["analyst"] = RLSContext({2: read_rule("id IN (SELECT id FROM ledger)")})
    assert _rows(await _PATHS[path](two, "SELECT id FROM sales.orders")) == [1, 2, 3]


# --- a write grant's rows and a U or D rule --------------------------------------------------------


_WRITES = {
    "delete": (
        "DELETE FROM sales.orders WHERE id > 0",
        "mutation { deleteOrders(where: {id: {gt: 0}}) { affected_rows } }",
        "MATCH (n:Orders) WHERE n.id > 0 DELETE n",
    ),
    "update": (
        "UPDATE sales.orders SET note = 'x' WHERE id > 0",
        'mutation { updateOrders(set: {note: "x"}, where: {id: {gt: 0}}) { affected_rows } }',
        "MATCH (n:Orders) WHERE n.id > 0 SET n.note = 'x'",
    ),
}


@pytest.fixture(params=["grant rows", "U or D rule"])
def writer(two, request):  # noqa: F811
    """``sales.orders`` the analyst may update and delete, each write narrowed to the paid orders
    by its grant's rows or by the role's U and D rules."""
    state = two.state
    table = state.tables[0]
    grants = grants_over("analyst", ["id", "region", "note"])
    if request.param == "grant rows":
        for operation in ("update", "delete"):
            grants[operation]["rows"] = _PAID
    else:
        state.rls_contexts["analyst"] = RLSContext(
            {}, write_rules={"update": {1: _PAID}, "delete": {1: _PAID}}
        )
    table["write_grants"] = list(grants.values())
    table.update(write_ops=["insert", "update", "delete"], write_returns_rows=True)
    table["write_refused_forms"] = []
    state.contexts["analyst"].pk_columns[1] = ["id"]
    state._active_runtime = lambda: SimpleNamespace(mutation_handling="none", kept={})
    role = state.roles["analyst"]
    role["capabilities"] = [*(role.get("capabilities") or []), "write"]
    return two


async def _raw(p, sql):
    return (await p.mod._govern_and_route(sql, "analyst")).sql


async def _compiled(p, sql):
    plan = await p.mod._govern_and_route_compiled(
        entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    return plan.sql


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["raw", "compiled"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_a_writes_cte_is_not_its_rules_table(writer, path, op):
    sql = f"WITH payments {_OWN_PAYMENTS} {_WRITES[op][0]}"
    governed = await {"raw": _raw, "compiled": _compiled}[path](writer, sql)
    _reads_only_the_registered_table(governed)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["raw", "compiled", "graphql", "cypher"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_a_temporary_table_is_not_a_writes_rules_table(writer, surface, op, monkeypatch):
    from provisa.compiler import temp_tables

    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"payments"}))
    sql, graphql, cypher = _WRITES[op]
    if surface == "raw":
        governed = await _raw(writer, sql)
    elif surface == "compiled":
        governed = await _compiled(writer, sql)
    elif surface == "graphql":
        governed = (await _graphql_write(writer, sql, graphql, cypher)).sql
    else:
        writer.execute = lambda run: monkeypatch.setattr(writer.mod, "_execute_plan", run)
        governed = (await _cypher_write(writer, sql, graphql, cypher)).sql
    _reads_only_the_registered_table(governed)


# --- the resolver, alone ----------------------------------------------------------------------------


def _table_map() -> dict[str, int]:
    return {"sales.orders": 1, "sales.payments": 2, "pg.public.payments": 2, "public.payments": 2}


#: The names of :func:`_table_map` a domain gives its table.
_DOMAIN_NAMES = frozenset({"sales.orders", "sales.payments"})


@pytest.mark.parametrize(
    "rule",
    [
        "id IN (SELECT id FROM payments)",
        "id IN (SELECT id FROM PAYMENTS)",
        'id IN (SELECT id FROM "payments")',
        "id IN (SELECT id FROM pg.public.payments)",
        "EXISTS (SELECT 1 FROM payments p WHERE p.id = id)",
    ],
)
def test_every_name_a_table_is_registered_under_reads_its_domain_name(rule):
    from provisa.compiler.rls import name_tables_as_registered

    parsed = read_rule(rule)
    assert name_tables_as_registered(parsed, _table_map(), _DOMAIN_NAMES) == []
    (table,) = parsed.find_all(exp.Table)
    assert (table.db, table.name) == ("sales", "payments")


def test_the_rules_own_cte_stays_the_rules():
    from provisa.compiler.rls import name_tables_as_registered

    parsed = read_rule(
        "id IN (WITH payments AS (SELECT id FROM payments WHERE amount > 5) "
        "SELECT id FROM payments)"
    )
    assert name_tables_as_registered(parsed, _table_map(), _DOMAIN_NAMES) == []
    db = [t.db for t in parsed.find_all(exp.Table)]
    assert sorted(db) == ["", "sales"]


def test_a_member_flag_and_a_grants_holder_are_named_too():
    """A meta-role's member filters and a holder's grant are the administrator's rules too."""
    from provisa.compiler.rls import MemberReads
    from provisa.compiler.stage2 import GovernanceContext, _name_rule_tables

    gov = GovernanceContext()
    gov.table_map = _table_map()
    gov.member_reads = {1: MemberReads(flags=(_PAID,), columns={})}
    gov.write_grants = {
        1: {"delete": {"role": "m", "rows": None, "check": None, "holders": [{"rows": _PAID}]}}
    }
    _name_rule_tables(gov)
    (flag,) = gov.member_reads[1].flags
    (holder,) = gov.write_grants[1]["delete"]["holders"]
    for rule in (flag, holder["rows"]):
        assert '"sales"."payments"' in rule.sql(dialect="postgres")


# --- when the rule is saved -------------------------------------------------------------------------


def _row(table_id: int, name: str, domain: str, columns: tuple[str, ...]) -> dict:
    return {
        "id": table_id,
        "table_name": name,
        "domain_id": domain,
        "columns": [{"column_name": c, "data_type": "integer"} for c in columns],
    }


def test_a_rule_on_a_name_two_tables_have_is_refused_when_saved():
    from provisa.compiler.rls_validate import validate_rls_predicate

    orders = _row(1, "orders", "sales", ("id",))
    registry = [orders, _row(2, "payments", "sales", ("id",)), _row(7, "payments", "hr", ("id",))]
    problem = validate_rls_predicate(
        "id IN (SELECT id FROM payments)", [orders], registry, naming=PLAIN_NAMING
    )
    assert problem is not None and "'payments'" in problem and "more than one" in problem
    held = validate_rls_predicate(
        "id IN (SELECT id FROM sales.payments)", [orders], registry, naming=PLAIN_NAMING
    )
    assert held is None


# --- a rule an importer writes ----------------------------------------------------------------------


def test_the_hasura_importer_writes_the_related_tables_domain():
    from provisa.import_shared.filters import Hop, bool_expr_to_sql

    def relations(_table: str, name: str) -> Hop | None:
        return Hop("orders", [("order_id", "id")], "store") if name == "order" else None

    rule = bool_expr_to_sql(
        {"order": {"customer_id": {"_eq": "X-Hasura-User-Id"}}},
        table="order_items",
        row="order_items",  # REQ-263: the row's side of the join is qualified by its table's name
        relations=relations,
    )
    (table,) = read_rule(rule).find_all(exp.Table)
    assert (table.db, table.name) == ("store", "orders"), rule


def test_the_hasura_migration_demo_names_every_rules_table_by_its_domain():
    import pathlib

    import yaml

    config = yaml.safe_load(
        pathlib.Path("demo/named/hasuramigration/config.yaml").read_text(encoding="utf-8")
    )
    rules = [r["filter"] for r in config["rls_rules"]]
    assert rules
    for rule in rules:
        for table in read_rule(rule).find_all(exp.Table):
            assert table.db, rule


# --- a view's body ----------------------------------------------------------------------------------


@pytest.mark.asyncio
@_every_path
async def test_a_view_body_naming_a_table_bare_reads_the_registered_table(
    viewed,  # noqa: F811
    path,
    monkeypatch,
):
    from provisa.api.app_rebuild import compile_view_sql_to_physical
    from provisa.compiler import temp_tables

    p = viewed("plain")
    body = compile_view_sql_to_physical("SELECT id FROM orders", p.state.contexts["analyst"])
    p.state.view_sql_map = {"sales.v": body}
    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"orders"}))
    governed = await _PATHS[path](p, "SELECT id FROM sales.v")
    tree = sqlglot.parse_one(governed, read="postgres")
    read = [t for t in tree.find_all(exp.Table) if t.name.lower() == "orders"]
    assert read and all(t.db for t in read), governed
    with pytest.raises(GovernanceRefused, match="V006"):
        await _PATHS[path](p, "WITH orders AS (SELECT 2 AS id) SELECT id FROM sales.v")
