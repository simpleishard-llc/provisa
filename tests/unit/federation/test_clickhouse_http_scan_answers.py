# Copyright (c) 2026 Kenneth Stott
# Canary: f14976ce-6420-48f0-81e8-d2cfcbb5eb02
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-899: a statement over live ClickHouse reads answers what it answers over the tables.

Each statement runs in DuckDB twice: over the tables themselves, and rewritten, with every
ClickHouse read answered by the query its URL carries over the same rows. Nothing contacts a server.
"""

# Requirements: REQ-899, REQ-039

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest

from provisa.federation.clickhouse_http_scan import ClickHouseRelation, ClickHouseScanError
from tests.sql_text import clickhouse_rewrite as rewrite

# -- the columns a join or a group's alias reads ----------------------------------------------------

_ROWS = {
    "zones": (("id", "kind"), "(1, 'a'), (2, 'b'), (5, 'b')"),
    "tags": (("kind", "id", "note"), "('x', 1, 'n1'), ('b', 2, 'n2'), ('y', 5, 'b')"),
    "ev": (
        ("id", "ts", "kind", "meta"),
        "(1, 1, 'b', {'k': 'a'}), (1, 2, 'a', {'k': 'b'}), (2, 1, 'a', {'k': 'b'}), "
        "(5, 3, 'b', {'k': 'a'})",
    ),
    "bad": (("id", "ts", "m"), "(1, 1, 'q'), (2, 1, 'q')"),
}
# (DuckDB type, ClickHouse type); ``m`` has no Parquet mapping, so no read may name it.
_TYPES = {
    "id": ("INT", "Int32"),
    "ts": ("INT", "Int32"),
    "meta": ("STRUCT(k VARCHAR)", "Tuple(k String)"),
    "m": ("VARCHAR", "Map(String, UUID)"),
}
_TEXT = ("VARCHAR", "String")
_JOINED = {
    ("ch", "s", name): ClickHouseRelation(
        "http://ch.example:8123",
        "s",
        name,
        tuple((c, _TYPES.get(c, _TEXT)[1]) for c in columns),
        (),
    )
    for name, (columns, _) in _ROWS.items()
}


def _queries(sql: str) -> list[str]:
    """The query each ClickHouse read of the rewritten ``sql`` carries, less its FORMAT."""
    out = rewrite(sql, None, _JOINED, deadline_s=None) or ""
    urls = re.findall(r"read_parquet\('([^']+)'\)", out, flags=re.I)
    return [
        parse_qs(urlparse(url).query)["query"][0].removesuffix(" FORMAT Parquet") for url in urls
    ]


def _answered(sql: str) -> tuple[list[tuple], list[tuple]]:
    """What ``sql`` answers over the tables themselves, and what it answers once rewritten, each
    ClickHouse read answered by the query its URL carries over the same rows."""
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS ch")
        con.execute("USE ch")
        con.execute("CREATE SCHEMA s")
        for name, (columns, rows) in _ROWS.items():
            typed = ", ".join(f"{c} {_TYPES.get(c, _TEXT)[0]}" for c in columns)
            con.execute(f"CREATE TABLE s.{name}({typed})")
            con.execute(f"INSERT INTO s.{name} VALUES {rows}")
        out = rewrite(sql, None, _JOINED, deadline_s=None)
        assert out is not None

        def read(url: re.Match[str]) -> str:
            query = parse_qs(urlparse(url[1]).query)["query"][0]
            return f"({query.removesuffix(' FORMAT Parquet')})"

        read_here = re.sub(r"read_parquet\('([^']+)'\)", read, out, flags=re.I)
        return sorted(con.execute(sql).fetchall()), sorted(con.execute(read_here).fetchall())


_OWN = "(VALUES (1, 'x'), (2, 'b'), (5, 'y')) AS o(id, kind)"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT z.id FROM ch.s.zones AS z NATURAL JOIN ch.s.tags AS t",
        f"SELECT o.id FROM {_OWN} NATURAL JOIN ch.s.zones AS z",
        "SELECT count(*) FROM ch.s.zones AS z NATURAL JOIN ch.s.tags AS t",
        "SELECT z.id FROM ch.s.zones AS z NATURAL LEFT JOIN ch.s.tags AS t WHERE t.note = 'n2'",
        f"SELECT o.id FROM {_OWN} WHERE o.id IN "
        "(SELECT z.id FROM ch.s.zones AS z NATURAL JOIN ch.s.tags AS t)",
        f"SELECT g.id FROM ({_OWN} NATURAL JOIN ch.s.zones AS z) AS g",
        f"SELECT o.id FROM {_OWN} NATURAL JOIN ({_OWN.replace(' o(', ' p(')} "
        "JOIN ch.s.zones AS z USING (id, kind))",
        "SELECT z.id FROM ch.s.zones AS z JOIN ch.s.tags AS t USING (id, kind)",
    ],
)
def test_a_join_on_shared_names_reads_every_shared_column(sql):
    plain, rewritten = _answered(sql)
    assert rewritten == plain


def test_a_natural_join_elsewhere_leaves_the_projection_narrow():
    sql = "SELECT o.id FROM (SELECT t.id FROM ch.s.tags AS t) AS o NATURAL JOIN pg.s.orders AS p"
    assert _queries(sql) == ['SELECT "id" FROM "s"."tags"']


@pytest.mark.parametrize(
    "read",
    [
        "SELECT g.note FROM {group} AS g",
        "SELECT G.note FROM {group} AS g",
        "SELECT g.* FROM {group} AS g",
        "SELECT * FROM {group} AS g",
        "SELECT * FROM {group}",
        f"SELECT * FROM {_OWN} JOIN (SELECT 2 AS k) AS k JOIN ch.s.tags AS t ON t.id = k.k "
        "ON o.id = k.k",
        "SELECT g FROM {group} AS g",
        "SELECT g.d FROM {group} AS g(a, b, c, d)",
        "SELECT h.note FROM ({group} AS g JOIN (SELECT 2 AS n) AS n ON n.n = 2) AS h",
    ],
)
def test_a_column_named_through_a_groups_alias_is_read(read):
    group = "((SELECT 2 AS k, 'b' AS w) AS o JOIN ch.s.tags AS t ON t.id = o.k)"
    plain, rewritten = _answered(read.format(group=group))
    assert rewritten == plain


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT t.c FROM ch.s.tags AS t(a, b, c) WHERE t.c = 'n2'",
        "SELECT t.kind FROM ch.s.tags AS t(note, id, kind) WHERE t.note = 'b'",
        f"SELECT o.id, t.b FROM {_OWN} JOIN ch.s.tags AS t(note, b) ON t.b = o.id AND t.note = 'b'",
    ],
)
def test_a_table_under_other_column_names_is_read_by_them(sql):
    plain, rewritten = _answered(sql)
    assert rewritten == plain
    assert len(plain) == 1


# -- a derived table under other column names --------------------------------------------------------

_TAGS = "(SELECT t.id, t.note, t.kind FROM ch.s.tags AS t)"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT t.id FROM {_TAGS} AS t(id, kind) WHERE t.kind = 'b'",
        "SELECT tags.id FROM (SELECT id, note, kind FROM ch.s.tags) AS tags(id, kind) "
        "WHERE tags.kind = 'b'",
        f"SELECT t.id FROM {_TAGS} AS t(id, kind) JOIN ch.s.zones AS z ON z.id = t.id "
        "AND t.kind = 'b'",
        f"SELECT o.id FROM {_OWN} WHERE o.id IN "
        f"(SELECT t.id FROM {_TAGS} AS t(id, kind) WHERE t.kind = 'b')",
        f"SELECT t.id FROM {_TAGS} AS t(id, kind, note) WHERE t.kind = 'b'",
        f"SELECT t.id FROM (SELECT t.id, t.kind FROM {_TAGS} AS t(id, kind)) AS t "
        "WHERE t.kind = 'b'",
        f"SELECT g.a FROM ({_TAGS} AS t JOIN (SELECT 5 AS k) AS k ON t.id = k.k) AS g(a, b, c, d) "
        "WHERE g.b = 'b'",
        f"SELECT g.id FROM ({_TAGS} AS t JOIN (SELECT 5 AS k) AS k ON t.id = k.k) AS g(id, kind) "
        "WHERE g.kind = 'b'",
    ],
)
def test_a_derived_table_under_other_column_names_is_read_by_them(sql):
    plain, rewritten = _answered(sql)
    assert rewritten == plain == [(5,)]


def test_the_columns_of_a_derived_table_in_a_named_join_are_read():
    plain, rewritten = _answered(
        f"SELECT g.* FROM ({_TAGS} AS t JOIN (SELECT 5 AS k) AS k ON t.id = k.k) AS g"
    )
    assert rewritten == plain == [(5, "b", "y", 5)]


# -- rows picked before the conditions apply ---------------------------------------------------------

_AT = "(VALUES (1, 5), (2, 5), (5, 5)) AS o(id, ts)"
_EV = "(SELECT e.id, e.ts, e.kind FROM ch.s.ev AS e) AS e"
_NEAREST = "ON o.id = e.id AND o.ts >= e.ts"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT o.id FROM {_AT} ASOF JOIN ch.s.ev AS e {_NEAREST} WHERE e.kind = 'b'",
        f"SELECT o.id FROM {_AT} ASOF LEFT JOIN ch.s.ev AS e {_NEAREST} WHERE e.kind = 'b'",
        f"SELECT o.id FROM {_AT} ASOF JOIN {_EV} {_NEAREST} WHERE e.kind = 'b'",
        f"SELECT o.id FROM {_AT} ASOF JOIN ch.s.ev AS e {_NEAREST} "
        "JOIN (SELECT 1 AS n) AS n ON e.kind = 'b'",
        f"SELECT o.id FROM {_AT} POSITIONAL JOIN (SELECT z.id, z.kind FROM ch.s.zones AS z) AS z "
        "WHERE z.kind = 'b' AND o.id = 5",
        f"SELECT o.id FROM {_AT} POSITIONAL JOIN ch.s.zones AS z WHERE z.kind = 'b' AND o.id = 5",
        "SELECT z.id FROM (SELECT 1 AS n) AS n JOIN ch.s.zones AS z ASOF JOIN ch.s.ev AS e "
        "ON z.id = e.id AND z.id + 5 >= e.ts ON true WHERE e.kind = 'b'",
    ],
)
def test_a_condition_applies_after_an_asof_or_positional_join(sql):
    plain, rewritten = _answered(sql)
    assert rewritten == plain == [(5,)]


def test_a_row_rule_under_an_asof_join_is_carried():
    ruled = "(SELECT e.id, e.ts FROM ch.s.ev AS e WHERE e.kind = 'b') AS e"
    sql = f"SELECT o.id, e.ts FROM {_AT} ASOF JOIN {ruled} {_NEAREST}"
    assert _queries(sql) == ['SELECT "id", "ts", "kind" FROM "s"."ev" WHERE "kind" = \'b\'']
    plain, rewritten = _answered(sql)
    assert rewritten == plain


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT z.id FROM ch.s.zones AS z TABLESAMPLE 0 ROWS",
        "SELECT z.id FROM ch.s.zones AS z TABLESAMPLE 0 ROWS WHERE z.kind = 'b'",
        "SELECT zones.id FROM ch.s.zones TABLESAMPLE 0 ROWS WHERE zones.kind = 'b'",
        "SELECT z.id FROM (SELECT z.id, z.kind FROM ch.s.zones AS z) AS z TABLESAMPLE 0 ROWS "
        "WHERE z.kind = 'b'",
        "SELECT z.id FROM (SELECT z.id, z.kind FROM ch.s.zones AS z TABLESAMPLE 0 ROWS) AS z "
        "WHERE z.kind = 'b'",
        "SELECT z.id FROM (SELECT z.id, z.kind FROM ch.s.zones AS z USING SAMPLE 0 ROWS) AS z "
        "WHERE z.kind = 'b'",
        "SELECT z.id FROM ch.s.zones AS z WHERE z.kind = 'b' USING SAMPLE 0 ROWS",
    ],
)
def test_a_sample_is_of_the_tables_rows(sql):
    plain, rewritten = _answered(sql)
    assert rewritten == plain == []
    (query,) = _queries(sql)
    assert " WHERE " not in query


def test_a_sample_is_kept_where_a_column_is_cast_back():
    rel = ClickHouseRelation("http://h:8123", "s", "u", (("u", "UUID"),), ())
    sql = "SELECT x.u FROM ch.s.u AS x TABLESAMPLE 0 ROWS"
    out = rewrite(sql, None, {("ch", "s", "u"): rel}, deadline_s=None) or ""
    assert "TABLESAMPLE" in out and "CAST" in out
    local = re.sub(r"read_parquet\('[^']+'\)", "(SELECT uuid()::VARCHAR AS u)", out, flags=re.I)
    assert duckdb.sql(local).fetchall() == []


# -- a read is only as wide as its own scope makes it ------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "query"),
    [
        (
            f"SELECT o.id FROM {_AT} ASOF JOIN ch.s.bad AS e {_NEAREST}",
            'SELECT "id", "ts" FROM "s"."bad"',
        ),
        (
            f"SELECT o.id FROM {_AT} ASOF JOIN (SELECT e.id, e.ts, e.m FROM ch.s.bad AS e) AS e "
            f"{_NEAREST}",
            'SELECT "id", "ts" FROM "s"."bad"',
        ),
        (
            "SELECT t0.id FROM ch.s.bad AS t0 "
            "WHERE EXISTS (SELECT t0.* FROM (SELECT 1 AS x) AS t0)",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "SELECT t0.id FROM (SELECT t0.id, t0.m FROM ch.s.bad AS t0) AS t0 "
            "WHERE EXISTS (SELECT T0.* FROM (SELECT 1 AS x) AS t0)",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "SELECT t0.id FROM ch.s.bad AS t0 WHERE EXISTS (SELECT t0 FROM (SELECT 1 AS x) AS t0)",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "WITH a AS (SELECT t0.* FROM (SELECT 1 AS x) AS t0) "
            "SELECT t0.id FROM ch.s.bad AS t0, a",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "SELECT g.id FROM (ch.s.bad AS b JOIN (SELECT 1 AS k) AS k ON k.k = b.id) AS g "
            "WHERE EXISTS (SELECT g.m FROM (SELECT 1 AS m) AS g)",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "SELECT b.id FROM ch.s.bad AS b JOIN (SELECT 1 AS id) AS m ON m.id = b.id",
            'SELECT "id" FROM "s"."bad"',
        ),
        (
            "SELECT g.id FROM ((SELECT b.id, b.m FROM ch.s.bad AS b) AS b "
            "JOIN (SELECT 1 AS k) AS k ON k.k = b.id) AS g",
            'SELECT "id" FROM "s"."bad"',
        ),
        ("SELECT t.a FROM ch.s.bad AS t(a)", 'SELECT "id" FROM "s"."bad"'),
        ("SELECT t.a FROM ch.s.bad AS t(a, b)", 'SELECT "id", "ts" FROM "s"."bad"'),
        ("SELECT t.a FROM ch.s.bad AS t(a) WHERE t.ts = 1", 'SELECT "id", "ts" FROM "s"."bad"'),
        ("SELECT count(b.*) FROM ch.s.bad AS b", 'SELECT "id" FROM "s"."bad"'),
        ("SELECT count(*) FROM ch.s.bad AS b", 'SELECT "id" FROM "s"."bad"'),
    ],
)
def test_a_read_is_as_narrow_as_its_own_scope(sql, query):
    assert _queries(sql) == [query]
    plain, rewritten = _answered(sql)
    assert rewritten == plain


def test_a_natural_join_reads_a_column_with_no_mapping_and_so_is_refused():
    with pytest.raises(ClickHouseScanError, match="'m'"):
        _queries("SELECT o.id FROM (SELECT 1 AS id) AS o NATURAL JOIN ch.s.bad AS b")


# -- a star, COLUMNS and a struct's field ------------------------------------------------------------

_ZONES = "(SELECT z.id, z.kind FROM ch.s.zones AS z) AS z"


@pytest.mark.parametrize("zones", ["ch.s.zones AS z", _ZONES])
@pytest.mark.parametrize(
    "outputs", ["*", "z.*", "COLUMNS(*)", "COLUMNS(z.*)", "COLUMNS('id|kind')", "COLUMNS(Z.*)"]
)
def test_every_column_a_natural_joins_derived_table_gives_is_read(outputs, zones):
    plain, rewritten = _answered(
        f"SELECT o.id FROM {_OWN} NATURAL JOIN (SELECT {outputs} FROM {zones}) AS q"
    )
    assert rewritten == plain == [(2,)]


@pytest.mark.parametrize("zones", ["ch.s.zones AS z", _ZONES])
def test_columns_in_a_function_reads_every_column(zones):
    plain, rewritten = _answered(f"SELECT struct_pack(*COLUMNS(*)) FROM {zones} WHERE z.id = 2")
    assert rewritten == plain == [({"id": 2, "kind": "b"},)]


@pytest.mark.parametrize("zones", ["ch.s.zones AS z", _ZONES])
@pytest.mark.parametrize(
    "columns", ["*", "'id|kind'", "['id', 'kind']", "lambda c: c <> 'x'", "z.*"]
)
def test_a_count_of_columns_reads_every_column(columns, zones):
    plain, rewritten = _answered(f"SELECT count(COLUMNS({columns})) FROM {zones}")
    assert rewritten == plain == [(3, 3)]


@pytest.mark.parametrize(
    "ev",
    [
        "ch.s.ev AS e",
        "(SELECT e.id, e.kind, e.meta FROM ch.s.ev AS e) AS e",
        "(SELECT e.id, e.kind, e.meta FROM (SELECT e.id, e.kind, e.meta FROM ch.s.ev AS e) AS e)"
        " AS e",
    ],
)
@pytest.mark.parametrize("field", ["meta.k", "e.meta.k", "META.K", "meta['k']", "(e.meta).k"])
@pytest.mark.parametrize("around", ["o", "meta"])
def test_a_structs_field_is_read_of_the_nearest_table_that_holds_it(field, ev, around):
    own = f"(SELECT o.id AS oid, {{'k': 'b'}} AS meta, 'b' AS k FROM {_OWN}) AS {around}"
    plain, rewritten = _answered(
        f"SELECT oid FROM {own} "
        f"WHERE EXISTS (SELECT 1 FROM {ev} WHERE e.id = oid AND {field} = 'b')"
    )
    assert rewritten == plain == [(1,), (2,)]


def test_a_structs_field_in_a_derived_tables_own_condition_is_read():
    chain = (
        "(SELECT e.id FROM (SELECT e.id, e.meta FROM ch.s.ev AS e) AS e WHERE e.meta.k = 'b') AS e"
    )
    plain, rewritten = _answered(f"SELECT e.id FROM {chain}")
    assert rewritten == plain == [(1,), (2,)]


def test_the_field_of_an_unnamed_tables_struct_is_read():
    plain, rewritten = _answered("SELECT ev.id FROM ch.s.ev WHERE meta.k = 'b'")
    assert rewritten == plain == [(1,), (2,)]
