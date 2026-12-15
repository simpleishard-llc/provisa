# Copyright (c) 2026 Kenneth Stott
# Canary: 3e6a1c94-70bd-4d2f-8c55-b9d0e2f7a481
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A key its source says cannot be null is ordered by alone where a dialect has no words for the
place of nulls, and every other key keeps PostgreSQL's place for them (REQ-2404)."""

# Requirements: REQ-2404

from __future__ import annotations

import pytest
import sqlglot
from sqlglot.dialects.dialect import Dialect, Dialects

import provisa.transpiler.dialects  # noqa: F401 -- Provisa's own dialects, registered
from provisa.core import source_indexes
from provisa.transpiler.null_order import mark_required, writes_null_key
from provisa.transpiler.transpile import transpile

pytestmark = pytest.mark.unit

#: ``trips`` and ``zones`` each hold a required ``id``; ``note`` may be null in both.
_REQUIRED = {
    ("s", "trips"): frozenset({"id", "zone"}),
    ("s", "zones"): frozenset({"id"}),
}
_WRITERS = ["tsql", "mysql", "fabric", "doris", "starrocks"]


def _sent(sql: str, dialect: str = "tsql", required=_REQUIRED) -> str:
    tree = mark_required(sqlglot.parse_one(sql, read="postgres"), required)
    return transpile(tree, dialect, generated=True)


def test_the_dialects_that_write_a_key_for_nulls_are_those_a_source_is_read_for():
    writers = {d.value for d in Dialects if d.value and writes_null_key(d.value)}
    assert writers == set(_WRITERS) == set(source_indexes._REQUIRED)
    # Each takes a null as the smallest value: what a key alone is set to say.
    assert {Dialect.get_or_raise(d).NULL_ORDERING for d in writers} == {"nulls_are_small"}


@pytest.mark.parametrize("dialect", _WRITERS)
@pytest.mark.parametrize("direction", ["", " DESC", " NULLS FIRST", " DESC NULLS LAST"])
def test_a_key_that_is_never_null_is_ordered_by_alone(dialect, direction):
    sent = _sent(f"SELECT id, note FROM s.trips ORDER BY id{direction} LIMIT 10", dialect)
    assert "IS NULL" not in sent and "NULLS" not in sent, sent
    assert ("DESC" in sent) == ("DESC" in direction), sent


@pytest.mark.parametrize("dialect", _WRITERS)
def test_a_key_that_may_be_null_keeps_its_place_for_nulls(dialect):
    sql = "SELECT id, note FROM s.trips ORDER BY note, id LIMIT 10"
    sent = _sent(sql, dialect)
    assert sent.count("IS NULL") == 1, sent
    # Nothing known of the table: as before.
    assert _sent(sql, dialect, {}).count("IS NULL") == 2


def test_the_statement_of_a_dialect_with_words_for_nulls_is_unchanged():
    sql = "SELECT id FROM s.trips ORDER BY id DESC LIMIT 10"
    for dialect in ("postgres", "oracle", "sqlite", "snowflake", "singlestore", "duckdb"):
        assert _sent(sql, dialect) == _sent(sql, dialect, {})


@pytest.mark.parametrize(
    "sql",
    [
        # By its relation's name, its output's, and the table's own.
        'SELECT "t0"."id" AS "key" FROM s.trips AS "t0" ORDER BY "t0"."id"',
        'SELECT "t0"."id" AS "key" FROM s.trips AS "t0" ORDER BY "key"',
        "SELECT * FROM s.trips ORDER BY trips.id",
        # A governed relation: filtered, and masked in another column.
        "SELECT t.id FROM (SELECT id, NULL AS note FROM s.trips WHERE zone = 3) AS t ORDER BY t.id",
        "SELECT t.id FROM (SELECT * FROM s.trips WHERE zone = 3) AS t ORDER BY t.id",
        "WITH r AS (SELECT id AS k FROM s.trips) SELECT r.k FROM r ORDER BY r.k",
        # An outer join that fills the other side.
        "SELECT t.id FROM s.trips t LEFT JOIN s.zones z ON z.id = t.zone ORDER BY t.id",
        "SELECT z.id FROM s.trips t RIGHT JOIN s.zones z ON z.id = t.zone ORDER BY z.id",
        "SELECT t.id FROM s.trips t JOIN s.zones z ON z.id = t.zone ORDER BY z.id",
        "SELECT zone, COUNT(*) AS n FROM s.trips GROUP BY zone ORDER BY zone",
        "SELECT ROW_NUMBER() OVER (PARTITION BY zone ORDER BY id) AS n FROM s.trips",
    ],
)
@pytest.mark.parametrize("dialect", ["tsql", "mysql"])
def test_a_column_is_followed_to_its_table(sql, dialect):
    assert "IS NULL" in _sent(sql, dialect, {})
    sent = _sent(sql, dialect)
    assert "IS NULL" not in sent, sent


@pytest.mark.parametrize(
    "sql",
    [
        # An outer join fills its relation: joined, joined to, either, and beneath a relation.
        "SELECT z.id FROM s.trips t LEFT JOIN s.zones z ON z.id = t.zone ORDER BY z.id",
        "SELECT t.id FROM s.trips t RIGHT JOIN s.zones z ON z.id = t.zone ORDER BY t.id",
        "SELECT t.id FROM s.trips t FULL JOIN s.zones z ON z.id = t.zone ORDER BY t.id",
        "SELECT z.id FROM s.trips t FULL JOIN s.zones z ON z.id = t.zone ORDER BY z.id",
        "SELECT t.id FROM s.trips t JOIN s.zones z ON z.id = t.zone"
        " RIGHT JOIN s.zones y ON y.id = t.zone ORDER BY t.id",
        "SELECT r.k FROM (SELECT z.id AS k FROM s.trips t LEFT JOIN s.zones z ON z.id = t.zone)"
        " AS r ORDER BY r.k",
        "SELECT r.k FROM s.zones y LEFT JOIN (SELECT id AS k FROM s.trips) AS r ON r.k = y.id"
        " ORDER BY r.k",
        # A mask, an expression, and an output that takes the column's name.
        "SELECT t.id FROM (SELECT CASE WHEN zone = 1 THEN id END AS id FROM s.trips) AS t"
        " ORDER BY t.id",
        "SELECT id FROM s.trips ORDER BY NULLIF(id, 1)",
        "SELECT note AS id FROM s.trips ORDER BY id",
        'SELECT note AS "ID" FROM s.trips ORDER BY id',
        # A name that is not one column's.
        "SELECT * FROM s.trips t, s.zones z ORDER BY id",
        "SELECT t.id FROM s.trips AS t (note, id) ORDER BY t.id",
        # A total's row holds none.
        "SELECT zone, COUNT(*) AS n FROM s.trips GROUP BY ROLLUP (zone) ORDER BY zone",
        "SELECT r.zone FROM (SELECT zone FROM s.trips GROUP BY ROLLUP (zone)) AS r ORDER BY r.zone",
        "SELECT id FROM s.trips UNION ALL SELECT NULL ORDER BY id",
        # A CTE that stands in for the table, and one that names itself.
        "WITH trips AS (SELECT note AS id FROM s.trips) SELECT id FROM trips ORDER BY trips.id",
        "WITH trips AS (SELECT * FROM trips) SELECT id FROM trips ORDER BY trips.id",
        # Another database's table of that name.
        "SELECT id FROM other.s.trips ORDER BY id",
    ],
)
def test_a_key_a_null_may_reach_keeps_its_place_for_nulls(sql):
    assert "IS NULL THEN 1" in _sent(sql), _sent(sql)
