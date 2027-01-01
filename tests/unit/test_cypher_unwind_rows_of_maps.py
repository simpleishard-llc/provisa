# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7f41c6-2f0e-4d2b-9c57-6f3f8f2f9a14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``UNWIND`` of rows of maps, the client's or written in the statement (REQ-347): each key's value
keeps its own type when it is compared, set or returned, as in Neo4j, over HTTP and Bolt, on a
PostgreSQL and a SQLite source, each alone and joined, on the DuckDB engine.

One launch over a PostgreSQL source and a SQLite one, each holding the same three trips. The reads
run before the writes, on the sources alone. The engines PostgreSQL and Trino are
tests/integration/test_cypher_list_map_engines.py's."""

# Requirements: REQ-347, REQ-394, REQ-2173, REQ-2176

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

import pytest

from provisa.gql import given_maps
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_http_graphql_adapter import (
    _TRIPS_COLUMNS,
    _TRIPS_TABLE,
    _connect,
    _launched,
    _send,
    postgres,  # noqa: F401 -- a fixture
)

_CODE = "00000000-0000-0000-0000-000000000007"
_SETUP = f"""{_TRIPS_TABLE};
ALTER TABLE public.trips ADD code uuid;
UPDATE public.trips SET code = '{_CODE}' WHERE id = 1
"""


@pytest.fixture(scope="module")
def server(postgres, tmp_path_factory):  # noqa: F811
    path = tmp_path_factory.mktemp("maps") / "rides.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE rides (id INTEGER PRIMARY KEY, zone TEXT, distance REAL)")
        conn.executemany(
            "INSERT INTO rides VALUES (?, ?, ?)",
            [(1, 'Ün"it\\', 1.72), (2, None, None), (3, "", 1e-7)],
        )
    conn.close()
    sales = _config("127.0.0.1", postgres.port, "provisa_unwind_maps")["sources"][0]
    rides = {
        "source_id": "rides-file",
        "domain_id": "sales",
        "schema": "rides",
        "table": "rides",
        "columns": [
            {
                "name": name,
                "data_type": _TRIPS_COLUMNS[name],
                "visible_to": ["org_admin"],
                "is_primary_key": name == "id",
            }
            for name in ("id", "zone", "distance")
        ],
    }
    with _launched(
        postgres,
        "provisa_unwind_maps",
        env={"PROVISA_ENGINE": "duckdb"},
        setup=_SETUP,
        columns=({"name": "code", "data_type": "uuid"},),
        tables=(rides,),
        relationships=[
            {
                "id": "trip-ride",
                "source_table_id": "trips",
                "target_table_id": "rides",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "graphql_alias": "ride",
            }
        ],
        sources=[
            sales,
            {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"},
            {"id": "rides-file", "type": "sqlite", "path": str(path)},
        ],
    ) as boot:
        yield boot


def _sent(boot: WorkerBoot, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    with _connect(boot) as sock:
        answer = _send(
            sock, "POST", path, json.dumps(body).encode(), {"X-Provisa-Role": "org_admin"}
        )
    return answer.status, json.loads(answer.body)


def _http(boot: WorkerBoot, query: str, params: dict[str, Any]) -> Any:
    """The rows answered; a refusal is its status and document."""
    status, document = _sent(boot, "/data/cypher", {"query": query, "variables": params})
    return document["rows"] if status == 200 else (status, document)


def _bolt(boot: WorkerBoot, query: str, params: dict[str, Any]) -> Any:
    """The rows answered; a refusal is its message."""
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=("org_admin", "")) as driver, driver.session() as session:
        try:
            return [row.data() for row in session.run(query, params)]
        except Neo4jError as refused:
            return str(refused)


def _typed(value: Any) -> Any:
    """``value`` with each scalar beside its type: 1, 1.0 and True are three values."""
    if isinstance(value, list):
        return [_typed(v) for v in value]
    if isinstance(value, dict):
        return {k: _typed(v) for k, v in value.items()}
    return type(value).__name__, value


def _wrong(boot: WorkerBoot, asked: list[tuple[str, dict[str, Any], Any]]) -> list[Any]:
    """Each statement not answered with its rows over HTTP or Bolt, and what it was answered."""
    wrong = []
    for query, params, expected in asked:
        for ask in (_http, _bolt):
            answered = ask(boot, query, params)
            if _typed(answered) != _typed(expected):
                wrong.append((ask.__name__, query, answered, expected))
    return wrong


def _literal(value: Any) -> str:
    """``value`` as the statement writes it."""
    if isinstance(value, list):
        return f"[{', '.join(map(_literal, value))}]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_literal(v)}" for k, v in value.items()) + "}"
    return json.dumps(value)


_MATCHED = {
    "postgresql": "(n:Trips)",
    "sqlite": "(n:Rides)",
    "both": "(n:Trips)-[]->(r:Rides)",
}
_SOURCES = pytest.mark.parametrize("source", list(_MATCHED))


def _rows(boot: WorkerBoot, matched: str) -> list[dict[str, Any]]:
    """One map for each of the first two nodes: its id(n) and its own id, beside values of every
    type, ``mix`` of two."""
    ids = _http(boot, f"MATCH {matched} RETURN n.id AS k, id(n) AS i ORDER BY k", {})
    one, two, _ = [row["i"] for row in ids]
    return [
        {"id": one, "k": 1, "name": "7", "s": 1.5, "b": True, "l": [1, 2], "mix": 1, "z": None},
        {"id": two, "k": 2, "name": "x", "s": 2, "b": False, "l": [2], "mix": "1", "z": 5},
    ]


@_SOURCES
@pytest.mark.parametrize("written", [False, True], ids=["parameter", "literal"])
def test_a_key_is_compared_and_returned_as_the_value_it_is(server, source, written):
    matched = _MATCHED[source]
    rows = _rows(server, matched)
    said, given = (_literal(rows), {}) if written else ("$rows", {"rows": rows})
    both, one, two = [{"v": 1}, {"v": 2}], [{"v": 1}], [{"v": 2}]
    tests = [
        ("id(n) = row.id", both),
        ("row.id = id(n)", both),
        ("n.id = row.k", both),
        ("n.id = row.k AND id(n) = row.id", both),
        ("n.id = row.k AND row.s > 1.5", two),
        ("n.id = row.k AND row.b", one),
        ("n.id = row.k AND n.id IN row.l", both),
        ("n.id = row.k AND row.name = 'x'", two),
        ("n.id = row.k AND row.name STARTS WITH '7'", one),
        # A value of another type is no match, never read as the other.
        ("n.id = row.name", []),
        ("n.id = row.k AND row.mix = 1", one),
        ("n.id = row.k AND row.mix = '1'", two),
        ("n.id = row.k AND row.z IS NULL", one),
        ("n.id = row.k AND row.nope IS NULL", both),
        ("n.zone = row.k", []),
    ]
    asked = [
        (f"UNWIND {said} AS row MATCH {matched} WHERE {t} RETURN n.id AS v ORDER BY v", given, v)
        for t, v in tests
    ]
    where = f"UNWIND {said} AS row MATCH {matched} WHERE n.id = row.k "
    returned: list[tuple[str, list[Any]]] = [
        ("row.name", ["7", "x"]),
        ("row.s", [1.5, 2]),
        ("row.b", [True, False]),
        ("row.l", [[1, 2], [2]]),
        ("row.mix", [1, "1"]),
        ("row.z", [None, 5]),
        ("row.nope", [None, None]),
        ("row['k']", [1, 2]),
        ("row.k + 1", [2, 3]),
        ("row.s * 2", [3.0, 4.0]),
        ("row.name + '!'", ["7!", "x!"]),
        ("row", rows),
    ]
    asked += [
        (f"{where}RETURN {e} AS v ORDER BY n.id", given, [{"v": v} for v in values])
        for e, values in returned
    ]
    asked += [
        (f"{where}WITH row AS r RETURN r.k AS v ORDER BY v", given, both),
        (f"{where}WITH row.k AS k RETURN sum(k) AS v", given, [{"v": 3}]),
        (
            f"UNWIND {said} AS row MATCH (n:{matched[3:8]} {{id: row.k}}) RETURN n.id AS v ORDER BY v",
            given,
            both,
        ),
    ]
    assert not _wrong(server, asked)


def _route(boot: WorkerBoot, query: str, params: dict[str, Any]) -> tuple[str, str, str]:
    """The route the statement takes, the dialect it is written in and why, as its EXPLAIN says."""
    given = {"language": "cypher", "statement": query, "arguments": params}
    status, document = _sent(boot, "/data/explain", given)
    assert status == 200, document
    (explained,) = document["statements"]
    return explained["route"], explained["dialect"], explained["route_reason"]


@pytest.mark.parametrize(
    ("label", "written", "route"),
    [
        ("Trips", False, ("DIRECT", "postgres")),
        # A map literal is MAP(...), which PostgreSQL's own SQL is not sent (REQ-345).
        ("Trips", True, ("ENGINE", "duckdb")),
        # SQLite is sent no JSON path.
        ("Rides", False, ("ENGINE", "duckdb")),
        ("Rides", True, ("ENGINE", "duckdb")),
    ],
    ids=["postgresql-parameter", "postgresql-literal", "sqlite-parameter", "sqlite-literal"],
)
def test_rows_of_maps_of_one_source_are_read_where_they_were(server, label, written, route):
    """A PostgreSQL read over the client's rows of maps goes to that source, its maps handed it as
    the JSON text it reads, as the engine is."""
    rows = _rows(server, f"(n:{label})")
    said, given = (_literal(rows), {}) if written else ("$rows", {"rows": rows})
    for test in ("n.id = row.k", "id(n) = row.id", "n.id = row.k AND row.mix = '1'"):
        query = (
            f"UNWIND {said} AS row MATCH (n:{label}) WHERE {test} RETURN n.id AS v, row.name AS n"
        )
        assert _route(server, query, given)[:2] == route, (query, _route(server, query, given))


_WHERE = "UNWIND $rows AS row MATCH (n:Trips) WHERE n.id = row.k "


@pytest.mark.parametrize(
    ("rest", "route", "answer"),
    [
        ("RETURN row.k AS k ORDER BY k", "DIRECT", [{"k": 1}, {"k": 2}]),
        ("RETURN row.mix AS m ORDER BY n.id", "DIRECT", [{"m": 1}, {"m": "1"}]),
        ("WITH row RETURN row.name AS n ORDER BY n", "DIRECT", [{"n": "7"}, {"n": "x"}]),
        # PostgreSQL's json has no order or equality, and its sum or average of integers is its
        # numeric: these are the engine's. A string is ordered before a number (openCypher).
        ("RETURN row.mix AS m ORDER BY m", "ENGINE", [{"m": "1"}, {"m": 1}]),
        ("RETURN DISTINCT row.mix AS m ORDER BY m", "ENGINE", [{"m": "1"}, {"m": 1}]),
        (
            "RETURN row.mix AS m, count(*) AS c ORDER BY c, m",
            "ENGINE",
            [{"m": "1", "c": 1}, {"m": 1, "c": 1}],
        ),
        ("RETURN size(collect(DISTINCT row.mix)) AS c", "ENGINE", [{"c": 2}]),
        ("WITH row.k AS k RETURN sum(k) AS s, avg(k) AS a", "ENGINE", [{"s": 3, "a": 1.5}]),
        # A value of its own type is grouped, deduplicated and counted distinct there.
        ("RETURN DISTINCT n.id AS v ORDER BY v", "DIRECT", [{"v": 1}, {"v": 2}]),
        (
            "RETURN row.k AS k, count(*) AS c ORDER BY k",
            "DIRECT",
            [{"k": 1, "c": 1}, {"k": 2, "c": 1}],
        ),
        ("RETURN count(DISTINCT row.k) AS c", "DIRECT", [{"c": 2}]),
        ("WITH row.mix AS m RETURN DISTINCT m ORDER BY m", "ENGINE", [{"m": "1"}, {"m": 1}]),
        # PostgreSQL unions json with no other type.
        (
            "AND row.k = 1 RETURN row.mix AS m UNION "
            + _WHERE
            + "AND row.k = 1 RETURN row.mix AS m",
            "ENGINE",
            [{"m": 1}],
        ),
        # A list key is read through a lambda, which a direct read is not admitted with. Ordered:
        # the rows' order is the statement's to ask for, not the plan's (a hot table is joined
        # as its inlined rows).
        ("AND 2 IN row.l RETURN n.id AS v ORDER BY v", "ENGINE", [{"v": 1}, {"v": 2}]),
    ],
)
def test_a_postgresql_read_over_the_clients_maps_is_sent_to_it(server, rest, route, answer):
    """REQ-347: a read of one PostgreSQL source over the client's maps is its own SQL's, but what
    PostgreSQL answers otherwise than Cypher, which the engine answers."""
    rows = _rows(server, "(n:Trips)")
    rows[0]["l"] = [1, 2]
    query = _WHERE + rest
    assert _route(server, query, {"rows": rows})[0] == route
    assert not _wrong(server, [(query, {"rows": rows}, answer)])


@pytest.mark.parametrize(
    "rest",
    [
        "RETURN row.mix AS m UNION MATCH (n:Trips) WHERE n.id = 1 RETURN 5 AS m",
        "RETURN coalesce(row.mix, 0) AS m",
        "RETURN CASE WHEN row.k = 1 THEN row.mix ELSE 5 END AS m",
        "RETURN row.mix IN [1, '1'] AS m",
        "RETURN [row.mix, 5] AS m",
    ],
)
def test_a_json_key_beside_a_value_of_another_type_is_read_by_the_engine(server, rest):
    """PostgreSQL's json is compared with, listed or chosen beside no other type: such a read over
    the client's maps is the engine's, which answers it."""
    rows = _rows(server, "(n:Trips)")
    query = _WHERE + rest
    assert _route(server, query, {"rows": rows})[0] == "ENGINE"
    answered = _http(server, query, {"rows": rows})
    assert isinstance(answered, list) and len(answered) in (2, 3), answered


def test_a_sum_reads_the_column_it_names(server):
    """A WITH's name for a map's key is not a node's property of the same name."""
    query = (
        "UNWIND $rows AS row WITH row.k AS distance MATCH (n:Trips) WHERE n.id = 1 "
        "RETURN sum(n.distance) AS v, sum(distance) AS w"
    )
    assert not _wrong(server, [(query, {"rows": [{"k": 1}, {"k": 2}]}, [{"v": 3.44, "w": 3}])])


def test_one_text_answers_each_clients_maps(server):
    """A translation is kept by what its maps hold: integers, then strings, then none."""
    query = "UNWIND $rows AS row MATCH (n:Trips) WHERE n.id = row.k RETURN row.k AS k ORDER BY k"
    asked = [
        (query, {"rows": [{"k": 1}, {"k": 2}]}, [{"k": 1}, {"k": 2}]),
        (query, {"rows": [{"k": "1"}]}, []),
        (query, {"rows": []}, []),
        (query, {"rows": [None]}, []),
        (query, {"rows": [{"k": 1.0}, {"k": 3}]}, [{"k": 1.0}, {"k": 3}]),
        (query, {"rows": [{"j": 1}]}, []),
    ]
    assert not _wrong(server, asked)


def test_a_map_and_a_list_of_maps_the_client_gives_are_read_by_key(server):
    row = {"k": 2, "name": "x", "m": {"a": [1, "b"]}}
    given = {"row": row, "rows": [row, {"k": 1}]}
    asked = [
        (
            "MATCH (n:Trips) WHERE n.id = $row.k RETURN n.id AS v, $row.name AS n",
            given,
            [{"v": 2, "n": "x"}],
        ),
        ("MATCH (n:Trips) WHERE n.id = $rows[0].k RETURN n.id AS v", given, [{"v": 2}]),
        ("RETURN $rows AS r, size($rows) AS s", given, [{"r": given["rows"], "s": 2}]),
        ("RETURN $row AS r", given, [{"r": row}]),
        ("UNWIND $rows AS row RETURN row.m.a AS v", given, [{"v": [1, "b"]}, {"v": None}]),
        ("UNWIND $rows AS row RETURN size(keys(row)) AS v", given, [{"v": 3}, {"v": 1}]),
        ("RETURN [r IN $rows | r.k] AS v", given, [{"v": [2, 1]}]),
        ("RETURN [r IN $rows WHERE r.k = 1 | r] AS v", given, [{"v": [{"k": 1}]}]),
        ("RETURN reduce(s = 0, r IN $rows | s + r.k) AS v", given, [{"v": 3}]),
        ("RETURN any(r IN $rows WHERE r.k = 2) AS v", given, [{"v": True}]),
        ("RETURN head($rows).k AS v, $row['name'] AS n", given, [{"v": 2, "n": "x"}]),
        ("RETURN $row.m.a[1] AS v", given, [{"v": "b"}]),
        ("WITH $row AS r RETURN r.k AS v, r AS w", given, [{"v": 2, "w": row}]),
        ("UNWIND $rows AS row RETURN collect(row) AS v", given, [{"v": given["rows"]}]),
        (
            "UNWIND $rows AS row WITH collect(row) AS all UNWIND all AS r RETURN r.k AS v ORDER BY v",
            given,
            [{"v": 1}, {"v": 2}],
        ),
    ]
    assert not _wrong(server, asked)


def test_the_properties_of_a_map_are_the_map(server):
    """properties(m) of a map an UNWIND, a WITH or the client gives is that map, as in Neo4j; of a
    node, its properties."""
    row = {"k": 2, "name": "x"}
    rows = [row, {"k": 1, "name": "7"}]
    written = _literal(rows)
    asked = [
        ("RETURN properties($row) AS p", {"row": row}, [{"p": row}]),
        ("RETURN properties($row).name AS p", {"row": row}, [{"p": "x"}]),
        ("WITH $row AS m RETURN properties(m) AS p", {"row": row}, [{"p": row}]),
        ("RETURN properties({a: 1}) AS p", {}, [{"p": {"a": 1}}]),
        ("RETURN properties({a: 1}).a AS p", {}, [{"p": 1}]),
    ]
    for said, given in (("$rows", {"rows": rows}), (written, {})):
        unwound = f"UNWIND {said} AS row "
        asked += [
            (
                unwound + "RETURN properties(row) AS p ORDER BY row.k",
                given,
                [{"p": r} for r in rows[::-1]],
            ),
            (unwound + "RETURN properties(row).k AS k ORDER BY k", given, [{"k": 1}, {"k": 2}]),
            (
                unwound
                + "MATCH (n:Trips) WHERE n.id = properties(row).k RETURN n.id AS v ORDER BY v",
                given,
                [{"v": 1}, {"v": 2}],
            ),
        ]
    asked.append(("MATCH (n:Trips) WHERE n.id = 1 RETURN properties(n).id AS v", {}, [{"v": 1}]))
    assert not _wrong(server, asked)


@pytest.mark.parametrize("first", [True, False], ids=["given-first", "written-first"])
def test_a_list_of_a_given_map_and_a_written_one_unwinds_to_both(server, first):
    """UNWIND [$row, {k: 5}]: each map read by key, a key one map lacks null in the other."""
    row = {"k": 2, "name": "x"}
    listed = "[$row, {k: 5}]" if first else "[{k: 5}, $row]"
    given = {"row": row}
    asked = [
        (f"UNWIND {listed} AS r RETURN r.k AS k ORDER BY k", given, [{"k": 2}, {"k": 5}]),
        (
            f"UNWIND {listed} AS r RETURN r.k + 1 AS k, r.name AS n ORDER BY k",
            given,
            [{"k": 3, "n": "x"}, {"k": 6, "n": None}],
        ),
        (
            f"UNWIND {listed} AS r MATCH (n:Trips) WHERE n.id = r.k RETURN n.id AS v",
            given,
            [{"v": 2}],
        ),
        (
            f"UNWIND {listed} AS r RETURN r ORDER BY r.k",
            given,
            [{"r": row}, {"r": {"k": 5}}],
        ),
        (f"RETURN [r IN {listed} | r.k] AS ks", given, [{"ks": [2, 5] if first else [5, 2]}]),
        (f"UNWIND ({listed}) AS r RETURN r.k AS k ORDER BY k", given, [{"k": 2}, {"k": 5}]),
    ]
    assert not _wrong(server, asked)


def test_a_date_and_a_uuid_are_compared_as_their_column(server):
    day, at = dt.date(2024, 1, 1), dt.datetime(2024, 1, 1, 1, 17, 43, 500000)
    read = "UNWIND $rows AS row MATCH (n:Trips) WHERE n.{} = row.v RETURN n.id AS id"
    one = [{"id": 1}]
    for ask, rows in (
        (_http, [("day", day.isoformat()), ("droppedOff", at.isoformat()), ("code", _CODE)]),
        (_bolt, [("day", day), ("droppedOff", at), ("code", _CODE)]),
    ):
        for column, value in rows:
            assert ask(server, read.format(column), {"rows": [{"v": value}]}) == one, column
    from neo4j.time import Date

    answered = _bolt(server, "UNWIND $rows AS row RETURN row, row.v AS v", {"rows": [{"v": day}]})
    assert answered == [{"row": {"v": Date(2024, 1, 1)}, "v": Date(2024, 1, 1)}]


@pytest.mark.parametrize("written", [False, True], ids=["parameter", "literal"])
@pytest.mark.parametrize("label", ["Trips", "Rides"])
def test_a_key_is_set_as_the_value_it_is(server, label, written):
    rows = _rows(server, f"(n:{label})")
    said, given = (_literal(rows), {}) if written else ("$rows", {"rows": rows})
    prop = f"{label.lower()}{'w' if written else 'p'}"
    held = "RETURN n.{0}_s AS s, n.{0}_n AS n, n.{0}_b AS b ORDER BY s".format(prop)
    values = "SET n.{0}_s = row.s, n.{0}_n = row.name, n.{0}_b = row.b".format(prop)
    # Integers and floats one statement sets: each as the value it is (Neo4j).
    expected = [{"s": 1.5, "n": "7", "b": True}, {"s": 2, "n": "x", "b": False}]
    for match in ("id(n) = row.id", "n.id = row.k"):
        for ask in (_http, _bolt):
            unwound = f"UNWIND {said} AS row MATCH (n:{label}) WHERE {match} {values} {held}"
            assert _typed(ask(server, unwound, given)) == _typed(expected)
            read = f"MATCH (n:{label}) WHERE n.{prop}_n IS NOT NULL {held}"
            assert _typed(ask(server, read, {})) == _typed(expected)
            ask(server, f"MATCH (n:{label}) REMOVE n.{prop}_s, n.{prop}_n, n.{prop}_b", {})


@pytest.mark.parametrize("label", ["Trips", "Rides"])
def test_a_property_set_of_integers_and_floats_is_read_as_numbers(server, label):
    """Each node's value as it was set (Neo4j), and computed with, compared and ordered by as the
    number it is."""
    rows = [{"k": 1, "s": 1.5}, {"k": 2, "s": 2}, {"k": 3, "s": 3}]
    prop = f"{label.lower()}_num"
    setting = f"UNWIND $rows AS row MATCH (n:{label}) WHERE n.id = row.k SET n.{prop} = row.s"
    _http(server, setting, {"rows": rows})
    try:
        matched = f"MATCH (n:{label}) WHERE n.{prop} IS NOT NULL "
        asked = [
            (matched + f"RETURN n.{prop} AS v ORDER BY v", {}, [{"v": 1.5}, {"v": 2}, {"v": 3}]),
            (matched + f"RETURN n.{prop} AS v ORDER BY v DESC LIMIT 1", {}, [{"v": 3}]),
            (matched + f"RETURN sum(n.{prop}) AS v", {}, [{"v": 6.5}]),
            (matched + f"RETURN avg(n.{prop}) AS v", {}, [{"v": 6.5 / 3}]),
            (matched + f"RETURN max(n.{prop}) AS a, min(n.{prop}) AS b", {}, [{"a": 3, "b": 1.5}]),
            (matched + f"AND n.{prop} > 1.5 RETURN n.id AS v ORDER BY v", {}, [{"v": 2}, {"v": 3}]),
            (matched + f"AND n.{prop} = 2 RETURN n.id AS v", {}, [{"v": 2}]),
            (
                matched + f"RETURN n.{prop} + 1 AS v ORDER BY v",
                {},
                [{"v": 2.5}, {"v": 3}, {"v": 4}],
            ),
        ]
        assert not _wrong(server, asked)
    finally:
        _http(server, f"MATCH (n:{label}) REMOVE n.{prop}", {})


@pytest.mark.parametrize("label", ["Trips", "Rides"])
def test_an_id_key_is_compared_as_the_value_it_is(server, label):
    """``n.id = row.id`` (#2 of the report): never the key's text beside the column's number."""
    rows = [{"id": 1}, {"id": 2}]
    read = "UNWIND {} AS row MATCH (n:{}) WHERE n.id = row.id RETURN n.id AS v ORDER BY v"
    expected = [{"v": 1}, {"v": 2}]
    asked = [
        (read.format("$rows", label), {"rows": rows}, expected),
        (read.format(_literal(rows), label), {}, expected),
    ]
    assert not _wrong(server, asked)


@pytest.mark.parametrize("label", ["Trips", "Rides"])
def test_a_kept_translation_reads_each_requests_values(server, label):
    """The same text and key types with other values: the nodes of these values, never of the
    values the translation was first made for."""
    ids = [r["i"] for r in _http(server, f"MATCH (n:{label}) RETURN id(n) AS i ORDER BY n.id", {})]
    by_key = f"UNWIND $rows AS row MATCH (n:{label}) WHERE n.id = row.k RETURN n.id AS v"
    by_id = f"UNWIND $rows AS row MATCH (n:{label}) WHERE id(n) = row.id RETURN n.id AS v"
    asked = []
    for at in (0, 1, 2):
        asked += [
            (by_key, {"rows": [{"k": at + 1}]}, [{"v": at + 1}]),
            (by_id, {"rows": [{"id": ids[at]}]}, [{"v": at + 1}]),
        ]
    assert not _wrong(server, asked)


def test_a_whole_map_is_set_as_the_values_it_holds(server):
    """SET s = row, SET s += row and SET n += row.props: each value as the map gives it, a date
    over Bolt a date."""
    from neo4j.time import Date

    day = dt.date(2024, 1, 1)
    rows = [{"k": 1, "name": "x", "on": day, "props": {"a": 1, "b": "y"}}]
    made = "UNWIND $rows AS row CREATE (s:Batch) SET s = row"
    _bolt(server, made.replace("SET s = row", "SET s = row.props"), {"rows": rows})
    assert _bolt(server, "MATCH (s:Batch) RETURN s.a AS a, s.b AS b", {}) == [{"a": 1, "b": "y"}]
    _bolt(server, "MATCH (s:Batch) DETACH DELETE s", {})
    flat = [{k: v for k, v in r.items() if k != "props"} for r in rows]
    _bolt(server, made, {"rows": flat})
    read = "MATCH (s:Batch) RETURN s.k AS k, s.name AS name, s.on AS on"
    assert _bolt(server, read, {}) == [{"k": 1, "name": "x", "on": Date(2024, 1, 1)}]
    added = "UNWIND $rows AS row MATCH (s:Batch {k: row.k}) SET s += row RETURN s.z AS z"
    assert _bolt(server, added, {"rows": [{"k": 1, "z": 2.5}]}) == [{"z": 2.5}]
    _bolt(server, "MATCH (s:Batch) DETACH DELETE s", {})
    trips = "UNWIND $rows AS row MATCH (n:Trips) WHERE n.id = row.k SET n += row.props"
    _http(server, trips, {"rows": [{"k": 1, "props": {"a": 1, "b": "y"}}]})
    held = "MATCH (n:Trips) WHERE n.a IS NOT NULL RETURN n.id AS id, n.a AS a, n.b AS b"
    for ask in (_http, _bolt):
        assert ask(server, held, {}) == [{"id": 1, "a": 1, "b": "y"}]
    _http(server, "MATCH (n:Trips) REMOVE n.a, n.b", {})


def test_a_node_of_any_of_several_labels_is_read_of_each(server):
    """(n:A|B) and n:A OR n:B: a table's label, its type name carrying its domain, beside a graph
    session's own."""
    made = "UNWIND $rows AS row CREATE (s:Scratch {n: row.k, name: row.name}) RETURN s.n AS n"
    rows = [{"k": 1, "name": "x"}, {"k": 2, "name": "7"}]
    assert _http(server, made, {"rows": rows}) == [{"n": 1}, {"n": 2}]
    merged = "UNWIND $rows AS row MERGE (s:Scratch {n: row.k}) SET s.name = row.name"
    _http(server, merged, {"rows": rows})
    for test in ("(n:{}|Scratch)", "(n:Scratch|{})", "(n) WHERE n:{} OR n:Scratch"):
        for label in ("Trips", "Rides"):
            query = f"MATCH {test.format(label)} RETURN labels(n)[0] AS l, count(*) AS c ORDER BY l"
            expected = [{"l": f"Sales:{label}", "c": 3}, {"l": "Scratch", "c": 2}]
            counted = [ask(server, query, {}) for ask in (_http, _bolt)]
            assert counted == [expected, expected], query


def test_every_value_a_map_holds_is_read_back():
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from provisa.gql.spatial import Point

    held = {
        "day": dt.date(2024, 1, 1),
        "at": dt.datetime(2024, 1, 1, 1, 2, 3, 4, tzinfo=ZoneInfo("Europe/Paris")),
        "d": Decimal("1.20"),
        "raw": b"\x00\xff",
        "p": Point(7203, (1.0, 2.0)),
        "inf": float("inf"),
        "deep": [{"a": [1, None, {"b": 2.0}]}],
    }
    assert given_maps.key_types([held])["day"].type == "DATE"
    assert given_maps.decoded(json.loads(given_maps.encoded([held]))) == [held]
