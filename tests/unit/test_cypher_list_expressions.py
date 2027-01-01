# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7f6a52-0d4e-4c55-9a71-6f1e2c8d9b40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher's ``x IN`` a list a WITH holds, and ``x IN`` a list built with ``+``, answer over HTTP and
Bolt, read on a source directly and on the engine, with Neo4j's null rules (REQ-2168): null IN a
list is null but for an empty one, a value not found in a list holding a null is null, and a null
list, or a list + null list, is null.

The launch is test_cypher_in_list_parameter's: one PostgreSQL source and one SQLite source, each
holding the same trips."""

# Requirements: REQ-2168

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap, NodeMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler import bound_lists
from provisa.transpiler.transpile import lowered_statement
from tests.unit.test_cypher_in_list_parameter import (
    _CODE,
    _DRIVERS,
    _HELD,
    _ROUTES,
    _as_json,
    _found,
    _sent,
    postgres,  # noqa: F401 -- a fixture
    server,  # noqa: F401 -- a fixture
)

#: The lists the client gives: each also as the null list.
_GIVEN: list[list[Any] | None] = [[1], [2, 99], [], [1, None], [None], None]


def _joined(*parts: list[Any] | None) -> list[Any] | None:
    """The parts as one list, as Cypher's + makes it: null where any is null."""
    if any(p is None for p in parts):
        return None
    return [v for p in parts for v in p]  # type: ignore[union-attr]  # none is None, above


def _appended(listed: list[Any] | None, element: Any) -> list[Any] | None:
    return None if listed is None else [*listed, element]


#: (the statement around the test, the list it tests against for $v and $w, the test). ``{m}``
#: is the match, ``{t}`` the test.
_TESTS: list[tuple[str, Any, str]] = [
    ("WITH $v AS v MATCH {m} WHERE {t}", lambda v, w, _: v, "t.id IN v"),
    ("MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, [3]), "t.id IN $v + [3]"),
    ("MATCH {m} WHERE {t}", lambda v, w, _: _joined([3], v), "t.id IN [3] + $v"),
    ("MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, w), "t.id IN $v + $w"),
    ("MATCH {m} WHERE {t}", lambda v, w, _: _appended(v, 3), "t.id IN $v + 3"),
    ("MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, [3], w), "t.id IN $v + [3] + $w"),
    ("WITH $v AS v MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, [3]), "t.id IN v + [3]"),
    ("WITH $v + $w AS l MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, w), "t.id IN l"),
    ("MATCH {m} WITH t, $v AS v WHERE {t}", lambda v, w, _: v, "t.id IN v"),
    ("WITH $v AS v MATCH {m} WITH t, v WHERE {t}", lambda v, w, _: v, "t.id IN v"),
    ("WITH [1, 3] AS l MATCH {m} WHERE {t}", lambda v, w, _: [1, 3], "t.id IN l"),
    ("WITH $v AS l MATCH {m} WHERE {t}", lambda v, w, _: _joined(v, w), "t.id IN l + $w"),
    (
        "UNWIND [1, 3] AS x WITH collect(x) AS ids MATCH {m} WHERE {t}",
        lambda v, w, _: [1, 3],
        "t.id IN ids",
    ),
    ("WITH $v AS v MATCH {m} WITH DISTINCT t, v WHERE {t}", lambda v, w, _: v, "t.id IN v"),
    (
        "WITH $v AS v MATCH {m} WHERE EXISTS {{ MATCH (t) WHERE t.id > 0 }} AND {t}",
        lambda v, w, _: v,
        "t.id IN v",
    ),
    (
        "MATCH {m} WHERE {t}",
        lambda v, w, i: (
            None if _HELD["distance"][i] is None else _joined(v, [_HELD["distance"][i]])
        ),
        "t.id IN $v + t.distance",
    ),
]


def _in(value: Any, listed: list[Any] | None) -> bool | None:
    return None if listed is None else _found(value, listed)


def _expected(listed: Any, wanted: bool) -> list[int]:
    """The ids whose ``t.id IN`` the list ``listed`` gives for that id is ``wanted``."""
    return [id_ for id_ in _HELD["id"] if _in(id_, listed(id_)) is wanted]


def _http(boot: WorkerBoot, query: str, given: dict[str, Any]) -> list[int] | tuple[int, Any]:
    status, document = _sent(boot, "/data/cypher", {"query": query, "variables": given})
    return [row["id"] for row in document["rows"]] if status == 200 else (status, document)


def _bolt(boot: WorkerBoot, query: str, given: dict[str, Any]) -> list[int] | str:
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=("org_admin", "")) as driver, driver.session() as session:
        try:
            return [row["id"] for row in session.run(query, given)]
        except Neo4jError as refused:
            return str(refused)


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
@pytest.mark.parametrize("negated", [False, True], ids=["in", "not in"])
@pytest.mark.parametrize(
    ("shape", "listed", "test"), _TESTS, ids=[f"{s} {t}" for s, _, t in _TESTS]
)
def test_a_list_held_or_built_is_answered(  # noqa: PLR0913
    server,  # noqa: F811 -- the fixture imported above
    matched,
    route,
    negated,
    shape,
    listed,
    test,
):
    wrong = []
    for v in _GIVEN:
        for w in [[2], None] if "$w" in shape + test else [[2]]:
            query = (
                shape.format(m=matched, t=f"NOT {test}" if negated else test)
                + " RETURN t.id AS id ORDER BY id"
            )
            given = {"v": v, "w": w}
            expected = _expected(lambda i, v=v, w=w: listed(v, w, i), not negated)
            answered = _http(server, query, given)
            over_bolt = _bolt(server, query, given)
            if not answered == over_bolt == expected:
                wrong.append((v, w, expected, answered, over_bolt))
    assert not wrong, json.dumps(wrong, default=str)[:4000]


#: (column, $v, $w): a list of each kind the trips hold, and another to join to it.
_TYPED: list[tuple[str, list[Any], list[Any]]] = [
    ("zone", ['Ün"it\\'], ["", None]),
    ("distance", [1.72], [1]),
    ("code", [_CODE], [None]),
    ("day", [dt.date(2024, 1, 1)], [dt.date(1999, 12, 31)]),
]


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
@pytest.mark.parametrize("negated", [False, True], ids=["in", "not in"])
def test_a_list_of_each_kind_held_or_built_is_answered(server, matched, route, negated):  # noqa: F811
    wrong = []
    for column, v, w in _TYPED:
        if "t:Trips" not in matched and column not in ("zone", "distance"):
            continue  # the rides hold no codes and no days
        for shape, listed in (
            ("WITH $v AS v MATCH {m} WHERE {t} IN v", v),
            ("MATCH {m} WHERE {t} IN $v + $w", v + w),
        ):
            test = f"t.{column}"
            query = (
                shape.format(m=matched, t=f"NOT {test}" if negated else test)
                + " RETURN t.id AS id ORDER BY id"
            )
            if negated:
                query = query.replace(f"NOT {test} IN {shape.split(' IN ')[1]}", "")
                query = shape.format(m=matched, t=test).replace(" WHERE ", " WHERE NOT ")
                query += " RETURN t.id AS id ORDER BY id"
            expected = [
                id_
                for id_, value in _HELD[column].items()
                if _found(value, listed) is (not negated)
            ]
            given = {"v": _as_json(v), "w": _as_json(w)}
            answered = _http(server, query, given)
            over_bolt = _bolt(server, query, {"v": v, "w": w})
            if not answered == over_bolt == expected:
                wrong.append((query, expected, answered, over_bolt))
    assert not wrong, json.dumps(wrong, default=str)[:4000]


_PEOPLE = CypherLabelMap(
    nodes={
        "Person": NodeMapping(
            label="Person",
            type_name="Person",
            domain_label=None,
            table_label="Person",
            table_id=1,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="persons",
            properties={"age": "age"},
        )
    },
    relationships={},
)


@pytest.mark.parametrize("dialect", sorted(_DRIVERS))
@pytest.mark.parametrize(
    "query",
    [
        "MATCH (p:Person) WITH p, $v AS v WHERE p.age IN v RETURN p.age",
        "WITH $v AS v MATCH (p:Person) WITH p, v WHERE NOT p.age IN v RETURN p.age",
        "MATCH (p:Person) WHERE p.age IN $v + [3] + $w RETURN p.age",
        "WITH $v + $w AS v MATCH (p:Person) WHERE p.age IN v RETURN p.age",
    ],
)
def test_a_dialect_that_holds_no_list_is_sent_none(dialect, query):
    """Each dialect that compares with no list is sent the elements of a list held or built, never
    the list: its driver could bind none."""
    params = {"v": [1, None], "w": [2]}
    tree, names, _ = cypher_to_sql(parse_cypher(query), _PEOPLE, params)
    said = tree.sql(dialect="postgres")
    bound = lowered_statement(said, dialect, generated=True).bound(
        _DRIVERS[dialect], [params[n] for n in names]
    )
    assert "ANY" not in bound.text.upper()
    assert not any(isinstance(v, list) for v in bound.values)


_KEPT = 'SELECT "id" FROM "t" WHERE {}'


def _bound_list(dialect: str, test: str, values: list[Any]):
    return lowered_statement(_KEPT.format(test), dialect, generated=True).bound(
        _DRIVERS[dialect], values
    )


@pytest.mark.parametrize(("dialect", "most"), sorted(bound_lists.MOST_BOUND.items()))
def test_a_list_past_what_a_driver_binds_is_written_in_the_statement(dialect, most):
    """A statement that would bind more values than its driver takes (each driver's documented
    limit) is sent its list's elements as literals; one within it, as values."""
    within = _bound_list(dialect, '"id" = ANY($1) AND "n" > $2', [list(range(most - 1)), 7])
    assert len([v for v in within.values if v is not None]) == most
    past = _bound_list(dialect, '"id" = ANY($1) AND "n" > $2', [list(range(most)), 7])
    assert [v for v in past.values if v is not None] == [7]
    assert f", {most - 1})" in past.text
    assert "ANY" not in past.text.upper()


@pytest.mark.parametrize(
    ("test", "joined"), [('"id" = ANY($1)', " OR "), ('"id" <> ALL($1)', " AND ")]
)
def test_an_oracle_list_past_a_thousand_is_several_lists(test, joined):
    """Oracle takes no more than 1000 expressions in one IN list (before 26ai)."""
    bound = _bound_list("oracle", test, [list(range(2500))])
    assert bound.text.count(" IN (") == 3
    assert bound.text.count(joined) >= 2
    assert all(len(listed.split(",")) <= 1000 for listed in bound.text.split(" IN (")[1:])


def test_sqlite_answers_a_list_past_what_its_driver_binds():
    listed = [*range(4, 40000), 3, None]
    bound = _bound_list("sqlite", '"id" = ANY($1) OR "n" = ANY($1)', [listed])
    assert bound.values in ((), (None,))
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (id INTEGER, n INTEGER)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", [(1, 1), (2, None), (3, 3)])
        rows = conn.execute(bound.text, bound.values).fetchall()
    conn.close()
    assert rows == [(3,)]


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
def test_a_list_past_what_a_driver_binds_is_answered(server, matched, route):  # noqa: F811
    """32767 values: past SQLite's 32766 (its driver's limit), each read where the list is."""
    listed = [*range(4, 32770), 3, None]
    for query, expected in (
        (f"MATCH {matched} WHERE t.id IN $v RETURN t.id AS id ORDER BY id", [3]),
        (f"WITH $v AS v MATCH {matched} WHERE NOT t.id IN v + $w RETURN t.id AS id", []),
    ):
        given = {"v": listed, "w": [1]}
        assert _http(server, query, given) == expected
        assert _bolt(server, query, given) == expected


_TRICKY = ["東京", "it's", "a\\b", "\\'; --", _CODE]


@pytest.mark.parametrize(
    ("dialect", "written"),
    [
        ("tsql", ["N'東京'", "N'it''s'", "N'a\\b'", "N'\\''; --'"]),
        ("redshift", ["'東京'", "'it\\'s'", "'a\\\\b'", "'\\\\\\'; --'"]),
        ("db2", ["'東京'", "'it''s'", "'a\\b'", "'\\''; --'"]),
        ("saphana", ["'東京'", "'it''s'", "'a\\b'", "'\\''; --'"]),
        ("sqlite", ["'東京'", "'it''s'", "'a\\b'", "'\\''; --'"]),
    ],
)
def test_text_written_in_the_statement_is_each_dialects_literal_of_it(dialect, written):
    """Text past a driver's limit is written as the dialect's own literal: SQL Server's of N, so
    no code page reads it, and each quote and backslash escaped as the dialect reads it."""
    listed = [f"z{i}" for i in range(bound_lists.MOST_BOUND[dialect])] + _TRICKY
    bound = _bound_list(dialect, '"zone" = ANY($1)', [listed])
    assert bound.values in ((), (None,))
    for literal in written:
        assert literal in bound.text


def test_sqlite_reads_each_text_written_in_the_statement_as_given():
    listed = [f"z{i}" for i in range(bound_lists.MOST_BOUND["sqlite"])] + _TRICKY
    bound = _bound_list("sqlite", '"zone" = ANY($1)', [listed])
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (id INTEGER, zone TEXT)")
        rows = [(i, text) for i, text in enumerate([*_TRICKY, "東", "a\\\\b", "x"])]
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        found = conn.execute(bound.text, bound.values).fetchall()
    conn.close()
    assert sorted(id_ for (id_,) in found) == list(range(len(_TRICKY)))


def _route(boot: WorkerBoot, query: str, given: dict[str, Any]) -> tuple[str, str]:
    """The route the statement takes and the dialect it is written in, as its EXPLAIN says."""
    asked = {"language": "cypher", "statement": query, "arguments": given}
    status, document = _sent(boot, "/data/explain", asked)
    assert status == 200, document
    (explained,) = document["statements"]
    return explained["route"], explained["dialect"]


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
def test_each_list_is_read_where_its_rows_are(server, matched, route):  # noqa: F811
    """The tests above read each source directly, and the engine where the rows are of two."""
    for shape, _, test in _TESTS:
        query = shape.format(m=matched, t=test) + " RETURN t.id AS id"
        if "$" not in shape + test:
            # A list the statement alone writes stays a column, which SQLite holds none of: the
            # engine reads it (given_lists).
            continue
        assert _route(server, query, {"v": [1], "w": [2]}) == route, query


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
def test_each_part_of_a_union_reads_its_own_list(server, matched, route):  # noqa: F811
    query = (
        f"WITH $v AS v MATCH {matched} WHERE t.id IN v RETURN t.id AS id UNION "
        f"WITH $v AS v MATCH {matched} WHERE t.id IN v + $w RETURN t.id AS id"
    )
    given = {"v": [1, None], "w": [3]}
    answered = _http(server, query, given)
    assert isinstance(answered, list), answered
    assert sorted(answered) == [1, 3]
    assert sorted(_bolt(server, query, given)) == [1, 3]
