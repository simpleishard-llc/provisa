# Copyright (c) 2026 Kenneth Stott
# Canary: be0afa0a-4b3c-4863-8bea-16bdde3485f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tenth fix (REQ-1366): the lowering reads every name at the ranks governance reads it
(stage2.relation_names), so the table governed and the table the engine reads are one table --
in a statement's FROM, a join, a subquery, and a rule's own reads, raw and compiled. A rule
calling a function that reads its server (query_to_xml and its kin) is refused by name at save
and at run time. A domain rule an action of the domain cannot take is refused when the action
is read."""

# Requirements: REQ-1366, REQ-039, REQ-001, REQ-1679

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import (
    RLSContext,
    RuleCallsServerFunction,
    RuleNameUnanswered,
    read_rule,
    refuse_unresolved_tables,
    server_calls,
)
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_2 import _ORDERS_ROW, _row
from tests.unit.test_row_rule_table_names_review_9 import (
    _HR_PAYMENTS,
    _SALES_PAYMENTS,
    collide,  # noqa: F401
    engine_bound,
)

# --- the lowering reads a name as governance does ---------------------------------------------

#: Statements naming domain sales' ``payments`` by ``sales.payments`` (hr's table's physical
#: schema.table), where governance holds them by table 2's rule.
_READS = {
    "a join": ("SELECT o.id FROM sales.orders AS o JOIN sales.payments AS p ON p.id = o.id"),
    "a subquery": "SELECT id FROM sales.orders WHERE id IN (SELECT id FROM sales.payments)",
    "a derived table": "SELECT d.id FROM (SELECT id FROM sales.payments) AS d",
    "a CTE's body": "WITH p AS (SELECT id FROM sales.payments) SELECT id FROM p",
}

#: Rules on orders reading ``sales.payments``, which governance names as table 2.
_RULE_READS = {
    "an EXISTS": "EXISTS (SELECT 1 FROM sales.payments AS p WHERE p.id = id)",
    "a join in the rule": (
        "id IN (SELECT p.id FROM sales.payments AS p JOIN sales.orders AS o ON o.id = p.id)"
    ),
    "a nested subquery": (
        "id IN (SELECT id FROM sales.orders WHERE id IN (SELECT id FROM sales.payments))"
    ),
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_READS))
async def test_every_read_of_the_domain_name_reads_the_domain_table(
    collide,  # noqa: F811
    path,
    form,
    monkeypatch,
):
    from provisa.security.rights import Capability

    # The join is no relationship of the model: the guard is lifted (REQ-693) for the read.
    role = collide.state.roles["analyst"]
    role["capabilities"] = [*role["capabilities"], Capability.IGNORE_RELATIONSHIPS.value]
    collide.state.rls_contexts["analyst"] = RLSContext({2: read_rule("amount > 100")})
    governed, lowered = await engine_bound(collide, path, _READS[form], monkeypatch)
    assert "> 100" in governed, governed
    assert _SALES_PAYMENTS in lowered, lowered
    assert _HR_PAYMENTS not in lowered, lowered


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_RULE_READS))
async def test_every_rule_read_of_the_domain_name_reads_the_domain_table(
    collide,  # noqa: F811
    path,
    form,
    monkeypatch,
):
    collide.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_RULE_READS[form])})
    _, lowered = await engine_bound(collide, path, "SELECT id FROM sales.orders", monkeypatch)
    assert _SALES_PAYMENTS in lowered, lowered
    assert _HR_PAYMENTS not in lowered, lowered


def _lower(state, sql: str) -> str:
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical

    tree = sqlglot.parse_one(sql, read="postgres")
    return lowered_to_catalog_physical(tree, state.contexts["analyst"]).sql(dialect="postgres")


def test_the_lowering_reads_each_name_as_the_governance_table_map(collide):  # noqa: F811
    """Every name governance's map holds a table of the context under (stage2.context_table_map)
    is lowered to that table's physical name, whatever another table's physical name is."""
    from provisa.compiler.stage2 import context_table_map

    ctx = collide.state.contexts["analyst"]
    physical = {
        meta.table_id: f'"{meta.catalog_name}"."{meta.schema_name}"."{meta.table_name}"'
        for meta in ctx.tables.values()
    }
    for said, table_id in context_table_map(ctx).items():
        ref = ".".join(f'"{part}"' for part in said.split("."))
        lowered = _lower(collide.state, f"SELECT 1 FROM {ref}")
        assert physical[table_id] in lowered, (said, table_id, lowered)


def test_the_other_domain_table_is_read_by_its_own_names(collide):  # noqa: F811
    """hr's table is lowered to its own physical ``sales.payments`` by its domain name and by its
    catalog-physical name: only ``sales.payments`` itself is domain sales' table."""
    ctx = collide.state.contexts["analyst"]
    hr = next(m for m in ctx.tables.values() if m.table_id == 3)
    for said in ('"hr"."payments"', f'"{hr.catalog_name}"."sales"."payments"'):
        lowered = _lower(collide.state, f"SELECT 1 FROM {said}")
        assert _HR_PAYMENTS in lowered, (said, lowered)
    assert _SALES_PAYMENTS in _lower(collide.state, 'SELECT 1 FROM "sales"."payments"')


# --- a rule calling a function that reads its server ------------------------------------------

_SERVER_CALLS = {
    "query_to_xml": (
        "id IN (SELECT CAST(x AS text)::int FROM (SELECT query_to_xml("
        "'select id from hr.payments', true, false, '') AS x) AS q)"
    ),
    "query_to_xml in a comparison": (
        "length(CAST(query_to_xml('select * from hr.payments', true, false, '') AS text)) > 0"
    ),
    "table_to_xml": "CAST(table_to_xml('hr.payments', true, false, '') AS text) <> ''",
    "pg_read_file": "pg_read_file('/etc/passwd') IS NOT NULL",
    "dblink_exec": "dblink_exec('host=x', 'select 1') IS NOT NULL",
    "nextval": "nextval('s') > 0",
}


@pytest.mark.parametrize("form", list(_SERVER_CALLS))
def test_a_server_function_in_a_rule_is_found(form):
    assert server_calls(read_rule(_SERVER_CALLS[form])), form


@pytest.mark.parametrize("form", list(_SERVER_CALLS))
def test_the_validator_refuses_a_server_function_by_name(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    problem = validate_rls_predicate(
        _SERVER_CALLS[form], [_ORDERS_ROW], registry, naming=PLAIN_NAMING
    )
    assert problem is not None and "reads or acts on its server" in problem, problem


@pytest.mark.parametrize("form", list(_SERVER_CALLS))
def test_an_action_rule_calling_a_server_function_is_refused(form):
    from provisa.compiler.rls_validate import validate_action_rls_predicate

    target = {"id": -1, "columns": [{"column_name": "id", "data_type": "integer"}]}
    problem = validate_action_rls_predicate(_SERVER_CALLS[form], target)
    assert problem is not None and "reads or acts on its server" in problem, problem


@pytest.mark.parametrize("form", list(_SERVER_CALLS))
def test_a_server_function_is_refused_wherever_a_rule_enters_a_query(form):
    with pytest.raises(RuleCallsServerFunction, match="reads or acts on its server"):
        refuse_unresolved_tables(read_rule(_SERVER_CALLS[form]))


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_SERVER_CALLS))
async def test_a_server_function_in_a_rule_is_refused_at_run_time(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_SERVER_CALLS[form])})
    with pytest.raises(RuleCallsServerFunction, match="reads or acts on its server"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")


def test_a_scalar_function_of_its_arguments_is_kept():
    from provisa.compiler.rls_validate import validate_rls_predicate

    text = "abs(id) > 0 AND lower(CAST(id AS text)) <> 'x'"
    assert server_calls(read_rule(text)) == []
    registry = [_ORDERS_ROW]
    assert validate_rls_predicate(text, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is None


# --- a domain rule an action cannot take, at run time ----------------------------------------

_NOT_TAKEN = {
    "a column the response lacks": "amount_paid > 0",
    "a table read": "id IN (SELECT id FROM sales.payments)",
}
#: What reading the action under each is refused with: a table read by name, before anything
#: runs (REQ-1366, AN ACTION'S RULE READS ONLY ITS OWN RELATION); a column its rows lack by the
#: engine, which binds the rule to the rows' own relation and so reads no column of another.
_REFUSED_WITH = {
    "a column the response lacks": (duckdb.BinderException, "amount_paid"),
    "a table read": (RuleNameUnanswered, "sales.payments"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_NOT_TAKEN))
async def test_a_domain_rule_an_action_cannot_take_is_refused_when_it_is_read(form):
    """An action added to the domain after its rule was saved, a contract column dropped, or the
    action's own rule deleted: the domain's rule is then taken unchecked at save. Reading the
    action is refused, and no row of it is returned under a rule that was not applied."""
    from tests.unit.test_action_governance import FN, ROWS, _state

    from provisa.api.data.action_governance import govern_action_rows

    st = _state({"analyst": RLSContext({}, domain_rules={"sales": read_rule(_NOT_TAKEN[form])})})
    kind, said = _REFUSED_WITH[form]
    with pytest.raises(kind, match=said):
        await govern_action_rows(ROWS, FN, "analyst", st)
