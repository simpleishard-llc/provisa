# Copyright (c) 2026 Kenneth Stott
# Canary: 6a1d9e43-2f7b-4c08-b5e6-91c3d7a2f4b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Second review probes (REQ-1366, amended 2026-12-15): a table function in a rule's FROM reads no
registered table and is refused wherever the rule comes from and in whatever form it stands in
FROM; the save-time validator accepts exactly the names the query path resolves."""

# Requirements: REQ-039, REQ-1366, REQ-1676

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_ORDERS_ALONE = "SELECT id FROM sales.orders"

#: A table function in FROM that sqlglot holds as no exp.Table: under LATERAL, or UNNEST.
_FUNCTION_FORMS = {
    "cross join lateral read_csv": (
        "id IN (SELECT p.id FROM payments AS p CROSS JOIN LATERAL read_csv('payments.csv') AS f)"
    ),
    "comma lateral generate_series": (
        "id IN (SELECT p.id FROM payments AS p, LATERAL generate_series(1, p.id) AS g(k))"
    ),
    "unnest": "id IN (SELECT n FROM unnest(ARRAY[1]) AS u(n))",
    "rows from": "id IN (SELECT a FROM ROWS FROM (generate_series(1, 1)) AS r(a))",
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_FUNCTION_FORMS))
async def test_every_function_form_in_a_rules_from_is_refused_by_name(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_FUNCTION_FORMS[form])})
    with pytest.raises(RuleNameUnanswered):
        await _PATHS[path](two, _ORDERS_ALONE)


def _row(table_id: int, name: str, domain: str, schema: str, source: str) -> dict:
    return {
        "id": table_id,
        "table_name": name,
        "domain_id": domain,
        "schema_name": schema,
        "source_id": source,
        "columns": [{"column_name": c, "data_type": "integer"} for c in ("id", "amount")],
    }


_ORDERS_ROW = _row(1, "orders", "sales", "public", "pg")


@pytest.mark.parametrize("form", list(_FUNCTION_FORMS))
def test_the_validator_refuses_every_function_form_in_a_rules_from(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    assert (
        validate_rls_predicate(_FUNCTION_FORMS[form], [_ORDERS_ROW], registry, naming=PLAIN_NAMING)
        is not None
    )


def test_a_domain_name_is_the_domains_table_where_a_physical_schema_differs_only_in_case():
    """Domain sales' payments beside domain hr's, whose physical schema is ``Sales``: the rule's
    ``sales.payments`` is domain sales' table at run time, as the validator reads it."""
    from sqlglot import exp

    from provisa.compiler.rls import name_tables_as_registered
    from provisa.compiler.rls_validate import validate_rls_predicate

    rule = "id IN (SELECT id FROM sales.payments)"
    registry = [
        _ORDERS_ROW,
        _row(2, "payments", "sales", "public", "pg"),
        _row(7, "payments", "hr", "Sales", "pg2"),
    ]
    assert validate_rls_predicate(rule, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is None
    table_map = {
        "sales.payments": 2,
        "public.payments": 2,
        "pg.public.payments": 2,
        "hr.payments": 7,
        "Sales.payments": 7,
        "pg2.Sales.payments": 7,
    }
    parsed = read_rule(rule)
    domains = frozenset({"sales.payments", "hr.payments"})
    assert name_tables_as_registered(parsed, table_map, domains) == []
    (table,) = parsed.find_all(exp.Table)
    assert (table.db, table.name) == ("sales", "payments")


def test_the_validator_and_the_query_path_agree_on_an_org_prefixed_catalog():
    """In an org other than the default one a source's catalog is ``org_<id>__<source>``
    (naming.org_prefixed_catalog), the name governance's table map holds: the catalog-qualified
    name the validator accepts is the one the query path resolves."""
    from provisa.compiler.rls import name_tables_as_registered
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    table_map = {"sales.payments": 2, "public.payments": 2, "org_acme__pg.public.payments": 2}
    for said in ("pg.public.payments", "org_acme__pg.public.payments"):
        rule = f"id IN (SELECT id FROM {said})"
        # The serving org's catalogs, as its admin callers pass them (state.source_catalogs).
        accepted = (
            validate_rls_predicate(
                rule,
                [_ORDERS_ROW],
                registry,
                source_catalogs={"pg": "org_acme__pg"},
                naming=PLAIN_NAMING,
            )
            is None
        )
        resolved = not name_tables_as_registered(
            read_rule(rule), table_map, frozenset({"sales.payments"})
        )
        assert accepted == resolved, said


def test_a_region_administrators_rule_reading_a_file_is_refused(tmp_path, monkeypatch):
    """REQ-1922's region admission evaluates the administrator's rule over fetched rows in this
    process's DuckDB: a table function in the rule's FROM is refused there too, never run."""
    import pyarrow as pa

    from provisa.core import region_admin
    from provisa.federation import region_rows

    secret = tmp_path / "secret.csv"
    secret.write_text("id\n1\n")
    rule = read_rule(f"id IN (SELECT id FROM read_csv('{secret}'))")
    monkeypatch.setattr(region_admin, "governs_region_work", lambda: True)
    monkeypatch.setattr(region_admin, "session_vars", lambda state, region=None: {})
    state = SimpleNamespace(rls_contexts={region_admin.ROLE: RLSContext({1: rule})}, roles={})
    table = SimpleNamespace(id=1, table_name="orders", domain_id="sales")
    data = pa.table({"id": [1, 2]})
    with pytest.raises(RuleNameUnanswered):
        region_rows.admit_rows(state, table, data)
