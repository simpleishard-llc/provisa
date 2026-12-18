# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e91d4-6a2c-4f85-9d10-c4e8a2b5f763
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Third review probes (REQ-1366, amended 2026-12-15): a row rule names only registered tables and
literal VALUES lists, checked where it enters a query; the save-time validator accepts exactly the
names the query path resolves."""

# Requirements: REQ-039, REQ-1366, REQ-1676

from __future__ import annotations

import copy
import dataclasses

import pytest

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_ORDERS_ALONE = "SELECT id FROM sales.orders"

#: A FROM item sqlglot holds as an exp.Table whose name is no identifier: it names no registered
#: table, so the rule is refused by name, as the save-time validator refuses it.
_NO_NAME = {
    "four-part name": "id IN (SELECT id FROM x.pg.hr.salaries)",
    "positional parameter": "id IN (SELECT id FROM $1)",
    "placeholder": "id IN (SELECT id FROM ?)",
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_NO_NAME))
async def test_a_rules_from_item_that_is_no_name_is_refused_by_name(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_NO_NAME[form])})
    with pytest.raises(RuleNameUnanswered):
        await _PATHS[path](two, _ORDERS_ALONE)


@pytest.mark.parametrize("form", list(_NO_NAME))
def test_the_validator_and_the_query_path_agree_on_a_from_item_that_is_no_name(form):
    from provisa.compiler.rls import name_tables_as_registered, refuse_unresolved_tables
    from provisa.compiler.rls_validate import validate_rls_predicate

    orders = _row(1, "orders", None, "sales", "public")
    assert (
        validate_rls_predicate(_NO_NAME[form], [orders], [orders], naming=PLAIN_NAMING) is not None
    )
    rule = read_rule(_NO_NAME[form])
    name_tables_as_registered(rule, {"sales.orders": 1, "public.orders": 1}, frozenset())
    with pytest.raises(RuleNameUnanswered):
        refuse_unresolved_tables(rule)


def _row(table_id: int, name: str, alias: str | None, domain: str, schema: str) -> dict:
    columns = [
        {"column_name": c, "data_type": "integer", "visible_to": ["analyst"]}
        for c in ("id", "amount")
    ]
    return {
        "id": table_id,
        "source_id": "pg",
        "schema_name": schema,
        "table_name": name,
        "alias": alias,
        "domain_id": domain,
        "columns": columns,
    }


def _governance(payments: dict):
    """Governance's table map and domain names for ``sales.orders`` beside ``payments``, as
    build_governance_context makes them from the model."""
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context
    from tests.unit.test_governed_sql_engine_internals import _ORDERS

    orders = copy.deepcopy(_ORDERS)
    meta = dataclasses.replace(
        orders,
        table_id=payments["id"],
        field_name=payments["alias"] or payments["table_name"],
        type_name="Payments",
        table_name=payments["table_name"],
        schema_name=payments["schema_name"],
        domain_id=payments["domain_id"],
        display_name=payments["alias"] or "",
    )
    ctx = CompilationContext()
    ctx.tables = {"orders": orders, meta.field_name: meta}
    tables = [_row(1, "orders", None, "sales", "sales"), payments]
    role = {"id": "analyst", "capabilities": [], "domain_access": ["sales", payments["domain_id"]]}
    gov = build_governance_context("analyst", RLSContext({}), {}, ctx, copy.deepcopy(tables), role)
    return tables, gov


_ALIASED = _row(2, "payments", "pay", "sales", "public")
_HYPHENATED = _row(2, "payments", None, "sales-eu", "public")


@pytest.mark.parametrize(
    ("payments", "said"),
    [
        (_ALIASED, "pay"),
        (_ALIASED, "sales.pay"),
        (_ALIASED, "public.payments"),
        (_ALIASED, "pg.public.payments"),
        (_ALIASED, "public.pay"),
        (_ALIASED, "pg.public.pay"),
        (_HYPHENATED, "sales_eu.payments"),
        (_HYPHENATED, '"sales-eu".payments'),
    ],
)
def test_the_validator_accepts_exactly_what_the_query_path_resolves(payments, said):
    """A table aliased ``pay`` whose physical name is ``public.payments``, and a table of a domain
    whose id is no SQL name: the validator accepts a name only where the query path resolves it."""
    from provisa.compiler.rls import name_tables_as_registered
    from provisa.compiler.rls_validate import validate_rls_predicate

    tables, gov = _governance(payments)
    rule = f"id IN (SELECT id FROM {said})"
    accepted = (
        validate_rls_predicate(rule, [tables[0]], tables, {"pg": "pg"}, naming=PLAIN_NAMING) is None
    )
    problems = name_tables_as_registered(read_rule(rule), gov.table_map, gov.domain_names)
    assert accepted == (not problems), (said, problems)
