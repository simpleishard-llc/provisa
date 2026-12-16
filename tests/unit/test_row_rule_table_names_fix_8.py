# Copyright (c) 2026 Kenneth Stott
# Canary: e2e3a220-5747-40cb-a22f-650c75a6596d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1366 (amended 2026-12-15): a row rule's subquery may not call a function that returns rows
anywhere, in its select list as in its FROM, refused by name at save and at run time; and a
domain rule is validated at save against each action of the domain that has no action rule of
its own, refused naming the action."""

# Requirements: REQ-1366, REQ-1676, REQ-1679

from __future__ import annotations

import pytest

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule, rows_functions
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_data_steward_domain_scope import M, _info, _served, plane  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_2 import _ORDERS_ROW, _row

_ORDERS_ALONE = "SELECT id FROM sales.orders"

#: A function that returns rows called outside any FROM of a rule's subquery.
_CALLED = {
    "generate_series in a select list": "id IN (SELECT generate_series(1, 3))",
    "unnest in a select list": "id IN (SELECT unnest(ARRAY[1, 2]))",
    "json_each in a select list": "id IN (SELECT (json_each(CAST('{}' AS json))).value::int)",
    "qualified generate_series": "id IN (SELECT pg_catalog.generate_series(1, 3))",
    "regexp_split_to_table over a table": (
        "id IN (SELECT CAST(regexp_split_to_table('1,2', ',') AS int) FROM payments)"
    ),
    "generate_series beside a table's column": (
        "id IN (SELECT p.id + generate_series(0, 1) FROM payments AS p)"
    ),
}


def _set_returning() -> list[str]:
    """Every function PostgreSQL ships that returns rows (pg_proc's proretset)."""
    from provisa.pgcatalog_core.pg17_procs import PROCS

    return sorted({proc[1] for proc in PROCS if proc[12]})


@pytest.mark.parametrize("form", list(_CALLED))
def test_a_function_that_returns_rows_outside_a_from_is_found(form):
    assert rows_functions(read_rule(_CALLED[form])), form


@pytest.mark.parametrize("form", list(_CALLED))
def test_the_validator_refuses_a_function_that_returns_rows_by_name(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    problem = validate_rls_predicate(_CALLED[form], [_ORDERS_ROW], registry, naming=PLAIN_NAMING)
    assert problem is not None and "a function that returns rows" in problem, problem


@pytest.mark.parametrize("name", _set_returning())
def test_every_function_postgresql_returns_rows_from_is_refused_in_a_select_list(name):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    text = f"id IN (SELECT {name}(p.id, p.id) FROM payments AS p)"
    problem = validate_rls_predicate(text, [_ORDERS_ROW], registry, naming=PLAIN_NAMING)
    assert problem is not None and "a function that returns rows" in problem, (name, problem)


def test_a_scalar_function_in_a_select_list_is_kept():
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    text = "id IN (SELECT abs(p.id) FROM payments AS p)"
    assert rows_functions(read_rule(text)) == []
    assert validate_rls_predicate(text, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is None


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_CALLED))
async def test_a_function_that_returns_rows_in_a_rule_is_refused_at_run_time(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_CALLED[form])})
    with pytest.raises(RuleNameUnanswered, match="a function that returns rows"):
        await _PATHS[path](two, _ORDERS_ALONE)


# --- a domain rule over the domain's actions --------------------------------------------------


def _domain_rule(filter_expr: str):
    from provisa.api.admin.types import RLSRuleInput

    return RLSRuleInput(
        domain_id="sales", role_id="sales_role", filter_expr=filter_expr, description="Test rule."
    )


def _actions(monkeypatch, **by_name: dict) -> None:
    import provisa.api.app as appmod

    monkeypatch.setattr(appmod.state, "tracked_functions", by_name, raising=False)
    monkeypatch.setattr(appmod.state, "tracked_webhooks", {}, raising=False)


async def test_a_domain_rule_an_action_of_the_domain_cannot_take_is_refused_naming_it(
    plane,  # noqa: F811
    monkeypatch,
):
    """``amount`` is a column of every table of sales, but not of the action of_sales' response:
    the domain rule would be applied to the action's rows, and refused there."""
    _actions(
        monkeypatch,
        of_sales={
            "name": "of_sales",
            "domain_id": "sales",
            "output_columns": [{"name": "id", "type": "integer"}],
        },
    )
    result = await M().upsert_rls_rule(_info(plane.steward), _domain_rule("amount > 0"))
    assert (result.success, result.code) == (False, "schema.rls_rule_invalid"), result.message
    assert "'of_sales'" in result.message and "amount" in result.message, result.message


async def test_a_domain_rule_every_action_of_the_domain_can_take_is_saved(
    plane,  # noqa: F811
    monkeypatch,
):
    _actions(
        monkeypatch,
        of_sales={
            "name": "of_sales",
            "domain_id": "sales",
            "output_columns": [
                {"name": "id", "type": "integer"},
                {"name": "amount", "type": "integer"},
            ],
        },
        of_finance={"name": "of_finance", "domain_id": "finance", "output_columns": []},
    )
    result = await M().upsert_rls_rule(_info(plane.steward), _domain_rule("amount > 0"))
    assert result.success is True, result.message


async def test_an_action_with_a_rule_of_its_own_does_not_take_the_domain_rule(
    plane,  # noqa: F811
    monkeypatch,
):
    import provisa.api.app as appmod

    _actions(
        monkeypatch,
        of_sales={
            "name": "of_sales",
            "domain_id": "sales",
            "output_columns": [{"name": "id", "type": "integer"}],
        },
    )
    held = RLSContext({}, action_rules={"of_sales": read_rule("id > 0")})
    monkeypatch.setitem(appmod.state.rls_contexts, "sales_role", held)
    result = await M().upsert_rls_rule(_info(plane.steward), _domain_rule("amount > 0"))
    assert result.success is True, result.message


async def test_an_action_of_another_domain_does_not_take_the_domain_rule(
    plane,  # noqa: F811
    monkeypatch,
):
    _actions(
        monkeypatch,
        of_finance={
            "name": "of_finance",
            "domain_id": "finance",
            "output_columns": [{"name": "id", "type": "integer"}],
        },
    )
    result = await M().upsert_rls_rule(_info(plane.steward), _domain_rule("amount > 0"))
    assert result.success is True, result.message
