# Copyright (c) 2026 Kenneth Stott
# Canary: 6bd1fade-d97c-42cc-a4a2-3cdd30911462
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PIVOT or UNPIVOT in a rule's FROM is refused by name (REQ-1366): written for postgres it is
dropped, and the rule would read the rows it reshapes as they are."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest

from provisa.compiler.rls import RuleNameUnanswered, read_rule
from tests.unit.rule_naming_fixture import PLAIN_NAMING

#: Each place a PIVOT or UNPIVOT stands in a rule's FROM: on a table and on a derived table.
_RESHAPED = {
    "PIVOT on a table": (
        "id IN (SELECT id FROM sales.orders PIVOT (sum(amount) FOR id IN (1, 2)) AS p)",
        "PIVOT",
    ),
    "UNPIVOT on a table": (
        "id IN (SELECT id FROM sales.orders UNPIVOT (v FOR k IN (id, amount)))",
        "UNPIVOT",
    ),
    "UNPIVOT on a derived table": (
        "id IN (SELECT v FROM (SELECT id, amount FROM sales.orders) AS s "
        "UNPIVOT (v FOR k IN (id, amount)))",
        "UNPIVOT",
    ),
}


@pytest.mark.parametrize("form", list(_RESHAPED))
def test_a_reshaped_read_is_refused_by_name_where_the_rule_is_applied(form):
    from provisa.compiler.rls import name_tables_as_registered, refuse_unresolved_tables

    text, said = _RESHAPED[form]
    rule = read_rule(text)
    problems = name_tables_as_registered(
        rule, {"sales.orders": 1, "orders": 1}, frozenset({"sales.orders", "orders"})
    )
    assert any(said in problem for problem in problems), problems
    with pytest.raises(RuleNameUnanswered, match=said):
        refuse_unresolved_tables(rule)


@pytest.mark.parametrize("form", list(_RESHAPED))
def test_the_validator_refuses_a_reshaped_read(form):
    from provisa.compiler.rls_validate import validate_rls_predicate
    from tests.unit.test_row_rule_table_names_review_3 import _row

    text, said = _RESHAPED[form]
    orders = _row(1, "orders", None, "sales", "public")
    refused = validate_rls_predicate(text, [orders], [orders], naming=PLAIN_NAMING)
    assert refused is not None and said in refused, refused
