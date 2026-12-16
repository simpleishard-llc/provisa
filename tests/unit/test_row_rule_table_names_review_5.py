# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2f8a61-0c4b-4e7a-b9f3-71e6c2a8d405
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fifth review probes (REQ-1366, amended 2026-12-15): a name a domain gives one table is that
table's, never whichever was registered last; the validator accepts exactly what the query path
resolves."""

# Requirements: REQ-039, REQ-1366, REQ-1676

from __future__ import annotations

import pytest

from provisa.compiler.rls import read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_3 import _governance, _row

#: Domain sales' ``ledger``, whose physical name is ``archive.orders``: aliased because domain
#: sales already has a table it calls ``orders`` (1, physical ``sales.orders``).
_LEDGER = _row(2, "orders", "ledger", "sales", "archive")


def test_a_domains_name_for_its_table_is_never_taken_by_another_tables_stored_name():
    """REQ-1366 (A DOMAIN-QUALIFIED NAME IS THE DOMAIN'S TABLE, never whichever was registered
    last): ``sales.orders`` is the name domain sales gives table 1. Table 2's physical table name
    is also ``orders``, but domain sales calls it ``ledger``; ``sales.orders`` stays table 1's in a
    statement and in a rule."""
    import sqlglot
    from sqlglot import exp

    from provisa.compiler.naming import table_id_of

    _tables, gov = _governance(_LEDGER)
    (table,) = sqlglot.parse_one("SELECT id FROM sales.orders", read="postgres").find_all(exp.Table)
    assert table_id_of(table, gov.table_map) == 1, gov.table_map


@pytest.mark.parametrize("said", ["orders", "sales.orders"])
def test_a_rule_can_name_a_table_by_its_domains_name_beside_a_table_stored_under_it(said):
    """REQ-1366: table 1 is named by its domain's name, bare or qualified, in a rule as in a
    statement; it is never left with no name a rule can give it."""
    from sqlglot import exp

    from provisa.compiler.rls import name_tables_as_registered

    _tables, gov = _governance(_LEDGER)
    rule = read_rule(f"id IN (SELECT id FROM {said})")
    problems = name_tables_as_registered(rule, gov.table_map, gov.domain_names)
    assert problems == [], problems
    (named,) = rule.find_all(exp.Table)
    assert gov.table_map[f"{named.db}.{named.name}"] == 1, rule.sql("postgres")


@pytest.mark.parametrize("said", ["orders", "sales.orders", "ledger", "sales.ledger"])
def test_the_validator_accepts_exactly_what_the_query_path_resolves_beside_a_stored_name(said):
    from provisa.compiler.rls import name_tables_as_registered
    from provisa.compiler.rls_validate import validate_rls_predicate

    tables, gov = _governance(_LEDGER)
    rule = f"id IN (SELECT id FROM {said})"
    accepted = (
        validate_rls_predicate(rule, [tables[0]], tables, {"pg": "pg"}, naming=PLAIN_NAMING) is None
    )
    problems = name_tables_as_registered(read_rule(rule), gov.table_map, gov.domain_names)
    assert accepted == (not problems), (said, accepted, problems)


@pytest.fixture
def ledger(two):  # noqa: F811
    """``two`` with table 2 domain sales' ``ledger``: physical ``archive.orders``, aliased because
    domain sales already calls table 1 ``orders``."""
    import dataclasses

    state = two.state
    state.tables[1].update(table_name="orders", alias="ledger", schema_name="archive")
    context = state.contexts["analyst"]
    context.tables["ledger"] = dataclasses.replace(
        context.tables.pop("payments"),
        field_name="ledger",
        type_name="Ledger",
        table_name="orders",
        schema_name="archive",
        display_name="ledger",
    )
    return two


@pytest.mark.asyncio
@_every_path
async def test_a_read_of_a_domains_table_is_held_by_that_tables_rule(ledger, path):
    """REQ-1366: ``SELECT id FROM sales.orders`` reads table 1, domain sales' ``orders``, and is
    held by table 1's row rule: never by the rule of table 2, whose stored name is also
    ``orders``."""
    from provisa.compiler.rls import RLSContext

    ledger.state.rls_contexts["analyst"] = RLSContext(
        {1: read_rule("region = 'east'"), 2: read_rule("id > 0")}
    )
    governed = await _PATHS[path](ledger, "SELECT id FROM sales.orders")
    # Held by table 2's rule instead, table 1's rows come back unfiltered by its own.
    assert "'east'" in governed, governed
