# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7f0d52-8e41-4c9a-b6d3-71a2e5c94f08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Eighth review probes (REQ-1366, amended 2026-12-15): save-time validation accepts exactly the
table names the query path resolves. A table whose alias is written in other than the SQL
convention (``ShelfCodes``, served as ``shelf_codes``) and whose GraphQL field name is its own
(``shelfCodes``, or ``sales__shelfCodes`` under a domain prefix) is named by the same text in a
saved rule and in the rule as it is applied."""

# Requirements: REQ-1366, REQ-1676

from __future__ import annotations

import copy
import dataclasses

import pytest

from provisa.compiler.rls import RLSContext, name_tables_as_registered, read_rule
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_row_rule_table_names_review_3 import _row

_SHELF = _row(2, "payments", "ShelfCodes", "sales", "public")

#: Each GraphQL field name the schema build gives the aliased table: its alias in the active
#: convention, and that name under a domain prefix (schema_gen, REQ-471).
_FIELD_NAMES = ["shelfCodes", "sales__shelfCodes"]

#: Every spelling of the table a rule may write, resolvable or not.
_SPELLINGS = [
    "ShelfCodes",
    "shelfcodes",
    "shelf_codes",
    "sales.ShelfCodes",
    "sales.shelfcodes",
    "sales.shelf_codes",
    "sales__shelfCodes",
    "sales.payments",
    "public.payments",
    "pg.public.payments",
]


def _governance(field_name: str):
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context
    from tests.unit.test_governed_sql_engine_internals import _ORDERS

    orders = copy.deepcopy(_ORDERS)
    meta = dataclasses.replace(
        orders,
        table_id=2,
        field_name=field_name,
        type_name="ShelfCodes",
        table_name="payments",
        schema_name="public",
        domain_id="sales",
        display_name="ShelfCodes",
    )
    ctx = CompilationContext()
    ctx.tables = {"orders": orders, field_name: meta}
    tables = [_row(1, "orders", None, "sales", "sales"), copy.deepcopy(_SHELF)]
    role = {"id": "analyst", "capabilities": [], "domain_access": ["sales"]}
    gov = build_governance_context("analyst", RLSContext({}), {}, ctx, copy.deepcopy(tables), role)
    return tables, gov


@pytest.mark.parametrize("field_name", _FIELD_NAMES)
@pytest.mark.parametrize("said", _SPELLINGS)
def test_the_validator_accepts_exactly_the_names_the_query_path_resolves(field_name, said):
    from provisa.compiler.rls_validate import validate_rls_predicate

    tables, gov = _governance(field_name)
    text = f"id IN (SELECT id FROM {said})"
    problems = name_tables_as_registered(read_rule(text), gov.table_map, gov.domain_names)
    saved = validate_rls_predicate(text, [tables[0]], tables, {"pg": "pg"}, naming=PLAIN_NAMING)
    assert (saved is None) == (not problems), (said, field_name, saved, problems)
