# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2b71-3f8a-4d06-a5e1-6b72d0c8f314
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Sixth review probes (REQ-1366, amended 2026-12-15, A QUALIFIED NAME NEVER FALLS BACK): a
qualified name (schema.table, domain.table, catalog.schema.table) that names no registered table,
or names more than one at the same rank, is refused by name; it never falls back to the bare
table name, in statements, rules and the save-time validator alike."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.naming import table_id_of
from provisa.compiler.rls import name_tables_as_registered, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_3 import _governance, _row

#: Qualified names whose qualifier names nothing registered; table 1 is domain sales' ``orders``
#: (physical ``pg.sales.orders``), so each ends with a registered table's bare name.
_MISSED = ["nosuch.orders", "othercat.sales.orders", "pg.nosuch.orders"]


def _table(said: str) -> exp.Table:
    (table,) = sqlglot.parse_one(f"SELECT id FROM {said}", read="postgres").find_all(exp.Table)
    return table


@pytest.mark.parametrize("said", _MISSED)
def test_a_qualified_name_no_table_has_never_falls_back_to_the_bare_name(said):
    _tables, gov = _governance(_row(2, "payments", None, "sales", "public"))
    assert table_id_of(_table(said), gov.table_map) is None, (said, gov.table_map)


@pytest.mark.parametrize("said", _MISSED)
def test_a_rule_and_a_statement_agree_on_a_qualified_name_no_table_has(said):
    """The same text names the same table in a rule and a statement: a rule refuses it."""
    _tables, gov = _governance(_row(2, "payments", None, "sales", "public"))
    problems = name_tables_as_registered(
        read_rule(f"id IN (SELECT id FROM {said})"), gov.table_map, gov.domain_names
    )
    assert problems, said
    assert table_id_of(_table(said), gov.table_map) is None, said


def test_a_qualified_name_two_tables_have_at_one_rank_never_falls_back_to_the_bare_name():
    """Two sources each hold a ``public.customers`` (governance's map drops the shared
    ``public.customers``, ambiguous at the physical rank); the bare ``customers`` is domain eu's
    table alone. ``public.customers`` names more than one table: refused, never read as eu's."""
    table_map = {
        "eu.customers": 1,
        "customers": 1,
        "pg_eu.public.customers": 1,
        "us.clients": 2,
        "clients": 2,
        "pg_us.public.customers": 2,
    }
    assert table_id_of(_table("public.customers"), table_map) is None


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("said", _MISSED)
async def test_a_statement_naming_a_qualified_name_no_table_has_is_refused(two, path, said):  # noqa: F811
    """Read as table 1, the statement is governed by table 1's rules while it names a relation
    -- another catalog's ``sales.orders`` among them -- no registered table is."""
    try:
        governed = await _PATHS[path](two, f"SELECT id FROM {said}")
    except PermissionError as refused:
        assert "not a registered table" in str(refused), refused
        return
    pytest.fail(f"{said!r} was read as a registered table: {governed}")


def _action_target(name: str, domain: str) -> dict:
    """An action's response contract as the save path validates a rule against it
    (schema_mutation._upsert_action_rls_rule, through rls_validate.validate_action_rls_predicate)."""
    return {
        "table_name": name,
        "alias": None,
        "domain_id": domain,
        "columns": [
            {"column_name": c, "data_type": "integer", "alias": None} for c in ("id", "amount")
        ],
    }


@pytest.mark.parametrize(
    "said", ["refund", "sales.refund", "nosuch.refund", "sales.orders", "orders"]
)
def test_the_validator_accepts_an_actions_rule_exactly_where_the_query_path_does(said):
    """REQ-1366 (AN ACTION'S RULE READS ONLY ITS OWN RELATION; save-time validation accepts
    exactly what run time resolves): an action's rule is saved only where its read is answered."""
    from provisa.api.data.action_governance import relation_name, synthetic_table_id
    from provisa.compiler.rls import RuleNameUnanswered
    from provisa.compiler.rls_validate import validate_action_rls_predicate
    from provisa.compiler.stage2 import GovernanceContext, govern

    rule = f"id IN (SELECT id FROM {said})"
    target = _action_target("refund", "sales")
    accepted = validate_action_rls_predicate(rule, target, {"pg": "pg"}) is None

    rel, tid = relation_name("refund"), synthetic_table_id("refund")
    gov = GovernanceContext(role_id="analyst")
    gov.table_map[rel] = tid
    gov.all_columns[tid] = [("id", "integer"), ("amount", "integer")]
    gov.rls_rules[tid] = read_rule(rule)
    read = exp.select(exp.column("id", quoted=True)).from_(exp.table_(rel, quoted=True))
    try:
        govern(read, gov)
        answered = True
    except RuleNameUnanswered:
        answered = False
    assert accepted == answered, (said, accepted, answered)
