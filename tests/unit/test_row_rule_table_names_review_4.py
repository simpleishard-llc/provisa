# Copyright (c) 2026 Kenneth Stott
# Canary: 9183fe2c-b00d-4f8e-86de-a07b6a92e4e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fourth review probes (REQ-1366, amended 2026-12-15): the same text names the same table in a
rule and in a statement, the domain name winning; a rule that reads a table at another time is
refused by name; an action's rule is named against its own relation, and refused by name."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_3 import _governance, _row

#: Domain finance's ``ledger``, whose physical name is ``public.orders``: ``orders`` is domain
#: sales' bare name for its own table (1), and a suffix of ledger's physical names.
_LEDGER = _row(2, "orders", "ledger", "finance", "public")


@pytest.mark.parametrize("said", ["orders", "ORDERS", "Orders"])
def test_a_domain_bare_name_names_the_same_table_in_a_rule_as_in_a_statement(said):
    """REQ-1366 (NAMES COMPARE THE SAME IN RULES AND STATEMENTS): ``orders`` in a statement is
    domain sales' table; in a rule it is the same table, never a name more than one table has."""
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.rls import name_tables_as_registered

    _tables, gov = _governance(_LEDGER)
    (table,) = sqlglot.parse_one(f"SELECT id FROM {said}", read="postgres").find_all(exp.Table)
    assert table_id_of(table, gov.table_map) == 1

    rule = read_rule(f"id IN (SELECT id FROM {said})")
    problems = name_tables_as_registered(rule, gov.table_map, gov.domain_names)
    assert problems == [], problems
    (named,) = rule.find_all(exp.Table)
    assert (named.db, named.name) == ("sales", "orders")


@pytest.mark.parametrize("said", ["orders", "ORDERS"])
def test_the_validator_accepts_a_domain_bare_name_a_statement_resolves(said):
    from provisa.compiler.rls_validate import validate_rls_predicate

    tables, _gov = _governance(_LEDGER)
    rule = f"id IN (SELECT id FROM {said})"
    assert (
        validate_rls_predicate(rule, [tables[0]], tables, {"pg": "pg"}, naming=PLAIN_NAMING) is None
    )


#: A Snowflake CHANGES clause reads a table's change rows since another time.
_CHANGES = {
    "CHANGES AT": (
        "id IN (SELECT id FROM sales.orders CHANGES (INFORMATION => DEFAULT) AT (OFFSET => -60))"
    ),
    "CHANGES BEFORE": (
        "id IN (SELECT id FROM sales.orders CHANGES (INFORMATION => APPEND_ONLY) "
        "BEFORE (STATEMENT => 'x'))"
    ),
}


@pytest.mark.parametrize("form", list(_CHANGES))
def test_a_changes_clause_is_refused_by_name_never_passed_through(form):
    from provisa.compiler.rls import name_tables_as_registered, refuse_unresolved_tables

    rule = read_rule(_CHANGES[form])
    name_tables_as_registered(rule, {"sales.orders": 1, "orders": 1}, frozenset({"sales.orders"}))
    with pytest.raises(RuleNameUnanswered, match="another time"):
        refuse_unresolved_tables(rule)


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_CHANGES))
async def test_a_rule_reading_a_tables_changes_is_refused_on_every_path(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_CHANGES[form])})
    with pytest.raises(RuleNameUnanswered, match="another time"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")


@pytest.mark.parametrize("form", list(_CHANGES))
def test_the_validator_refuses_a_changes_clause(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    orders = _row(1, "orders", None, "sales", "public")
    refused = validate_rls_predicate(_CHANGES[form], [orders], [orders], naming=PLAIN_NAMING)
    assert refused is not None and "another time" in refused, refused


@pytest.mark.parametrize(
    "rule",
    ["id IN (SELECT id FROM {rel})", 'id IN (SELECT id FROM "{rel}" WHERE amount > 0)'],
)
def test_an_actions_rule_reading_its_own_relation_never_fails_unnamed(rule):
    """REQ-1366 (AN ACTION'S RULE READS ONLY ITS OWN RELATION): an action's rule is named against
    the action's own relation at the one point it enters the query. Whatever that answer is, it
    is the rule's, by name: never a KeyError from governance's own bookkeeping."""
    from provisa.api.data.action_governance import relation_name, synthetic_table_id
    from provisa.compiler.stage2 import GovernanceContext, govern

    rel, tid = relation_name("refund"), synthetic_table_id("refund")
    gov = GovernanceContext(role_id="analyst")
    gov.table_map[rel] = tid
    gov.all_columns[tid] = [("id", "integer"), ("amount", "integer")]
    gov.rls_rules[tid] = read_rule(rule.format(rel=rel))
    read = exp.select(exp.column("id", quoted=True)).from_(exp.table_(rel, quoted=True))
    try:
        govern(read, gov)
    except RuleNameUnanswered:
        pass  # refused by name: the rule's own answer
