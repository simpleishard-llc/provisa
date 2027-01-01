# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f7c94-3e0a-4d68-9a27-c8d4e6f10b35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A subtyped column is read as its text once, at the statement's result columns (REQ-2171).

A derived table, a CTE and the governed relation Stage 2 puts in a table's place (REQ-039) hand
the column on as its source holds it: converted inside one, a geometry lost its SRID before the
statement's own ST_Intersects read it, and an INSERT stored the text."""

# Requirements: REQ-2171, REQ-039

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.stage2 import GovernanceContext
from provisa.federation.replica_address import ReplicaRoute, ReplicaRoutes
from provisa.transpiler.native_subtype import READ_MARKER
from provisa.transpiler.transpile import transpile
from tests.helpers import addressed_sql as address_replicas
from tests.sql_text import apply_governance, mark_subtype_reads

_COLUMNS = {
    ("s", "places"): {"geom_a": "geometry", "opened": "timetz"},
    ("s", "marks"): {"geom_a": "geometry"},
}


def _gov() -> GovernanceContext:
    gov = GovernanceContext()
    gov.table_map = {"places": 1, "marks": 2, "s.places": 1, "s.marks": 2}
    gov.all_columns = {
        1: [("id", "integer"), ("geom_a", "geometry"), ("opened", "timetz")],
        2: [("id", "integer"), ("geom_a", "geometry"), ("note", "text")],
    }
    gov.visible_columns = {
        1: frozenset({"id", "geom_a", "opened"}),
        2: frozenset({"id", "geom_a", "note"}),
    }
    return gov


def _marked(sql: str, *, governed: bool) -> str:
    said = apply_governance(sql, _gov()) if governed else sql
    marked = mark_subtype_reads(said, _COLUMNS)
    assert mark_subtype_reads(marked, _COLUMNS) == marked  # idempotent
    return marked


def _duckdb(sql: str, *, governed: bool = True) -> str:
    return transpile(_marked(sql, governed=governed), "duckdb", generated=False)


_BOTH = pytest.mark.parametrize("governed", [False, True], ids=["bare", "governed"])


@_BOTH
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p.id FROM (SELECT id, geom_a FROM s.places) p "
        "WHERE ST_Intersects(p.geom_a, ST_Point(1, 2))",
        "WITH p AS (SELECT id, geom_a FROM s.places) SELECT p.id FROM p "
        "WHERE ST_Intersects(p.geom_a, ST_Point(1, 2))",
        "SELECT id FROM s.places WHERE geom_a IN (SELECT geom_a FROM s.marks)",
    ],
    ids=["derived", "cte", "membership"],
)
def test_a_filter_reads_the_column_itself(sql: str, governed: bool):
    written = _duckdb(sql, governed=governed)
    assert "ST_ASTEXT" not in written
    assert READ_MARKER not in written.lower()


@_BOTH
@pytest.mark.parametrize(
    ("sql", "result"),
    [
        (
            "SELECT p.geom_a FROM (SELECT id, geom_a FROM s.places) p",
            'SELECT ST_ASTEXT(p.geom_a) AS "geom_a" FROM (',
        ),
        (
            "SELECT q.g AS shape FROM (SELECT p.g FROM (SELECT geom_a AS g FROM s.places) p) q",
            "SELECT ST_ASTEXT(q.g) AS shape FROM (",
        ),
        (
            "SELECT u.g FROM (SELECT geom_a AS g FROM s.places UNION ALL "
            "SELECT geom_a FROM s.marks) u",
            'SELECT ST_ASTEXT(u.g) AS "g" FROM (',
        ),
        (
            "SELECT u.g FROM (SELECT geom_a AS g FROM s.places UNION ALL SELECT NULL) u",
            'SELECT ST_ASTEXT(u.g) AS "g" FROM (',
        ),
    ],
    ids=["derived", "twice", "union", "union-null"],
)
def test_the_conversion_is_carried_out_to_the_result(sql: str, result: str, governed: bool):
    written = _duckdb(sql, governed=governed)
    assert written.startswith(result)
    assert written.count("ST_ASTEXT") == 1


@_BOTH
@pytest.mark.parametrize(
    ("sql", "result"),
    [
        (
            "WITH p AS (SELECT id, geom_a FROM s.places) SELECT id, geom_a FROM p",
            'SELECT id, ST_ASTEXT(p.geom_a) AS "geom_a" FROM p',
        ),
        (
            "WITH p(i, g) AS (SELECT id, geom_a FROM s.places) SELECT g FROM p",
            'SELECT ST_ASTEXT(p.g) AS "g" FROM p',
        ),
        (
            "WITH RECURSIVE r AS (SELECT id, geom_a FROM s.places UNION ALL "
            "SELECT id + 1, geom_a FROM r WHERE id < 3) SELECT geom_a FROM r",
            'SELECT ST_ASTEXT(r.geom_a) AS "geom_a" FROM r',
        ),
    ],
    ids=["cte", "column-list", "recursive"],
)
def test_the_conversion_is_carried_out_of_a_cte(sql: str, result: str, governed: bool):
    written = _duckdb(sql, governed=governed)
    assert written.endswith(result)
    assert written.count("ST_ASTEXT") == 1


def test_each_branch_of_the_result_converts():
    written = _duckdb("SELECT geom_a FROM s.places UNION ALL SELECT geom_a FROM s.marks")
    assert written.count("ST_ASTEXT") == 2
    first, second = written.split(" UNION ALL ")
    assert first.startswith("SELECT ST_ASTEXT(") and second.startswith("SELECT ST_ASTEXT(")


def test_a_column_a_union_gives_as_text_too_is_text_in_its_branch():
    """A set operation's column has one type: where another branch gives text, so does this one."""
    written = _duckdb(
        "SELECT u.g FROM (SELECT geom_a AS g FROM s.places UNION ALL SELECT note FROM s.marks) u"
    )
    assert written.startswith("SELECT u.g FROM (SELECT ST_ASTEXT(places.geom_a) AS g FROM")
    assert written.count("ST_ASTEXT") == 1


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO s.marks (id, geom_a) SELECT id, geom_a FROM s.places",
        "INSERT INTO s.marks (geom_a) SELECT p.geom_a FROM (SELECT geom_a FROM s.places) p",
        "INSERT INTO s.marks (geom_a) WITH p AS (SELECT geom_a FROM s.places) SELECT geom_a FROM p",
        "UPDATE s.marks SET geom_a = (SELECT geom_a FROM s.places WHERE places.id = marks.id)",
        "CREATE TABLE s.kept AS SELECT geom_a FROM s.places",
    ],
    ids=["select", "derived", "cte", "update", "create"],
)
def test_a_write_stores_the_column_itself(sql: str):
    assert mark_subtype_reads(sql, _COLUMNS) == sql


def test_a_star_of_the_result_converts():
    """Stage 2 leaves a ``*`` over a governed relation as written: it is written as the columns
    it stands for, in their order and under their names."""
    written = _duckdb("SELECT * FROM s.places WHERE ST_Intersects(geom_a, ST_Point(1, 2))")
    assert written.startswith(
        'SELECT places."id", ST_ASTEXT(places."geom_a") AS "geom_a", '
        'CAST(places."opened" AS TEXT) AS "opened" FROM ('
    )
    assert written.count("ST_ASTEXT") == 1


def test_a_star_beside_another_relation_keeps_that_relations_star():
    written = _duckdb(
        "SELECT p.*, n.* FROM s.places p JOIN (SELECT id, note FROM s.marks) n ON p.id = n.id"
    )
    assert written.startswith('SELECT p."id", ST_ASTEXT(p."geom_a") AS "geom_a", ')
    assert ", n.* FROM (" in written


def test_a_star_over_merged_columns_is_converted_inside():
    """Where a column a USING merges stands in a ``*`` differs by engine, so the star is kept."""
    written = _duckdb("SELECT * FROM s.places p JOIN s.marks m USING (id)")
    assert written.startswith("SELECT * FROM (")
    assert written.count("ST_ASTEXT") == 2


def test_a_star_of_a_table_itself_is_left_as_written():
    sql = "SELECT * FROM s.places"
    assert mark_subtype_reads(sql, _COLUMNS) == sql


def test_a_scalar_query_of_the_result_converts():
    written = _duckdb(
        "SELECT id, (SELECT m.geom_a FROM s.marks m WHERE m.id = places.id) AS g FROM s.places"
    )
    assert '(SELECT ST_ASTEXT(m.geom_a) AS "geom_a" FROM (' in written
    assert written.count("ST_ASTEXT") == 1


def test_an_expression_that_takes_the_text_is_given_it():
    """What enters JSON, a text or a function of text is the text the column was before its
    conversion moved to the result."""
    written = _duckdb(
        "SELECT x.j, x.t FROM (SELECT json_build_object('g', geom_a, 'o', opened) AS j, "
        "'at ' || opened AS t FROM s.places) x"
    )
    assert "JSON_BUILD_OBJECT('g', ST_ASTEXT(places.geom_a), 'o', CAST(places.opened AS TEXT))" in (
        written
    )
    assert "CAST(places.opened AS TEXT) AS t" in written
    assert written.count("ST_ASTEXT") == 1


def test_a_spatial_function_takes_the_column_whatever_hands_it_on():
    written = _duckdb(
        "SELECT ST_Area(COALESCE(geom_a, ST_Point(1, 2))) AS a, COALESCE(geom_a, 'none') AS g "
        "FROM s.places"
    )
    assert "ST_AREA(COALESCE(geom_a, ST_POINT(1, 2)))" in written
    assert "COALESCE(ST_ASTEXT(places.geom_a), 'none') AS g" in written


def test_a_value_the_relation_computes_is_not_the_column():
    sql = (
        "SELECT p.geom_a FROM (SELECT '***' AS geom_a, id FROM s.places) p "
        "WHERE p.id IN (SELECT id FROM s.marks)"
    )
    assert READ_MARKER not in _marked(sql, governed=True).lower()


def test_a_distinct_result_sorts_by_what_it_gives():
    sql = "SELECT DISTINCT p.opened FROM s.places p ORDER BY p.opened"
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        con.execute("CREATE TABLE s.places (id INTEGER, geom_a VARCHAR, opened TIMETZ)")
        con.execute(
            "INSERT INTO s.places VALUES (1, NULL, '12:00:00+00'), (2, NULL, '09:00:00+00')"
        )
        rows = con.execute(_duckdb(sql)).fetchall()
    assert rows == [("09:00:00+00",), ("12:00:00+00",)]


def test_a_carried_column_groups_sorts_and_filters_as_its_type():
    sql = (
        "SELECT opened, count(*) AS n FROM s.places WHERE opened > TIMETZ '10:00:00+00' "
        "GROUP BY opened ORDER BY opened"
    )
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        con.execute("CREATE TABLE s.places (id INTEGER, geom_a VARCHAR, opened TIMETZ)")
        con.execute(
            "INSERT INTO s.places VALUES (1, NULL, '12:00:00+00'), (2, NULL, '09:00:00+00'), "
            "(3, NULL, '12:00:00+00')"
        )
        assert con.execute(_duckdb(sql)).fetchall() == [("12:00:00+00", 2)]


#: Each read of ``s.places`` through its governed relation, run on DuckDB over a TIMETZ column, with
#: its rows: the type's own where the type is read, its text where text stands beside it.
_ANSWERED: dict[str, list[tuple]] = {
    "SELECT coalesce(opened, 'x') AS o, count(*) AS n FROM s.places "
    "GROUP BY coalesce(opened, 'x') ORDER BY coalesce(opened, 'x')": [
        ("09:00:00+00", 1),
        ("12:00:00+00", 2),
        ("x", 1),
    ],
    "SELECT coalesce(opened, opened) AS o, count(*) AS n FROM s.places p "
    "GROUP BY coalesce(p.opened, opened) ORDER BY 2 DESC, 1": [
        ("12:00:00+00", 2),
        ("09:00:00+00", 1),
        (None, 1),
    ],
    "SELECT id, CASE WHEN opened = '12:00:00+00' THEN opened END AS o FROM s.places ORDER BY id": [
        (1, "12:00:00+00"),
        (2, None),
        (3, None),
        (4, "12:00:00+00"),
    ],
    "SELECT id FROM s.places WHERE coalesce(opened, 'none') = 'none'": [(3,)],
    "SELECT id FROM s.places WHERE opened IN ('09:00:00+00', 'none')": [(2,)],
    "SELECT id FROM s.places WHERE opened = ANY(ARRAY['09:00:00+00', 'none'])": [(2,)],
    "SELECT p.id FROM s.places p JOIN s.marks m ON p.opened = m.note": [(2,)],
    "SELECT id FROM s.marks WHERE note IN (SELECT opened FROM s.places)": [(1,)],
    "SELECT id FROM s.places WHERE opened IN (SELECT note FROM s.marks)": [(2,)],
    "SELECT q.id FROM s.places q WHERE q.opened IN (SELECT opened FROM s.places WHERE id = 2)": [
        (2,)
    ],
    "SELECT id, CASE opened WHEN '09:00:00+00' THEN 'a' ELSE 'b' END AS c FROM s.places "
    "ORDER BY id": [(1, "b"), (2, "a"), (3, "b"), (4, "b")],
    "SELECT DISTINCT opened AS o FROM s.places WHERE id < 3 ORDER BY opened": [
        ("09:00:00+00",),
        ("12:00:00+00",),
    ],
    "SELECT max(opened) AS m, count(DISTINCT opened) AS n FROM s.places": [("12:00:00+00", 2)],
    "SELECT id, lag(opened) OVER (ORDER BY id) AS o FROM s.places ORDER BY id LIMIT 2": [
        (1, None),
        (2, "12:00:00+00"),
    ],
}


@pytest.mark.parametrize("sql", list(_ANSWERED))
def test_a_carried_column_answers_beside_its_type_and_beside_text(sql: str):
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        con.execute("CREATE TABLE s.places (id INTEGER, geom_a VARCHAR, opened TIMETZ)")
        con.execute("CREATE TABLE s.marks (id INTEGER, geom_a VARCHAR, note VARCHAR)")
        con.execute(
            "INSERT INTO s.places VALUES (1, NULL, '12:00:00+00'), (2, NULL, '09:00:00+00'), "
            "(3, NULL, NULL), (4, NULL, '12:00:00+00')"
        )
        con.execute("INSERT INTO s.marks VALUES (1, NULL, '09:00:00+00'), (2, NULL, 'none')")
        assert con.execute(_duckdb(sql)).fetchall() == _ANSWERED[sql]


def test_a_choice_of_the_column_is_the_column():
    """A CASE that gives the column or NULL is of its type: a CTE hands it on unconverted."""
    written = _duckdb(
        "WITH p AS (SELECT id, CASE WHEN id > 0 THEN geom_a END AS g FROM s.places) "
        "SELECT p.id, p.g FROM p WHERE ST_Intersects(p.g, ST_Point(1, 2))"
    )
    assert written.count("ST_ASTEXT") == 1
    assert 'SELECT p.id, ST_ASTEXT(p.g) AS "g" FROM p' in written


def test_a_column_compared_with_a_string_is_compared_as_text_where_the_type_takes_none():
    """Trino compares no TIME WITH TIME ZONE with a varchar."""
    marked = _marked("SELECT id FROM s.places WHERE opened = '12:00:00+00'", governed=True)
    form = transpile(marked, "trino", generated=False).split(" WHERE ")[1]
    assert "CAST(places.opened AS VARCHAR)" in form


def _on_replicas(sql: str, *tables: str) -> str:
    routes = ReplicaRoutes(
        routes={
            (None, "s", name): ReplicaRoute(
                source_id="pg", table_name=name, target=("store", "replicas", f"pg__{name}")
            )
            for name in tables
        }
    )
    return address_replicas(_marked(sql, governed=True), routes).lower()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT geom_a FROM s.places WHERE id IN (SELECT id FROM s.marks)",
        "WITH p AS (SELECT id, geom_a FROM s.places) SELECT geom_a FROM p "
        "WHERE id IN (SELECT id FROM s.marks)",
        "WITH p(i, g) AS (SELECT id, geom_a FROM s.places) SELECT g FROM p "
        "WHERE i IN (SELECT id FROM s.marks)",
        "SELECT * FROM (SELECT * FROM s.places) x WHERE x.id IN (SELECT id FROM s.marks)",
        "SELECT u.g FROM (SELECT geom_a AS g FROM s.places UNION ALL SELECT geom_a FROM s.places) u "
        "WHERE EXISTS (SELECT 1 FROM s.marks)",
    ],
    ids=["governed", "cte", "column-list", "star", "union"],
)
def test_a_replicas_text_is_read_as_it_is_beside_a_live_table(sql: str):
    """The marker stands outside what hands the column on: it is a replica's by the table it is
    of, whichever way it comes."""
    assert "pg__places" in _on_replicas(sql, "places")
    assert READ_MARKER not in _on_replicas(sql, "places")
    assert READ_MARKER in _on_replicas(sql, "marks")
