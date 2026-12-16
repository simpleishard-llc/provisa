# Copyright (c) 2026 Kenneth Stott
# Canary: 598d8b91-91c1-4640-8809-2dec55694694
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Seventh review probes (REQ-1366, amended 2026-12-15, EVERY SET-RETURNING FUNCTION IN A RULE IS
REFUSED, AT ONE POINT): an unnest in a rule's FROM is refused whatever form it takes, a
parenthesised one included. DuckDB, Trino and the sqlglot postgres reader all take
``FROM (unnest(..)) AS u(n)`` as a FROM item that returns the array's rows."""

# Requirements: REQ-1366, REQ-1676

from __future__ import annotations

import pytest

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule, rows_functions
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_2 import _ORDERS_ROW, _row

_ORDERS_ALONE = "SELECT id FROM sales.orders"

#: An unnest standing in a FROM, held by sqlglot under a parenthesis (exp.Subquery), not a From,
#: Join or Lateral.
_PARENTHESISED_UNNEST = {
    "from (unnest)": "id IN (SELECT n FROM (unnest(ARRAY[1])) AS u(n))",
    "from ((unnest))": "id IN (SELECT n FROM ((unnest(ARRAY[1]))) AS u(n))",
    "join (unnest)": (
        "id IN (SELECT p.id FROM payments AS p JOIN (unnest(ARRAY[1])) AS u(n) ON p.id = u.n)"
    ),
    "comma (unnest)": "id IN (SELECT p.id FROM payments AS p, (unnest(ARRAY[1])) AS u(n))",
}


@pytest.mark.parametrize("form", list(_PARENTHESISED_UNNEST))
def test_a_parenthesised_unnest_in_a_rules_from_is_a_function_that_returns_rows(form):
    assert rows_functions(read_rule(_PARENTHESISED_UNNEST[form])), form


def test_a_parenthesised_unnest_in_a_from_returns_rows_on_the_engine():
    """The form is no select-list unnest: the engine reads it as a FROM item of the array's rows."""
    import duckdb
    import sqlglot

    statement = sqlglot.parse_one("SELECT n FROM (unnest(ARRAY[1, 2])) AS u(n)", read="postgres")
    assert duckdb.sql(statement.sql(dialect="duckdb")).fetchall() == [(1,), (2,)]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_PARENTHESISED_UNNEST))
async def test_a_parenthesised_unnest_in_a_rule_is_refused_by_name(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_PARENTHESISED_UNNEST[form])})
    with pytest.raises(RuleNameUnanswered):
        await _PATHS[path](two, _ORDERS_ALONE)


@pytest.mark.parametrize("form", list(_PARENTHESISED_UNNEST))
def test_the_validator_refuses_a_parenthesised_unnest_in_a_rules_from(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    problem = validate_rls_predicate(
        _PARENTHESISED_UNNEST[form], [_ORDERS_ROW], registry, naming=PLAIN_NAMING
    )
    # Refused as the function it reads, not for a column of the rows the function returns.
    assert problem is not None and "a function that returns rows" in problem, problem
