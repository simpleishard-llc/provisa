# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9d2e6a41-7c3b-4f58-a0e1-5b8c2f7d4e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MERGE's source in parentheses, and the relations of a write with no USING (REQ-039).

A join group in parentheses led by a derived table is a MERGE's source as the same join is a
SELECT's FROM: its relations are read under the same rules as any other source's. A DELETE with
no USING reads its target alone, and a statement the engine cannot run gets the engine's message.
Each statement runs on PostgreSQL and on DuckDB."""

# Requirements: REQ-039

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.cte_utils import relations_of
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance
from tests.unit.test_merge_target_columns import _TABLES, _Duck, _gov

_DERIVED = "(SELECT 2 AS id, 'a' AS v)"
_GROUP = f"({_DERIVED} AS x JOIN hr.badge AS b ON b.id = x.id)"
_HEAD = f"MERGE INTO sales.customer AS t USING {_GROUP} ON t.id = b.id "


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_merge_source_join_group")


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


def _dialect(engine) -> str:
    return "duckdb" if isinstance(engine, _Duck) else "postgres"


def _customers(engine, sql: str, **gov) -> list[tuple]:
    governed = apply_governance(sql, _gov(dialect=_dialect(engine), **gov))
    return engine.written(governed, _TABLES).after["sales.customer"]


_ANSWERED = {
    "a constant": (
        f"{_HEAD}WHEN MATCHED THEN UPDATE SET region = 'z'",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "z"), (3, "s3", "x3", "w")],
    ),
    "a served column of the table in the group": (
        f"{_HEAD}WHEN MATCHED THEN UPDATE SET region = b.code",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "b2"), (3, "s3", "x3", "w")],
    ),
    "a column of the derived table": (
        f"{_HEAD}WHEN MATCHED AND x.v = 'a' THEN UPDATE SET region = x.v",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "a"), (3, "s3", "x3", "w")],
    ),
}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("sql,after", list(_ANSWERED.values()), ids=list(_ANSWERED))
def test_a_join_group_led_by_a_derived_table_is_a_merges_source(engine, sql, after, hidden):
    assert _customers(engine, sql, hidden=hidden) == after


@pytest.mark.parametrize(
    "sql",
    [
        f"{_HEAD}WHEN MATCHED THEN UPDATE SET region = b.pin",
        f"{_HEAD}WHEN MATCHED AND b.pin = 'p2' THEN DELETE",
        f"MERGE INTO sales.customer AS t USING {_GROUP} ON t.id = b.id AND b.pin = 'p2' "
        "WHEN MATCHED THEN DELETE",
    ],
    ids=["set", "when", "on"],
)
def test_a_join_group_source_is_read_as_any_source_is(sql):
    """``pin`` is not served: read through the group, it is refused as through a plain source."""
    plain = sql.replace(_GROUP, "hr.badge AS b")
    for dialect in ("postgres", "duckdb"):
        with pytest.raises(PermissionError, match="V003") as grouped:
            apply_governance(sql, _gov(dialect=dialect))
        with pytest.raises(PermissionError, match="V003") as alone:
            apply_governance(plain, _gov(dialect=dialect))
        assert str(grouped.value) == str(alone.value)


def test_a_derived_table_in_parentheses_is_a_merges_source():
    sql = (
        f"MERGE INTO sales.customer AS t USING ({_DERIVED} AS x) ON t.id = x.id "
        "WHEN MATCHED THEN UPDATE SET region = x.v"
    )
    after = [(1, "s1", "x1", "w"), (2, "s2", "x2", "a"), (3, "s3", "x3", "w")]
    assert _customers(_Duck(), sql) == after


def test_a_delete_with_no_using_reads_its_target_alone():
    delete = sqlglot.parse_one("DELETE FROM sales.customer AS t WHERE t.id = 2", read="postgres")
    assert relations_of(delete) == [delete.this]


def test_an_invalid_delete_gets_the_engines_message(engine):
    """``x`` is SEMI-joined, so ``x.*`` gives no columns: the engine says so."""
    sql = (
        "DELETE FROM sales.customer AS t WHERE EXISTS (SELECT 1 FROM (SELECT x.* FROM hr.badge "
        "AS c SEMI JOIN (VALUES (2, 'a')) AS x(id, v) ON c.id = x.id) AS t WHERE t.id = 2)"
    )
    with pytest.raises(Refused):
        _customers(engine, sql)
