# Copyright (c) 2026 SimpleIsHard LLC
# Canary: f7475da4-8b26-487e-9118-8e2891cf33af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule fix 17: the write carried across sources by its keys holds each target column a rule
term it drops reads to the value the key read judged (compare-and-set), and never changes its key
(REQ-1366, amended 2026-12-17; REQ-039)."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_row_rule_table_names_review_16 import _ON_REGION
from tests.unit.test_rule_tables_outside_the_surface import _writable


def _steps(sql: str):
    """``sql`` on ``orders(id, region, note)`` split by its key, its term reading ``payments``
    (another source) taken out of the write by key."""
    import sqlglot

    from provisa.pgwire.keyed_writes import kept_where, split

    steps = split(sqlglot.parse_one(sql, read="postgres"), ["id"])
    kept_where(steps, lambda t: "payments" not in t.sql().lower(), {"id", "region", "note"})
    return steps


_RULED = "region IN (SELECT r FROM payments)"


def test_the_key_read_gives_each_held_column_after_the_new_values():
    steps = _steps(f"UPDATE orders SET note = 'x' WHERE id > 0 AND {_RULED}")
    assert steps.held == ["region"]
    read = steps.read.sql(dialect="postgres")
    assert read.startswith('SELECT "orders"."id", \'x\' AS "__set_note", "orders"."region"'), read


@pytest.mark.parametrize(
    "sql",
    [
        f"UPDATE orders SET note = 'x' WHERE id > 0 AND {_RULED}",
        f"DELETE FROM orders WHERE id > 0 AND {_RULED}",
    ],
)
def test_a_row_whose_held_column_changed_since_the_key_read_is_not_written(sql):
    """The key read judged rows 1 and 2 in region EU (row 2 read from a copy, stale); the live row
    2 is now in US, which the rule no longer admits: the write by key writes row 1 only."""
    import duckdb

    from provisa.pgwire.keyed_writes import writes

    steps = _steps(sql)
    db = duckdb.connect()
    db.execute("CREATE TABLE orders (id INTEGER, region VARCHAR, note VARCHAR)")
    db.execute("INSERT INTO orders VALUES (1, 'EU', NULL), (2, 'US', NULL), (3, NULL, NULL)")
    if sql.startswith("UPDATE"):
        read = [(1, "x", "EU"), (2, "x", "EU"), (3, "x", None)]
    else:
        read = [(1, "EU"), (2, "EU"), (3, None)]
    statements = writes(steps, read)
    # One statement a set of held values: EU, then NULL (held as IS NOT DISTINCT FROM).
    assert len(statements) == 2
    for statement, values in statements:
        db.execute(statement.sql(dialect="postgres"), values)
    left = db.execute("SELECT id, note FROM orders ORDER BY id").fetchall()
    if sql.startswith("UPDATE"):
        assert left == [(1, "x"), (2, None), (3, "x")]
    else:
        assert left == [(2, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_the_held_write_routes_to_the_target_alone(elsewhere, by):  # noqa: F811
    """Bound per set of held values, the write by key holds ``region`` to ``$n`` and is routed,
    governed, to the target's source alone."""
    from provisa.compiler.stage2 import extract_sources
    from provisa.pgwire.keyed_writes import writes

    _writable(elsewhere, _ON_REGION, by)
    plan, seen, capture = await _planned(elsewhere, "UPDATE sales.orders SET note = 'x'")
    steps, _read_plan, route_write = plan.keyed_write
    assert steps.held == ["region"]
    statements = writes(steps, [(1, "x", "EU"), (2, "x", "US"), (3, "x", "EU")])
    assert [values for _s, values in statements] == [["x", "EU", 1, 3], ["x", "US", 2]]
    statement, values = statements[0]
    written = statement.sql(dialect="postgres")
    assert '"orders"."region" IS NOT DISTINCT FROM $2' in written, written
    with patch.object(elsewhere.mod, "_optimize_and_route", AsyncMock(side_effect=capture)):
        await route_write(statement, values)
    tree, gov_ctx, ctx, is_mutation = seen[-1]
    assert is_mutation
    assert extract_sources(tree, gov_ctx, ctx) == {"pg"}


def test_a_write_split_by_its_key_never_changes_it():
    """The by-key split refuses, by name, an UPDATE that changes its key."""
    import sqlglot

    from provisa.pgwire.keyed_writes import split

    with pytest.raises(PermissionError, match=r"\[V006\].*may not change its key \(id\)"):
        split(sqlglot.parse_one("UPDATE orders SET id = id + 1 WHERE id > 0"), ["id"])
