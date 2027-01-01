# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e5b17-6a0d-4f82-b7c1-95d2ea48f360
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A name in a condition of a FROM with a parenthesised join group reads what PostgreSQL reads of it
as written, or is refused by name: a rule whose group reads a name it does not give is refused at
its save and on read, and ClickHouse refuses a statement it would read another way (REQ-039,
REQ-263). A code source's function is asked for every column of a joined table (REQ-2100)."""

# Requirements: REQ-039, REQ-263, REQ-2100

from __future__ import annotations

from collections import Counter

import psycopg
import pyarrow as pa
import pytest
import sqlglot
import sqlglot.expressions as exp

import tests.unit.test_rule_names_review_11 as governed
from provisa.codehost import residual
from provisa.compiler import stage2
from provisa.compiler.join_groups import groups_flattened, put_in_place
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.executor.command_localize import localize_commands
from tests.embedded_pg import own_database
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_join_groups_on_engines as engines
from tests.unit.rule_naming_fixture import PLAIN_NAMING

pg, clickhouse, _registered = engines.pg, engines.clickhouse, engines._registered

_READ = engines._READ
_TRIPS = "SELECT id, fare FROM s.trips"
_D = "(SELECT id FROM s.zones)"

# --- a name the group does not give ----------------------------------------------------------- #

# A FROM whose group reads the row's trip beside a relation of the same name.
_QUALIFIED = [
    "s.trips JOIN (s.zones a JOIN s.zones b ON b.id = a.id AND trips.id = 2) ON trips.id = a.id",
    f"s.trips JOIN ({_D} a JOIN {_D} b ON b.id = a.id AND trips.id = 2) ON trips.id = a.id",
    "s.trips CROSS JOIN (s.zones a JOIN s.zones b ON b.id = a.id AND trips.id = 2)",
    f"s.trips CROSS JOIN ({_D} a JOIN {_D} b ON b.id = a.id AND trips.id = 2)",
    "s.trips, (s.zones a JOIN s.zones b ON b.id = a.id AND trips.id = 2)",
    f"s.trips, ({_D} a JOIN {_D} b ON b.id = a.id AND trips.id = 2)",
    f"s.zones trips JOIN ({_D} a JOIN {_D} b ON b.id = a.id AND trips.id = 2) ON trips.id = a.id",
    "(s.zones a JOIN s.zones b ON b.id = a.id AND trips.id = 2) JOIN s.trips ON trips.id = a.id",
    "s.trips JOIN (s.zones a JOIN (s.zones b JOIN s.zones c ON c.id = b.id AND trips.id = 2)"
    " ON b.id = a.id) ON trips.id = a.id",
]
_BARE = [
    f"s.trips JOIN ({_D} a JOIN {_D} b ON b.id = a.id AND fare = 20) ON trips.id = a.id",
    f"s.trips x CROSS JOIN ({_D} a JOIN {_D} b ON b.id = a.id AND fare = 20)",
]


def _governed_write(write: str, rule: str) -> exp.Expr:
    """The write ``write`` on ``s.trips`` under the row rule ``rule``, as an engine is sent it."""
    held = governed._orders_gov(rule, ("id", "fare"))
    held.table_map, held.full_names, held.all_columns = {}, {}, {}
    for number, (table, columns) in enumerate(source._REGISTERED.items(), 1):
        held.table_map |= {f"s.{table}": number, table: number}
        held.full_names[number] = ("s", table)
        held.all_columns[number] = columns
    return engines._view(
        stage2.apply_governance(sqlglot.parse_one(write, read="postgres"), held, session_vars={})
    )


@pytest.fixture(scope="module")
def written(embedded_postgres):
    """The trips a write leaves on PostgreSQL; the write is undone."""
    with (
        own_database(embedded_postgres, "join_group_names") as name,
        psycopg.connect(embedded_postgres.dsn(name), autocommit=True) as conn,
    ):
        for statement in engines._SQL:
            conn.execute(statement.encode())

        def left(write: str) -> list[tuple]:
            with conn.transaction(force_rollback=True):
                conn.execute(write.encode())
                return engines._sorted(conn.execute(_TRIPS.encode()).fetchall())

        yield left


@pytest.mark.parametrize("negated", ["", "NOT "])
@pytest.mark.parametrize("given", [*_QUALIFIED, *_BARE])
async def test_a_rule_whose_group_reads_a_name_it_does_not_give_is_refused(
    monkeypatch, pg, given, negated
):
    rule = f"{negated}EXISTS (SELECT 1 FROM {given})"
    assert pg(f"{_READ} WHERE {rule}") == ([(1,), (3,), (5,)] if negated else [(2,)])
    said = "fare" if given in _BARE else "trips.id"
    why = f"'{said}', in an ON of a parenthesised join, is qualified by none of the tables"
    tables = source._served(rule, None).tables
    refused = validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)
    assert refused is not None and why in refused
    with pytest.raises(RuleNameUnanswered, match=why):
        await source._physical(monkeypatch, _READ, rule)


@pytest.mark.parametrize("write", ["DELETE FROM s.trips", "UPDATE s.trips SET fare = 0"])
@pytest.mark.parametrize("given", _QUALIFIED)
def test_a_write_under_such_a_rule_is_refused(given, write):
    with pytest.raises(RuleNameUnanswered, match="in an ON of a parenthesised join"):
        _governed_write(write, f"EXISTS (SELECT 1 FROM {given})")


@pytest.mark.parametrize("given", _QUALIFIED)
def test_a_views_group_reads_the_row_around_or_is_refused(pg, clickhouse, given):
    sql = f"{_READ} WHERE EXISTS (SELECT 1 FROM {given})"
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert read == {"postgres": [(2,)], "duckdb": [(2,)], "clickhouse": "refused"} and pg(sql) == [
        (2,)
    ]
    write = source._written(engines._view(sql.replace("SELECT id", "DELETE", 1)), "duckdb")
    assert engines._duckdb(write, _READ) == [(1,), (3,), (5,)]


_CTES = (
    "WITH w AS (SELECT id, fare FROM s.trips), a AS (SELECT id FROM s.zones),"
    " b AS (SELECT id AS k FROM s.zones) SELECT w.id FROM w WHERE EXISTS (SELECT 1 FROM "
)


@pytest.mark.parametrize(
    "given",
    [
        "w JOIN (a JOIN b ON b.k = a.id AND w.id = 2) ON w.id = a.id",
        "w CROSS JOIN (a JOIN b ON b.k = a.id AND w.id = 2)",
        "w, (a JOIN b ON b.k = a.id AND w.id = 2)",
    ],
)
async def test_a_statements_group_reads_the_row_around_or_is_refused(
    monkeypatch, pg, clickhouse, given
):
    physical = await source._physical(monkeypatch, f"{_CTES}{given})")
    read = engines._reads(physical, pg, clickhouse)
    assert read == {"postgres": [(2,)], "duckdb": [(2,)], "clickhouse": "refused"}


@pytest.mark.parametrize(
    "on",
    [
        "s.zones.id = y.id AND s.zones.name = 'b'",
        "zones.id = y.id AND EXISTS (SELECT 1 FROM s.zones z WHERE z.id = y.id AND z.name = 'b')",
        "zones.id = Y.id AND \"zones\".name = 'b'",
    ],
)
async def test_a_rules_group_that_names_its_own_tables_is_read(monkeypatch, pg, on):
    rule = (
        f"id IN (SELECT y.id FROM s.trips t JOIN (s.zones JOIN s.trips y ON {on}) ON t.id = y.id)"
    )
    tables = source._served(rule, None).tables
    assert validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING) is None
    physical = await source._physical(monkeypatch, _READ, rule)
    for read in (
        pg(source._written(physical.copy(), "postgres")),
        engines._duckdb(source._written(physical.copy(), "duckdb")),
    ):
        assert read == pg(f"{_READ} WHERE {rule}") == [(2,), (5,)]


# --- a name in a query inside a group's condition ----------------------------------------------- #

# The row's trip, read in a query of the condition that reads a relation of its name where
# PostgreSQL does not show it to the name.
_IN_A_DERIVED_TABLE = "EXISTS (SELECT 1 FROM (SELECT 1 AS o WHERE trips.id = 2) d, s.trips)"
_IN_A_CTE = "EXISTS (WITH c AS (SELECT 1 AS o WHERE trips.id = 2) SELECT 1 FROM c, s.trips)"
_BEFORE_A_JOIN = (
    "EXISTS (SELECT 1 FROM s.zones z JOIN s.zones y ON y.id = z.id AND trips.id = 2"
    " JOIN s.trips ON trips.id = z.id)"
)
_BEFORE_A_COMMA = (
    "EXISTS (SELECT 1 FROM s.zones z JOIN s.zones y ON y.id = z.id AND trips.id = 2, s.trips)"
)
_AFTER_A_COMMA = (
    "EXISTS (SELECT 1 FROM s.trips, s.zones z JOIN s.zones y ON y.id = z.id AND trips.id = 2)"
)
_IN_AN_INNER_GROUP = (
    "EXISTS (SELECT 1 FROM s.trips JOIN (s.zones z JOIN s.zones y ON y.id = z.id AND trips.id = 2)"
    " ON true)"
)


def _beside(condition: str, first: str = "s.trips JOIN", on: str = " ON trips.id = a.id") -> str:
    return f"{first} (s.zones a JOIN s.zones b ON b.id = a.id AND {condition}){on}"


_NESTED = {
    "a derived table": _beside(_IN_A_DERIVED_TABLE),
    "a derived table, cross join": _beside(_IN_A_DERIVED_TABLE, "s.trips CROSS JOIN", ""),
    "a derived table, a zone named trips": _beside(_IN_A_DERIVED_TABLE, "s.zones trips JOIN"),
    "a cte": _beside(_IN_A_CTE),
    "an on before a join": _beside(_BEFORE_A_JOIN),
    "an on before a comma": _beside(_BEFORE_A_COMMA),
    "an on after a comma": _beside(_AFTER_A_COMMA),
    "an inner group": _beside(_IN_AN_INNER_GROUP),
}
_NESTED_CASES = pytest.mark.parametrize("given", list(_NESTED.values()), ids=list(_NESTED))


@pytest.mark.parametrize("negated", ["", "NOT "])
@_NESTED_CASES
async def test_a_rule_that_reads_the_row_in_a_query_of_a_groups_condition_is_refused(
    monkeypatch, pg, given, negated
):
    rule = f"{negated}EXISTS (SELECT 1 FROM {given})"
    assert pg(f"{_READ} WHERE {rule}") == ([(1,), (3,), (5,)] if negated else [(2,)])
    why = "'trips.id', in an ON of a parenthesised join, is qualified by none of the tables"
    tables = source._served(rule, None).tables
    refused = validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)
    assert refused is not None and why in refused
    with pytest.raises(RuleNameUnanswered, match=why):
        await source._physical(monkeypatch, _READ, rule)


@pytest.mark.parametrize("write", ["DELETE FROM s.trips", "UPDATE s.trips SET fare = 0"])
@_NESTED_CASES
def test_a_write_under_a_rule_that_reads_the_row_there_is_refused(given, write):
    with pytest.raises(RuleNameUnanswered, match="in an ON of a parenthesised join"):
        _governed_write(write, f"EXISTS (SELECT 1 FROM {given})")


@_NESTED_CASES
def test_a_view_that_reads_the_row_there_reads_it_or_is_refused(pg, clickhouse, given):
    sql = f"{_READ} WHERE EXISTS (SELECT 1 FROM {given})"
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert (read["postgres"], read["clickhouse"]) == ([(2,)], "refused")


@pytest.mark.parametrize(
    ("condition", "kept"),
    [
        ("EXISTS (SELECT 1 FROM s.trips WHERE trips.id = b.id)", [(1,), (2,), (5,)]),
        (
            "EXISTS (SELECT 1 FROM s.zones z JOIN s.trips ON trips.id = z.id AND z.id = b.id"
            " AND trips.fare = 20)",
            [(2,)],
        ),
        (
            "EXISTS (SELECT 1 FROM s.trips WHERE EXISTS"
            " (SELECT 1 FROM (SELECT 1 AS o WHERE trips.id = b.id AND trips.fare = 20) d))",
            [(2,)],
        ),
        (
            "EXISTS (SELECT 1 FROM s.trips CROSS JOIN LATERAL"
            " (SELECT 1 AS o WHERE trips.id = b.id AND trips.fare = 20) l)",
            [(2,)],
        ),
        (
            "EXISTS (SELECT 1 FROM s.trips, s.zones z CROSS JOIN LATERAL"
            " (SELECT 1 AS o WHERE trips.id = b.id AND trips.fare = 20) l)",
            [(2,)],
        ),
    ],
    ids=["where", "on", "a query deeper", "lateral", "lateral after a comma"],
)
async def test_a_query_of_a_groups_condition_reads_its_own_relations(
    monkeypatch, pg, condition, kept
):
    rule = (
        "id IN (SELECT t.id FROM s.trips t JOIN (s.zones a JOIN s.zones b ON b.id = a.id"
        f" AND {condition}) ON a.id = t.id)"
    )
    tables = source._served(rule, None).tables
    assert validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING) is None
    physical = await source._physical(monkeypatch, _READ, rule)
    read = (
        pg(source._written(physical.copy(), "postgres")),
        engines._duckdb(source._written(physical.copy(), "duckdb")),
    )
    assert pg(f"{_READ} WHERE {rule}") == kept
    assert read == (kept, kept)


# --- a relation the rule reads under the table's own name --------------------------------------- #

_ROW_TWO = {
    "on": "s.kinds m JOIN s.zones trips ON s.trips.id = 2 AND m.zone_id = trips.id",
    "where": "s.kinds m JOIN s.zones trips ON m.zone_id = trips.id WHERE s.trips.id = 2",
    "one table, where": "s.zones trips WHERE trips.id = 2 AND s.trips.id = 2",
    "group, where": "(s.kinds m JOIN s.zones trips ON m.zone_id = trips.id) WHERE s.trips.id = 2",
    "group second, where": (
        "s.zones k JOIN (s.kinds m JOIN s.zones trips ON m.zone_id = trips.id)"
        " ON k.id = m.zone_id WHERE s.trips.id = 2"
    ),
    "aliased group, in its derived table": (
        "(s.kinds m JOIN (SELECT z.id FROM s.zones z WHERE z.id = s.trips.id AND z.id = 2) trips"
        " ON m.zone_id = trips.id) g"
    ),
    "aliased group, where": "(s.kinds m CROSS JOIN s.zones trips) g WHERE s.trips.id = 2",
    "names apart by letter case, where": (
        '(s.zones "Trips" JOIN s.kinds trips ON "Trips".id = 4 AND trips.zone_id = 5)'
        ' WHERE s.trips.id = 2 AND "Trips".id < trips.zone_id'
    ),
    "names apart by letter case in an aliased group, where": (
        '(s.zones "M" JOIN s.kinds m ON "M".id = 4 AND m.zone_id = 5) g WHERE s.trips.id = 2'
    ),
}
# A query that reads the row by its schema beside a zone of its name.
_IN_A_QUERY = "EXISTS (SELECT 1 FROM s.zones trips WHERE s.trips.id = 2)"
_IN_THE_GROUPS_ON = {
    "group": "(s.kinds m JOIN s.zones trips ON s.trips.id = 2 AND m.zone_id = trips.id)",
    "group second": (
        "s.zones k JOIN (s.kinds m JOIN s.zones trips ON s.trips.id = 2 AND m.zone_id = trips.id)"
        " ON k.id = m.zone_id"
    ),
    "names apart by letter case": (
        '(s.zones "Trips" JOIN s.kinds trips ON "Trips".id = 4 AND trips.zone_id = 5'
        " AND s.trips.id = 2) g"
    ),
    "names apart by letter case, neither the row's": (
        '(s.zones "M" JOIN s.kinds m ON "M".id = m.zone_id AND m.zone_id = 1 AND s.trips.id = 2) g'
    ),
    "a query in the on, its table beside": (
        "s.trips JOIN (s.kinds q JOIN s.kinds b ON q.zone_id = b.zone_id"
        f" AND {_IN_A_QUERY}) ON true"
    ),
}


@pytest.mark.parametrize("given", list(_ROW_TWO.values()), ids=list(_ROW_TWO))
async def test_the_row_named_by_schema_beside_a_relation_of_its_name(
    monkeypatch, pg, written, given
):
    rule = f"EXISTS (SELECT 1 FROM {given})"
    assert pg(f"{_READ} WHERE {rule}") == [(2,)]
    physical = await source._physical(monkeypatch, _READ, rule)
    assert pg(source._written(physical.copy(), "postgres")) == [(2,)]
    assert engines._duckdb(source._written(physical.copy(), "duckdb")) == [(2,)]
    for write, after in (
        ("DELETE FROM s.trips", [(1, 10), (3, 30), (5, 2)]),
        ("UPDATE s.trips SET fare = 0", [(1, 10), (2, 0), (3, 30), (5, 2)]),
    ):
        physical = _governed_write(write, rule)
        assert written(source._written(physical.copy(), "postgres")) == after
        assert engines._duckdb(source._written(physical.copy(), "duckdb"), _TRIPS) == after


@pytest.mark.parametrize("given", list(_IN_THE_GROUPS_ON.values()), ids=list(_IN_THE_GROUPS_ON))
async def test_the_row_named_by_schema_in_a_groups_condition_is_refused(monkeypatch, pg, given):
    rule = f"EXISTS (SELECT 1 FROM {given})"
    assert pg(f"{_READ} WHERE {rule}") == [(2,)]
    why = "'s.trips.id', in an ON of a parenthesised join, is qualified by none of the tables"
    tables = source._served(rule, None).tables
    refused = validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)
    assert refused is not None and why in refused
    with pytest.raises(RuleNameUnanswered, match=why):
        await source._physical(monkeypatch, _READ, rule)
    for write in ("DELETE FROM s.trips", "UPDATE s.trips SET fare = 0"):
        with pytest.raises(RuleNameUnanswered, match=why):
            _governed_write(write, rule)


# --- the row beside a relation of its name, with no name a group does not give ------------------ #

_BESIDE = {
    "a derived table, by schema": (
        "EXISTS (SELECT 1 FROM s.trips JOIN"
        " (SELECT z.id FROM s.zones z WHERE s.trips.id = 2) q ON true)"
    ),
    "a derived table, a zone named trips": (
        "EXISTS (SELECT 1 FROM s.zones trips JOIN"
        " (SELECT m.zone_id FROM s.kinds m WHERE trips.id = 2) q ON true)"
    ),
    "a derived table after a comma": (
        "EXISTS (SELECT 1 FROM s.trips, (SELECT z.id FROM s.zones z WHERE trips.id = 2) q)"
    ),
    "an on after a comma": (
        "EXISTS (SELECT 1 FROM s.trips, s.zones a JOIN s.zones b ON b.id = a.id AND trips.id = 2)"
    ),
    "a derived table in a group": (
        "EXISTS (SELECT 1 FROM s.trips JOIN (s.kinds m JOIN (SELECT z.id FROM s.zones z"
        " WHERE z.id = trips.id AND z.id = 2) k ON m.zone_id = k.id) ON true)"
    ),
    "a query in an on, no parentheses": (
        "EXISTS (SELECT 1 FROM s.trips, s.kinds q JOIN s.kinds b ON q.zone_id = b.zone_id"
        f" AND {_IN_A_QUERY})"
    ),
}


@pytest.mark.parametrize("name", _BESIDE)
async def test_the_row_beside_a_relation_of_its_name_is_read_and_written(
    monkeypatch, pg, clickhouse, written, name
):
    rule = _BESIDE[name]
    assert pg(f"{_READ} WHERE {rule}") == [(2,)]
    physical = await source._physical(monkeypatch, _READ, rule)
    assert pg(source._written(physical.copy(), "postgres")) == [(2,)]
    assert engines._duckdb(source._written(physical.copy(), "duckdb")) == [(2,)]
    # ClickHouse reads no name of the row around in a FROM: it refuses each, and answers none.
    with pytest.raises(RuntimeError, match="NOT_IMPLEMENTED|INVALID_JOIN_ON_EXPRESSION"):
        clickhouse(source._written(physical.copy(), "clickhouse"))
    for write, after in (
        ("DELETE FROM s.trips", [(1, 10), (3, 30), (5, 2)]),
        ("UPDATE s.trips SET fare = 0", [(1, 10), (2, 0), (3, 30), (5, 2)]),
    ):
        physical = _governed_write(write, rule)
        assert written(source._written(physical.copy(), "postgres")) == after
        assert engines._duckdb(source._written(physical.copy(), "duckdb"), _TRIPS) == after


async def test_a_table_under_an_alias_does_not_answer_the_name_of_one_around_it(
    monkeypatch, pg, clickhouse, written
):
    rule = (
        "(SELECT count(*) FROM s.trips WHERE EXISTS"
        " (SELECT 1 FROM s.trips v WHERE trips.id = 2)) > 1"
    )
    assert pg(f"{_READ} WHERE {rule}") == []
    read = engines._reads(await source._physical(monkeypatch, _READ, rule), pg, clickhouse)
    assert read == {"postgres": [], "duckdb": [], "clickhouse": []}
    for write in ("DELETE FROM s.trips", "UPDATE s.trips SET fare = 0"):
        physical = _governed_write(write, rule)
        every = pg(_TRIPS)
        assert written(source._written(physical.copy(), "postgres")) == every
        assert engines._duckdb(source._written(physical.copy(), "duckdb"), _TRIPS) == every


# --- a condition after a comma, on ClickHouse --------------------------------------------------- #

_AFTER_COMMA = "s.trips q, (s.zones a JOIN s.zones b ON b.id = a.id) JOIN s.zones c ON c.id = a.id"


@pytest.mark.parametrize(
    ("given", "on_clickhouse"),
    [
        (f"{_AFTER_COMMA} AND fare = 20", "refused"),
        (f"{_AFTER_COMMA} AND trips.fare = 20", "refused"),
        (f"{_AFTER_COMMA.replace('s.trips q', 's.trips')} AND trips.fare = 20", "refused"),
        (f"{_AFTER_COMMA.replace('b.id = a.id)', 'b.id = a.id) AS a')} AND fare = 20", "refused"),
        # the group stands before the comma
        (
            "(s.trips q JOIN s.zones a ON a.id = q.id), s.zones b JOIN s.zones c ON c.id = b.id"
            " AND fare = 20",
            "refused",
        ),
        # with no comma, a table joined under an alias answers to its own name too
        (
            "s.trips q JOIN (s.zones a JOIN s.zones b ON b.id = a.id) ON q.id = a.id"
            " AND trips.id = 2",
            "refused",
        ),
        # and so is the row around, wherever the statement names it
        (f"{_AFTER_COMMA} WHERE trips.fare = 20", "refused"),
        ("(s.trips q JOIN s.zones a ON a.id = q.id) WHERE trips.id = 2", "refused"),
        ("(s.trips q JOIN s.zones a ON a.id = q.id) GROUP BY q.id HAVING trips.id = 2", "refused"),
        (
            "(s.trips q JOIN s.zones a ON a.id = q.id) WHERE EXISTS"
            " (SELECT 1 FROM s.zones z WHERE trips.id = 2)",
            "refused",
        ),
        (
            "s.zones z JOIN (s.trips q JOIN (SELECT id AS k FROM s.zones) a ON a.k = q.id"
            " AND trips.id = 2) AS g ON g.id = z.id",
            "refused",
        ),
        (f"{_AFTER_COMMA.replace('s.trips q', 's.zones q')} WHERE trips.fare = 20", [(2,)]),
        (
            f"{_AFTER_COMMA.replace('s.trips q', 's.zones q')} AND c.name = 'b'"
            " WHERE q.id = a.id AND q.id = trips.id",
            [(2,), (5,)],
        ),
    ],
)
def test_a_condition_reads_what_its_own_join_shows_it_on_clickhouse(
    pg, clickhouse, given, on_clickhouse
):
    given = given.replace("AS a JOIN", "AS a(id, name, i, n) JOIN")
    sql = f"{_READ} WHERE EXISTS (SELECT 1 FROM {given})"
    wanted = pg(sql)
    assert wanted == ([(2,)] if on_clickhouse == "refused" else on_clickhouse)
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert read["postgres"] == wanted
    assert read["clickhouse"] == on_clickhouse


async def test_a_rules_condition_after_a_comma_is_refused_on_clickhouse(
    monkeypatch, pg, clickhouse
):
    rule = f"EXISTS (SELECT 1 FROM {_AFTER_COMMA} AND fare = 20)"
    physical = await source._physical(monkeypatch, _READ, rule)
    read = engines._reads(physical, pg, clickhouse)
    assert (read["postgres"], read["clickhouse"]) == ([(2,)], "refused")


@pytest.mark.parametrize("alias", ["", " AS g"])
def test_a_relation_named_as_a_table_beside_it_is_refused_on_clickhouse(pg, clickhouse, alias):
    group = "(s.trips q CROSS JOIN (SELECT id AS k FROM s.zones) x CROSS JOIN s.kinds trips)"
    sql = f"SELECT {'g' if alias else 'trips'}.kind FROM {group}{alias}"
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert read["postgres"] == read["duckdb"] == pg(sql) != []
    assert read["clickhouse"] == "refused"


def test_the_row_around_beside_its_own_table_is_refused_on_clickhouse(pg, clickhouse):
    correlated = f"{_AFTER_COMMA} AND c.name = 'b' WHERE q.id = a.id AND q.id = trips.id"
    sql = f"{_READ} WHERE EXISTS (SELECT 1 FROM {correlated})"
    named = (
        "WITH w AS (SELECT id FROM s.trips), b AS (SELECT id AS k FROM s.zones) SELECT w.id FROM w"
        " WHERE EXISTS (SELECT 1 FROM (w q JOIN b ON b.k = q.id) WHERE w.id = q.id)"
    )
    for text, rows in ((sql, [(2,), (5,)]), (named, [(1,), (2,), (5,)])):
        read = engines._reads(engines._view(text), pg, clickhouse)
        assert read == {"postgres": rows, "duckdb": rows, "clickhouse": "refused"}
        assert pg(text) == rows


def test_a_table_joined_to_itself_in_a_group_is_read_on_clickhouse(pg, clickhouse):
    sql = "SELECT trips.id, q.fare FROM (s.trips JOIN s.trips q ON q.id > trips.id)"
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert read["postgres"] == read["duckdb"] == read["clickhouse"] == pg(sql) != []


def test_commas_with_no_group_are_left_alone(pg, clickhouse):
    sql = "SELECT q.id FROM s.trips q, s.zones a JOIN s.kinds k ON k.zone_id = a.id AND kind = 'a'"
    read = engines._reads(engines._view(sql), pg, clickhouse)
    assert read["postgres"] == read["duckdb"] == read["clickhouse"] == pg(sql) != []


# --- the columns a code source's function is asked for ------------------------------------------ #

_KINDS = "(s.kinds k JOIN s.zones z ON k.zid = z.id)"


@pytest.mark.parametrize(
    ("sql", "asked"),
    [
        (f"SELECT n FROM {_KINDS} WHERE n > 7", ["zid", "n"]),
        (f"SELECT g.n FROM {_KINDS} AS g WHERE kind = 'b'", ["zid", "kind", "n"]),
        (f"SELECT g.* FROM {_KINDS} AS g", ["zid", "kind", "n"]),
        ("SELECT n FROM s.kinds k JOIN s.zones z ON k.zid = z.id WHERE n > 7", ["zid", "n"]),
        ("SELECT z.id FROM s.kinds k JOIN s.zones z ON k.zid = z.id ORDER BY n", ["zid", "n"]),
        ("SELECT n FROM s.kinds k, s.zones z WHERE zid = z.id", ["zid", "n"]),
        (
            "SELECT z.name FROM s.kinds k JOIN (SELECT id AS zid FROM s.zones) z USING (zid)",
            ["zid"],
        ),
        ("SELECT z.name FROM (s.kinds k NATURAL JOIN s.zones z)", ["zid", "kind", "n"]),
        ("SELECT z.name FROM s.kinds k JOIN s.zones z ON k.zid = z.id", ["zid"]),
    ],
)
@pytest.mark.parametrize("flat", [True, False])
def test_a_joined_tables_function_is_asked_for_its_bare_columns(sql, asked, flat):
    tree = sqlglot.parse_one(sql, read="postgres")
    if flat:
        groups_flattened(tree)
    given = residual.read_context(tree, "kinds", ["zid", "kind", "n"])
    assert set(asked) <= set(given["columns"]) and (given["filters"], given["limit"]) == ([], None)
    if "AS g" not in sql:
        assert given["columns"] == asked


async def test_a_rule_over_a_code_sources_rows_reads_no_column_as_missing(monkeypatch, pg):
    from provisa.codesource.worker import duckdb_bounds
    from provisa.core.org_files import data_dir

    residual.configure(**duckdb_bounds(), spill_dir=str(data_dir() / "code-spill"))
    rule = (
        "NOT EXISTS (SELECT 1 FROM (s.kinds k JOIN s.zones z ON k.zone_id = z.id"
        " AND k.zone_id <> 1) WHERE kind = 'b' AND k.zone_id = trips.id)"
    )
    physical = await source._physical(monkeypatch, _READ, rule)
    held = {
        "trips": (["id", "fare"], engines._TRIPS),
        "zones": (["id", "name"], engines._ZONES),
        "kinds": (["zone_id", "kind"], engines._KINDS),
    }
    rows = {}
    for table, (names, values) in held.items():
        asked = residual.read_context(physical, table, names)["columns"]
        # The host sends a column it was not asked for as NULL.
        rows[table] = pa.table(
            {
                name: pa.array(
                    [row[i] if name in asked else None for row in values],
                    pa.string() if name in ("name", "kind") else pa.int32(),
                )
                for i, name in enumerate(names)
            }
        )
    answered = residual.answer_reads(physical, rows, residual.Interrupt()).read_all()
    assert sorted(tuple(r.values()) for r in answered.to_pylist()) == [(1,), (3,)]
    assert pg(f"{_READ} WHERE {rule}") == [(1,), (3,)]


# --- a VALUES put in a table's place ------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("given", "names"),
    [
        ("(SELECT 2 AS id) x, (s.other e JOIN s.zones y ON y.id = e.id) AS g", ["a", "b"]),
        ("(SELECT 2 AS id) x, (s.other e JOIN s.zones y ON y.id = e.id)", ["a", "b"]),
        ("(SELECT 2 AS id) x JOIN (s.other e JOIN s.zones y ON y.id = e.id) ON x.id = e.id", ["b"]),
        ("(SELECT 2 AS id) x JOIN s.other e JOIN s.zones y ON y.id = e.id ON x.id = e.id", ["b"]),
    ],
)
def test_a_values_with_joins_reads_the_same_on_each_engine(pg, clickhouse, given, names):
    values = sqlglot.parse_one("SELECT 1 FROM (VALUES (1), (2)) AS e(id)", read="postgres")
    tree = sqlglot.parse_one(f"SELECT name FROM {given}", read="postgres")
    table = next(t for t in tree.find_all(exp.Table) if t.name == "other")
    put_in_place(table, values.args["from_"].this)
    rows = [(name,) for name in names]
    assert pg(tree.sql(dialect="postgres")) == engines._duckdb(tree.sql(dialect="duckdb")) == rows
    groups_flattened(tree)
    assert pg(tree.sql(dialect="postgres")) == engines._duckdb(tree.sql(dialect="duckdb")) == rows
    if " ON y.id = e.id ON " not in given.replace(")", ""):
        assert clickhouse(tree.sql(dialect="clickhouse")) == rows


@pytest.mark.parametrize("and_", ["", " AND y.name = 'b'"])
async def test_a_commands_rows_joined_in_place_read_the_same_on_each_engine(pg, clickhouse, and_):
    async def run(*_args, **_kwargs):
        return [{"id": 2}, {"id": 4}]

    command = {"name": "enrich", "output_columns": [{"name": "id", "type": "integer"}]}
    for given in (
        f"s.zones z JOIN enrich('x') e JOIN s.zones y ON y.id = e.id{and_} ON z.id = e.id",
        f"s.zones z JOIN (enrich('x') e JOIN s.zones y ON y.id = e.id{and_}) ON z.id = e.id",
    ):
        for dialect, answer in (
            ("postgres", pg),
            ("duckdb", engines._duckdb),
            ("clickhouse", clickhouse),
        ):
            if dialect == "clickhouse" and "(enrich" not in given:
                continue  # it takes no ``a JOIN b JOIN c ON .. ON ..``
            tree = engines._view(f"SELECT z.name FROM {given}")
            await localize_commands(tree, {"enrich": command}, run, dialect="postgres")
            rows = [("b",)] if and_ else [("b",), ("d",)]
            assert answer(source._written(tree, dialect)) == rows, (dialect, given)


# --- generated rules ---------------------------------------------------------------------------- #


class _Shared(engines._Queries):
    """Queries that, where ``shares``, read a table under the row's name or hold conditions that
    read the row."""

    shares = False

    def query(self) -> tuple[str, str, str]:
        while True:
            self.free, self.level, self.flat_row = self.shares, 0, False
            given, column, where = super().query()
            if self.shares == ("trips" in given.replace("s.trips", "")):
                return given, column, where

    def _name(self) -> str:
        if self.free and self.random.random() < 0.4:
            self.free = False
            self.names += 1
            return "trips"
        return super()._name()

    def _joined(self, depth: int, count: int):
        self.level += 1
        try:
            return super()._joined(depth, count)
        finally:
            self.level -= 1

    def _on(self, left, right) -> str:
        on = super()._on(left, right)
        if self.shares and self.random.random() < 0.25:
            # A FROM's own condition, in no group: what an ON after a comma or hung on a joined
            # table reads of the row is the same with no group at all.
            self.flat_row = self.flat_row or self.level == 1
            on += " AND " + self.random.choice(["trips.id = 2", "trips.id > 1", "fare > 5"])
        return on


@pytest.mark.parametrize("seed", [11, 12, 13, 14])
async def test_generated_rules_admit_what_postgres_reads_of_them(monkeypatch, pg, clickhouse, seed):
    """250 of each seed are read on PostgreSQL and DuckDB, a third of them with a name shared with
    the row, and on ClickHouse where it does not refuse them."""
    queries, answered = _Shared(seed), Counter()
    while answered["read"] < 250:
        queries.shares = answered["shared"] * 3 <= answered["read"]
        given, column, where = queries.query()
        also = f"{where} AND" if where else " WHERE"
        rule = [
            f"id IN (SELECT {column} FROM {given}{where})",
            f"id NOT IN (SELECT {column} FROM {given}{also} {column} IS NOT NULL)",
            f"EXISTS (SELECT 1 FROM {given}{also} {column} = 2)",
            f"NOT EXISTS (SELECT 1 FROM {given}{where})",
        ][queries.random.randrange(4)]
        try:
            reference = pg(f"{_READ} WHERE {rule}")
        except engines.psycopg.Error:
            answered["not PostgreSQL's"] += 1  # a bare name two relations give
            continue
        try:
            physical = await source._physical(monkeypatch, _READ, rule)
        except RuleNameUnanswered:
            assert queries.shares, rule
            answered["refused"] += 1
            continue
        if queries.flat_row:
            answered["a condition in no group"] += 1
            on_clickhouse = engines._clickhouse_reads(physical, clickhouse)
        else:
            read = engines._reads(physical, pg, clickhouse)
            assert read["postgres"] == read["duckdb"] == reference, rule
            answered["read"] += 1
            answered["shared"] += queries.shares
            on_clickhouse = read["clickhouse"]
        if on_clickhouse not in ("refused", "unread"):
            assert on_clickhouse == reference, rule
            answered["clickhouse"] += 1
    assert answered["shared"] >= 83 and answered["refused"] >= 10, answered
    assert answered["clickhouse"] >= 80, answered


@pytest.mark.parametrize("seed", [21, 22])
def test_generated_statements_read_the_row_around_as_postgres_does(pg, clickhouse, seed):
    """A view's or a statement's own query names the outer row by its table, which its FROM may read
    under an alias."""
    queries, answered = _Shared(seed), Counter()
    while answered["postgres"] < 125:
        queries.shares = queries.random.random() < 1 / 3
        given, column, where = queries.query()
        also = f"{where} AND" if where else " WHERE"
        negated = queries.random.choice(["", "NOT "])
        sql = f"{_READ} WHERE {negated}EXISTS (SELECT 1 FROM {given}{also} {column} = trips.id)"
        try:
            reference = pg(sql)
        except engines.psycopg.Error:
            continue
        physical = engines._view(sql)
        assert pg(source._written(physical.copy(), "postgres")) == reference, sql
        answered["postgres"] += 1
        if not queries.shares:  # DuckDB reads a bare name of a relation beside the group
            assert engines._duckdb(source._written(physical.copy(), "duckdb")) == reference, sql
        on_clickhouse = engines._clickhouse_reads(physical, clickhouse)
        if on_clickhouse not in ("refused", "unread"):
            assert on_clickhouse == reference, sql
            answered["clickhouse"] += 1
    assert answered["clickhouse"] >= 10, answered
