# Copyright (c) 2026 Kenneth Stott
# Canary: 9c2e4b71-5a3d-4f08-b6e1-0d7a8c3f5e92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Save-time validation names a rule's tables by the field names the schema build serves them
under (REQ-1366, amended 2026-12-15): the org's naming rules on a table without an alias, a
domain's alias as its prefix (``sa__payments``), and a Hasura preset's names (``billing_payments``,
set on the table or on its source). A name the query path resolves is accepted at save, and one it
does not resolve is refused."""

# Requirements: REQ-1366, REQ-1676, REQ-194, REQ-471

from __future__ import annotations

import copy
import dataclasses

import pytest

from provisa.compiler.rls import RLSContext, name_tables_as_registered, read_rule
from tests.unit.test_row_rule_table_names_review_3 import _row

_STRIP_TBL = [{"pattern": "^tbl_", "replacement": ""}]


@dataclasses.dataclass(frozen=True)
class _Case:
    """One way an org names a table's field: the stored row, the org's naming and the field name
    the schema build serves it under."""

    row: dict
    naming_rules: list[dict]
    domain_prefix: bool
    domains: list[dict]
    source_convention: str | None
    served: str  # the field name the schema build serves the table under
    spellings: tuple[str, ...]  # names a rule may write, resolvable or not


_CASES = {
    "naming rules": _Case(
        row=_row(2, "tbl_payments", None, "sales", "public"),
        naming_rules=_STRIP_TBL,
        domain_prefix=False,
        domains=[{"id": "sales"}],
        source_convention=None,
        served="payments",
        spellings=("payments", "sales.payments", "tbl_payments", "sales__payments", "billing"),
    ),
    "domain alias prefix": _Case(
        row=_row(2, "payments", None, "sales", "public"),
        naming_rules=[],
        domain_prefix=True,
        domains=[{"id": "sales", "graphql_alias": "sa"}],
        source_convention=None,
        served="sa__payments",
        spellings=("sa__payments", "sales__payments", "payments", "sb__payments", "sa.payments"),
    ),
    "hasura preset on the table": _Case(
        row={
            **_row(2, "payments", None, "sales", "billing"),
            "gql_naming_convention": ("hasura_graphql"),
        },
        naming_rules=[],
        domain_prefix=True,
        domains=[{"id": "sales"}],
        source_convention=None,
        served="billing_payments",
        spellings=("billing_payments", "sales.billing_payments", "payments", "sales__payments"),
    ),
    "hasura preset on the source": _Case(
        row=_row(2, "payments", None, "sales", "billing"),
        naming_rules=[],
        domain_prefix=False,
        domains=[{"id": "sales"}],
        source_convention="hasura_graphql",
        served="billing_payments",
        spellings=("billing_payments", "sales.billing_payments", "billingPayments"),
    ),
}


def _served_field_name(case: _Case) -> str:
    """The field name the schema build gives ``case.row`` (schema_gen._assign_names)."""
    from provisa.compiler.naming import domain_alias_map
    from provisa.compiler.schema_gen import _assign_names
    from provisa.compiler.schema_types import _TableInfo

    row = case.row
    info = _TableInfo(
        table_id=row["id"],
        field_name="",
        type_name="",
        domain_id=row["domain_id"],
        source_id=row["source_id"],
        schema_name=row["schema_name"],
        table_name=row["table_name"],
        visible_columns=[],
        column_metadata={},
        alias=row["alias"],
        gql_convention_override=row.get("gql_naming_convention") or case.source_convention,
    )
    _assign_names(
        [info],
        case.naming_rules,
        domain_prefix=case.domain_prefix,
        domain_alias_map=domain_alias_map(case.domains),
    )
    return info.field_name


def _governance(case: _Case):
    """Governance's table map for ``sales.orders`` beside the case's table, as
    build_governance_context makes it from the compiled model."""
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context
    from tests.unit.test_governed_sql_engine_internals import _ORDERS

    orders = copy.deepcopy(_ORDERS)
    field_name = _served_field_name(case)
    meta = dataclasses.replace(
        orders,
        table_id=case.row["id"],
        field_name=field_name,
        type_name="Payments",
        table_name=case.row["table_name"],
        schema_name=case.row["schema_name"],
        domain_id="sales",
        display_name=case.row["alias"] or "",
    )
    ctx = CompilationContext()
    ctx.tables = {"orders": orders, field_name: meta}
    tables = [_row(1, "orders", None, "sales", "sales"), copy.deepcopy(case.row)]
    role = {"id": "analyst", "capabilities": [], "domain_access": ["sales"]}
    gov = build_governance_context("analyst", RLSContext({}), {}, ctx, copy.deepcopy(tables), role)
    return tables, gov


def _naming(case: _Case):
    from provisa.compiler.rls_validate import RuleNaming

    inputs = {
        "naming_rules": case.naming_rules,
        "domain_prefix": case.domain_prefix,
        "domains": case.domains,
        "columns_outside_relation": set(),
    }
    return RuleNaming.of(
        inputs, {"pg": {"type": "postgresql", "gql_naming_convention": case.source_convention}}
    )


@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
def test_the_schema_build_serves_the_case_as_stated(case):
    assert _served_field_name(_CASES[case]) == _CASES[case].served


@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
def test_a_rule_naming_the_served_field_is_saved(case):
    from provisa.compiler.rls_validate import validate_rls_predicate

    c = _CASES[case]
    tables, _ = _governance(c)
    text = f"id IN (SELECT id FROM {c.served})"
    assert (
        validate_rls_predicate(text, [tables[0]], tables, {"pg": "pg"}, naming=_naming(c)) is None
    )


@pytest.mark.parametrize(
    ("case", "said"),
    [(case, said) for case, c in _CASES.items() for said in c.spellings],
)
def test_the_validator_accepts_exactly_the_names_the_query_path_resolves(case, said):
    from provisa.compiler.rls_validate import validate_rls_predicate

    c = _CASES[case]
    tables, gov = _governance(c)
    text = f"id IN (SELECT id FROM {said})"
    problems = name_tables_as_registered(read_rule(text), gov.table_map, gov.domain_names)
    saved = validate_rls_predicate(text, [tables[0]], tables, {"pg": "pg"}, naming=_naming(c))
    assert (saved is None) == (not problems), (said, saved, problems)
