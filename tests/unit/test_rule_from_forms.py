# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9b7e53-4d0a-4f7e-8f3b-6a1d5e9c7b40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's qualified column is the row's only where no relation the rule's subquery reads
goes by that name, in every form FROM takes (REQ-039, REQ-1676): derived tables, LATERAL, VALUES,
CTEs. Each form is run on DuckDB and on ClickHouse (chdb). A parenthesised group, at any depth,
with an alias and without, and a JOIN written on a joined item are refused by name, wherever the
rule is applied (REQ-039). A function that returns rows reads no registered table and is refused
by name in every form (REQ-1366, amended 2026-12-15)."""

# Requirements: REQ-039, REQ-041, REQ-1676

from __future__ import annotations

import duckdb
import pytest
import sqlglot.expressions as exp
from chdb import ChdbError
from chdb.session import Session

from provisa.compiler.rls import (
    RuleReadsRowsFunction,
    RuleTableUnresolved,
    qualified_filter,
    read_rule,
)
from tests.unit.test_governed_relation_source_name import _physical, _written

_TABLES = [
    "CREATE TABLE s.trips(id {int}, fare {int}){end}",
    "INSERT INTO s.trips VALUES (1, 10), (2, 20)",
    "CREATE TABLE s.zones(id {int}, name {text}){end}",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b')",
]
_DUCKDB = [
    "CREATE SCHEMA s",
    *(t.format(int="INTEGER", text="VARCHAR", end="") for t in _TABLES),
]
_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    *(t.format(int="Int32", text="String", end=" ENGINE = Memory") for t in _TABLES),
]

#: The rule's own read of ``trips`` decides, and one of its rows passes: every row is kept.
EVERY = [1, 2]
#: The row the rule judges decides: only trip 2 is over 15.
ROW = [2]

# (FROM, the value held to be over 15, the rows kept). ``trips`` is the rule's own table.
_FORMS = [
    # No group.
    ("s.trips", "trips.fare", EVERY),
    ("s.zones z, s.trips", "trips.fare", EVERY),
    ("s.trips AS x", "trips.fare", ROW),
    ("s.trips AS x(a, b), s.zones", "trips.fare", ROW),
    # A group of one, of a join, inside a group, beside another item.
    ("(s.trips)", "trips.fare", EVERY),
    ("(s.trips JOIN s.zones z ON z.id = 1)", "trips.fare", EVERY),
    ("(s.zones z JOIN s.trips ON true)", "trips.fare", EVERY),
    ("((s.trips JOIN s.zones z ON z.id = 1))", "trips.fare", EVERY),
    ("(((s.zones z JOIN s.trips ON true) JOIN s.zones y ON true))", "trips.fare", EVERY),
    ("(s.zones z JOIN (s.zones y JOIN s.trips ON true) ON true)", "trips.fare", EVERY),
    ("(s.trips CROSS JOIN s.zones z)", "trips.fare", EVERY),
    ("(s.trips LEFT JOIN s.zones z ON z.id = 1)", "trips.fare", EVERY),
    ("(s.trips NATURAL JOIN s.zones)", "trips.fare", EVERY),
    ("(s.zones JOIN s.trips USING (id))", "trips.fare", EVERY),
    ("(s.zones z JOIN s.trips ON true) JOIN s.zones y ON true", "trips.fare", EVERY),
    ("s.zones y JOIN (s.zones z JOIN s.trips ON true) ON true", "trips.fare", EVERY),
    ("s.zones y, (s.zones z JOIN s.trips ON true)", "trips.fare", EVERY),
    ('(s.zones z JOIN s.trips AS "trips" ON true)', "trips.fare", EVERY),
    ("(s.zones z JOIN s.trips AS t ON true)", "t.fare", EVERY),
    ("(s.zones z JOIN s.trips AS t ON true)", "trips.fare", ROW),
    ("(s.zones z JOIN s.zones y ON true)", "trips.fare", ROW),
    # A JOIN written on a joined item, without parentheses.
    ("s.zones z JOIN s.trips JOIN s.zones y ON true ON true", "trips.fare", EVERY),
    ("s.zones z JOIN s.zones y JOIN s.trips ON true ON true", "trips.fare", EVERY),
    # A group's alias is the one name it is read by.
    ("(s.trips JOIN s.zones z ON z.id = 1) AS g", "g.fare", EVERY),
    ("(s.trips JOIN s.zones z ON z.id = 1) AS g", "trips.fare", ROW),
    ("(s.trips JOIN s.zones z ON z.id = 1) AS trips", "trips.fare", EVERY),
    ("((s.trips JOIN s.zones z ON true) AS g JOIN s.zones y ON true)", "g.fare", EVERY),
    ("((s.trips JOIN s.zones z ON true) AS g JOIN s.zones y ON true)", "trips.fare", ROW),
    ("((s.zones z JOIN s.zones w ON true) AS g JOIN s.trips ON true)", "trips.fare", EVERY),
    ("(s.trips) AS t", "t.fare", EVERY),
    ("(s.trips) AS t", "trips.fare", ROW),
    # A JOIN's condition reads the items before it and its own, inside a named group too.
    ("(s.zones z JOIN s.trips ON trips.fare > 15) AS g", "16", EVERY),
    ("(s.zones z JOIN s.zones y ON trips.fare > 15) AS g", "16", ROW),
    ("(s.zones z JOIN s.zones y ON trips.fare > 15)", "16", ROW),
    ("(s.zones z JOIN s.zones y ON trips.fare > 15) JOIN s.trips ON true", "16", ROW),
    ("s.trips JOIN (s.zones z JOIN s.zones y ON trips.fare > 15) ON true", "16", EVERY),
    ("s.zones z JOIN s.zones y ON trips.fare > 15 JOIN s.trips ON true", "16", ROW),
    ("s.trips JOIN s.zones z JOIN s.zones y ON trips.fare > 15 ON true", "16", EVERY),
    # Derived tables and LATERAL.
    ("(SELECT * FROM s.trips) trips", "trips.fare", EVERY),
    ("((SELECT * FROM s.trips)) trips", "trips.fare", EVERY),
    ("((SELECT * FROM s.trips) trips JOIN s.zones z ON true)", "trips.fare", EVERY),
    ("(SELECT trips.fare AS f) q", "q.f", ROW),
    ("(SELECT trips.fare AS f) q JOIN s.trips ON true", "q.f", ROW),
    ("s.trips, LATERAL (SELECT trips.fare AS f) q", "q.f", EVERY),
    ("LATERAL (SELECT trips.fare AS f) q", "q.f", ROW),
    ("(s.trips JOIN LATERAL (SELECT trips.fare AS f) q ON true)", "q.f", EVERY),
    ("(s.trips JOIN LATERAL (SELECT trips.fare AS f) q ON true) AS g", "g.f", EVERY),
    ("s.trips JOIN (s.zones z JOIN LATERAL (SELECT trips.fare AS f) q ON true) ON true", "q.f", EVERY),
    ("(SELECT 1 AS a UNION SELECT trips.fare) u", "u.a", ROW),
    ("(SELECT fare FROM s.trips UNION SELECT 1) trips", "trips.fare", EVERY),
    # Rows no table gives.
    ("(VALUES (1, 16)) AS trips(id, fare)", "trips.fare", EVERY),
    ("((VALUES (1, 16)) AS trips(id, fare) JOIN s.zones z ON true)", "trips.fare", EVERY),
    ("(s.zones z JOIN (VALUES (1)) AS v(a) ON true)", "trips.fare", ROW),
]  # fmt: skip
#: Rows a function gives, alone, in a group and beside a table: refused by name (REQ-1366).
_FUNCTION_FORMS = [
    "generate_series(1, 16) AS trips(fare)",
    "(s.zones z CROSS JOIN generate_series(1, 16) AS trips(fare))",
    "(s.trips CROSS JOIN unnest(ARRAY[trips.fare]) AS u(x))",
]
_RULES = [
    (f"EXISTS (SELECT 1 FROM {item} WHERE {value} > 15)", kept) for item, value, kept in _FORMS
]
_RULES += [
    ("NOT EXISTS (SELECT 1 FROM (s.trips JOIN s.zones z ON z.id = 1) WHERE trips.fare > 15)", []),
    ("NOT EXISTS (SELECT 1 FROM (s.zones z JOIN s.trips ON true) WHERE trips.fare > 15)", []),
    ("fare >= (SELECT max(trips.fare) FROM (s.trips JOIN s.zones z ON z.id = 1))", ROW),
    ("fare IN (SELECT trips.fare FROM (s.zones z JOIN s.trips ON true) WHERE trips.fare > 15)", ROW),
    (
        "fare > (SELECT min(trips.fare) FROM (s.trips JOIN s.zones z ON z.id = 1) GROUP BY z.id"
        " HAVING min(trips.fare) > 5 ORDER BY min(trips.fare))",
        ROW,
    ),
    (
        "EXISTS (SELECT 1 FROM (s.zones z JOIN s.trips t ON z.id = t.id)"
        " WHERE t.id = trips.id AND t.fare > 15)",
        ROW,
    ),
    (
        "EXISTS (SELECT 1 FROM (s.zones z JOIN s.trips ON true) WHERE EXISTS"
        " (SELECT 1 FROM (s.zones y JOIN s.zones w ON true) WHERE trips.fare > 15))",
        EVERY,
    ),
    (
        "EXISTS (SELECT 1 FROM (s.zones z JOIN s.zones y ON true) WHERE EXISTS"
        " (SELECT 1 FROM (s.zones w JOIN s.trips ON true) WHERE trips.fare > 15))",
        EVERY,
    ),
    (
        "EXISTS (WITH trips AS (SELECT 16 AS fare) SELECT 1 FROM (s.zones z JOIN trips ON true)"
        " WHERE trips.fare > 15)",
        EVERY,
    ),
    (
        "EXISTS (WITH w AS (SELECT * FROM s.trips) SELECT 1 FROM (s.zones z JOIN w ON true)"
        " WHERE trips.fare > 15)",
        ROW,
    ),
    # A CTE reads none of the relations of the query it belongs to: only what is around that query.
    (
        "EXISTS (WITH g AS (SELECT z.id AS n FROM s.zones z WHERE trips.fare > 15)"
        " SELECT 1 FROM s.trips, g)",
        ROW,
    ),
    (
        "EXISTS (WITH trips AS (SELECT trips.id, trips.fare FROM s.zones z) SELECT 1 FROM trips"
        " WHERE trips.fare > 15)",
        ROW,
    ),
    # Nor do those of a CTE inside it, or of one that reads an earlier one.
    (
        "EXISTS (WITH a AS (WITH i AS (SELECT trips.fare AS f) SELECT i.f FROM s.zones z, i)"
        " SELECT 1 FROM s.trips, a WHERE a.f > 15)",
        ROW,
    ),
    (
        "EXISTS (WITH a AS (SELECT trips.fare AS f), b AS (SELECT a.f FROM a)"
        " SELECT 1 FROM s.trips, b WHERE b.f > 15)",
        ROW,
    ),
    (
        "EXISTS (WITH RECURSIVE a AS (SELECT trips.fare AS f UNION ALL SELECT a.f + 100 FROM a"
        " WHERE a.f < 20) SELECT 1 FROM s.trips, a WHERE a.f BETWEEN 15 AND 25)",
        ROW,
    ),
    # One in a subquery reads the relations of the query around that subquery.
    (
        "EXISTS (SELECT 1 FROM s.trips WHERE EXISTS (WITH g AS (SELECT trips.fare AS f)"
        " SELECT 1 FROM g WHERE g.f > 15))",
        EVERY,
    ),
]  # fmt: skip


#: The columns of each table, as the model registers them: a bare name inside a rule's subquery
#: is read of a relation the model says has it, or of the row (REQ-1676).
_COLUMNS = {"trips": {"id", "fare"}, "zones": {"id", "name"}}


def _columns_of(table: exp.Table) -> set[str] | None:
    return _COLUMNS.get(table.name) if table.db == "s" else None


def _ruled(rule: str) -> exp.Select:
    """The table's rows ``rule`` keeps, the table read under a name of governance's own."""
    row = "_provisa_source"
    where = qualified_filter(
        read_rule(rule),
        row,
        names=frozenset({"trips", "s.trips"}),
        columns_of=_columns_of,
        row={name: name for name in _COLUMNS["trips"]},
    )
    return exp.select("id").from_(f"s.trips AS {row}").where(where).order_by("id")


def _on_duckdb(text: str) -> list[int]:
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        return [row[0] for row in con.execute(text).fetchall()]


def _nested(rule: str) -> bool:
    """Whether ``rule`` reads a parenthesised group (parentheses round no query) or a JOIN written
    on a joined item (an item other than a SELECT that holds joins of its own)."""
    tree = read_rule(rule)
    return any(
        isinstance(node, exp.Subquery) and not isinstance(node.this, exp.Query)
        for node in tree.find_all(exp.Subquery)
    ) or any(node.args.get("joins") for node in tree.walk() if not isinstance(node, exp.Select))


_FLAT = [(rule, kept) for rule, kept in _RULES if not _nested(rule)]
_GROUPED = [rule for rule, _kept in _RULES if _nested(rule)]


@pytest.mark.parametrize(("rule", "kept"), _FLAT)
def test_a_rules_qualified_column_is_read_of_the_relation_it_names(rule, kept):
    assert _on_duckdb(_ruled(rule).sql(dialect="duckdb")) == kept


@pytest.mark.parametrize("rule", _GROUPED)
def test_a_rule_over_a_group_or_a_join_on_a_joined_item_is_refused_by_name(rule):
    with pytest.raises(RuleTableUnresolved, match="which a rule cannot read: write its relations"):
        _ruled(rule)


def test_the_forms_are_split_between_read_and_refused():
    assert len(_FLAT) >= 20 and len(_GROUPED) >= 40


@pytest.mark.parametrize("item", _FUNCTION_FORMS)
def test_rows_a_function_gives_are_refused_by_name(item):
    with pytest.raises(RuleReadsRowsFunction, match="a function that returns rows"):
        _ruled(f"EXISTS (SELECT 1 FROM {item} WHERE 1 = 1)")


@pytest.fixture
def clickhouse():
    """chdb's engine is one per process: its database is dropped when the test ends."""
    with Session() as engine:
        for statement in _CLICKHOUSE:
            engine.query(statement)
        try:
            yield engine
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def _on_clickhouse(engine: Session, text: str) -> list[int] | None:
    """The rows ClickHouse answers, or None where it refuses the statement."""
    try:
        answer = engine.query(text, "TabSeparated")
    except (ChdbError, RuntimeError):
        return None
    return [int(line) for line in answer.bytes().decode().split()]


def test_clickhouse_reads_it_of_the_same_relation_or_refuses_the_form(clickhouse):
    """ClickHouse has no LATERAL, and no JOIN whose condition reads the row: a rule it cannot
    read serves nothing."""
    ungrouped = dict(_FLAT)
    read = {
        rule: _on_clickhouse(clickhouse, _written(_ruled(rule), "clickhouse")) for rule in ungrouped
    }
    answered = {rule: rows for rule, rows in read.items() if rows is not None}
    assert answered == {rule: ungrouped[rule] for rule in answered}
    assert len(answered) >= 8


# A rule whose subquery reads a group, or a join written on a joined item, as a stored rule
# reaches the statement (one saved before the save refused its form).
_OVER_A_GROUP = [
    "NOT EXISTS (SELECT 1 FROM (s.trips JOIN s.zones z ON z.id = 1) WHERE trips.fare > 15)",
    "NOT EXISTS (SELECT 1 FROM ((s.trips JOIN s.zones z ON true)) WHERE trips.fare > 15)",
    "NOT EXISTS (SELECT 1 FROM (s.trips JOIN s.zones z ON true) AS g WHERE g.fare > 15)",
    "fare >= (SELECT max(trips.fare) FROM (s.trips JOIN s.zones z ON z.id = 1))",
    "EXISTS (SELECT 1 FROM s.zones a JOIN s.zones z JOIN s.zones y ON trips.fare > 15 ON true)",
    "EXISTS (SELECT 1 FROM s.zones a JOIN LATERAL (SELECT 1 AS k) l"
    " JOIN s.zones y ON trips.fare > 15 ON true)",
    "EXISTS (SELECT 1 FROM (s.zones z) x WHERE trips.fare > 15)",
]
_STATEMENTS = ["SELECT id FROM s.trips ORDER BY 1", "SELECT t.id FROM s.trips t ORDER BY 1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", _STATEMENTS)
async def test_a_governed_statement_under_a_rule_over_a_group_is_refused(monkeypatch, sql):
    for rule in _OVER_A_GROUP:
        with pytest.raises(RuleTableUnresolved, match="which a rule cannot read"):
            await _physical(monkeypatch, sql, rule)


@pytest.mark.asyncio
async def test_clickhouse_is_sent_nothing_under_a_rule_over_a_group(monkeypatch):
    """Refused before any engine's text is written: ClickHouse never reads a name inside a group
    of a rule."""
    for sql in _STATEMENTS:
        for rule in _OVER_A_GROUP:
            with pytest.raises(RuleTableUnresolved):
                _written(await _physical(monkeypatch, sql, rule), "clickhouse")
