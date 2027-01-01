# Copyright (c) 2026 Kenneth Stott
# Canary: a36e2f5a-b3f6-4a41-a1ae-f72bf475a675
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher's ``x IN $list`` and ``NOT x IN $list`` answer the list the client gives, over HTTP and
Bolt, read on its source directly and on the engine, with Neo4j's null rules (REQ-2168): null IN a
list is null but for an empty one, and a value not found in a list holding a null is null.

One launch over a PostgreSQL source and a SQLite one, each holding the same trips. What each other
dialect is sent of a bound list is checked as the statement its driver is given."""

# Requirements: REQ-2168, REQ-913

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

import pytest
import sqlglot

from provisa.cypher.parser import parse_cypher
from provisa.executor.trino_flight import render_param
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler import bind_style, bound_lists
from provisa.transpiler.dialect_capabilities import CAPABILITIES, unsupported
from provisa.transpiler.transpile import lowered_statement, transpile_bound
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
_CODES = f"""
ALTER TABLE public.trips ADD code uuid;
UPDATE public.trips SET code = '{_CODE}' WHERE id = 1;
UPDATE public.trips SET code = 'ffffffff-ffff-ffff-ffff-ffffffffffff' WHERE id = 3
"""
#: The trips the harness makes: what each column of them holds, by id.
_HELD: dict[str, dict[int, Any]] = {
    "id": {1: 1, 2: 2, 3: 3},
    "zone": {1: 'Ün"it\\', 2: None, 3: ""},
    "distance": {1: 1.72, 2: None, 3: 1e-7},
    "code": {1: _CODE, 2: None, 3: "ffffffff-ffff-ffff-ffff-ffffffffffff"},
    "day": {1: dt.date(2024, 1, 1), 2: None, 3: dt.date(1999, 12, 31)},
    "pickedUp": {
        1: dt.datetime(2023, 12, 31, 22, 57, 55, tzinfo=dt.UTC),
        2: None,
        3: dt.datetime(1999, 12, 31, 23, 59, 59, 123456, tzinfo=dt.UTC),
    },
    "droppedOff": {
        1: dt.datetime(2024, 1, 1, 1, 17, 43, 500000),
        2: None,
        3: dt.datetime(1999, 12, 31),
    },
}
_LISTS: list[tuple[str, list[Any]]] = [
    ("id", [1]),
    ("id", [1, 2, 99]),
    ("id", []),
    ("id", [3, None]),
    ("id", [None]),
    ("zone", ['Ün"it\\', "it's 100% :p1 ?"]),
    ("zone", [""]),
    ("zone", []),
    ("zone", ["", None]),
    ("distance", [1.72, 5.5]),
    ("distance", [1, 1.72]),
    ("id", [1, 2.5]),
    ("code", [_CODE]),
    ("code", []),
    ("code", [_CODE, None]),
    ("day", [dt.date(2024, 1, 1), dt.date(2020, 2, 2)]),
    ("day", []),
    ("day", [dt.date(1999, 12, 31), None]),
    ("droppedOff", [dt.datetime(2024, 1, 1, 1, 17, 43, 500000), None]),
    ("droppedOff", []),
    ("pickedUp", [dt.datetime(2023, 12, 31, 22, 57, 55, tzinfo=dt.UTC)]),
    ("pickedUp", [dt.datetime(1999, 12, 31, 23, 59, 59, 123456, tzinfo=dt.UTC), None]),
]


def _found(value: Any, listed: list[Any]) -> bool | None:
    """``value IN listed`` as Neo4j answers it."""
    if not listed:
        return False
    if value is None:
        return None
    if value in [v for v in listed if v is not None]:
        return True
    return None if None in listed else False


def _expected(column: str, listed: list[Any], wanted: bool) -> list[int]:
    return [id_ for id_, value in _HELD[column].items() if _found(value, listed) is wanted]


@pytest.fixture(scope="module")
def server(postgres, tmp_path_factory):  # noqa: F811
    path = tmp_path_factory.mktemp("lists") / "rides.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE rides (id INTEGER PRIMARY KEY, zone TEXT, distance REAL)")
        conn.executemany(
            "INSERT INTO rides VALUES (?, ?, ?)",
            [(i, _HELD["zone"][i], _HELD["distance"][i]) for i in _HELD["id"]],
        )
    conn.close()
    sales = _config("127.0.0.1", postgres.port, "provisa_cypher_lists")["sources"][0]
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
        "provisa_cypher_lists",
        env={"PROVISA_ENGINE": "duckdb"},
        setup=_TRIPS_TABLE + ";" + _CODES,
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
        # The engine is to run the join: with rows of one table held hot by an earlier join
        # (REQ-236) it goes straight to the other's source (REQ-863).
        cache={"enabled": False},
    ) as boot:
        yield boot


def _sent(boot: WorkerBoot, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    """The status and document of the answer."""
    headers = {"X-Provisa-Role": "org_admin"}
    with _connect(boot) as sock:
        answer = _send(sock, "POST", path, json.dumps(body).encode(), headers)
    return answer.status, json.loads(answer.body)


def _as_json(listed: list[Any]) -> list[Any]:
    return [v.isoformat() if isinstance(v, dt.date) else v for v in listed]


def _http(boot: WorkerBoot, query: str, listed: list[Any]) -> list[int] | tuple[int, Any]:
    """The ids answered; a refusal is its status and document."""
    given = {"query": query, "variables": {"v": _as_json(listed)}}
    status, document = _sent(boot, "/data/cypher", given)
    return [row["id"] for row in document["rows"]] if status == 200 else (status, document)


def _route(boot: WorkerBoot, query: str, listed: list[Any]) -> tuple[str, str]:
    """The route the statement takes and the dialect it is written in, as its EXPLAIN says."""
    given = {"language": "cypher", "statement": query, "arguments": {"v": _as_json(listed)}}
    status, document = _sent(boot, "/data/explain", given)
    assert status == 200, document
    (explained,) = document["statements"]
    return explained["route"], explained["dialect"]


def _bolt(boot: WorkerBoot, query: str, listed: list[Any]) -> list[int] | str:
    """The ids answered; a refusal is its message."""
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=("org_admin", "")) as driver, driver.session() as session:
        try:
            return [row["id"] for row in session.run(query, v=listed)]
        except Neo4jError as refused:
            return str(refused)


_ROUTES = [
    pytest.param("(t:Trips)", ("DIRECT", "postgres"), id="postgresql"),
    pytest.param("(t:Rides)", ("DIRECT", "sqlite"), id="sqlite"),
    # Of two sources: the engine's.
    pytest.param("(t:Trips)-[]->(r:Rides)", ("ENGINE", "duckdb"), id="engine"),
]


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
@pytest.mark.parametrize("negated", [False, True], ids=["in", "not in"])
def test_a_list_the_client_gives_is_answered(server, matched, route, negated):
    """One text for every list, so the lists of a column share its kept translation."""
    asked = [(c, v) for c, v in _LISTS if "t:Trips" in matched or c in ("id", "zone", "distance")]
    wrong = []
    for column, listed in asked:
        test = f"t.{column} IN $v"
        query = (
            f"MATCH {matched} WHERE {f'NOT {test}' if negated else test} "
            "RETURN t.id AS id ORDER BY id"
        )
        expected = _expected(column, listed, not negated)
        answered = _http(server, query, listed)
        over_bolt = _bolt(server, query, listed)
        if not answered == over_bolt == expected:
            wrong.append((column, listed, expected, answered, over_bolt))
    assert not wrong
    for column, listed in asked:
        read = f"MATCH {matched} WHERE t.{column} IN $v RETURN t.id AS id"
        assert _route(server, read, listed) == route


_EMPTY = CypherLabelMap(nodes={}, relationships={})
_KEPT = 'SELECT "id" FROM "t" WHERE {}'
_IN, _NOT_IN = '"id" = ANY($1)', 'NOT ("id" = ANY($1))'


def test_the_statement_names_the_list_and_never_its_values():
    """A translation is kept for every list (``cypher_plan.parameter_shape`` tells none apart)."""
    said = {
        cypher_to_sql(
            parse_cypher("UNWIND [1, 2] AS x WITH x WHERE x IN $v RETURN x"), _EMPTY, {"v": v}
        )[0].sql(dialect="postgres")
        for v in ([1], [], [1, None], ["a", "b"])
    }
    (text,) = said
    assert "= ANY($1)" in text


#: How a driver of each dialect that compares with no list takes its values.
_DRIVERS = {
    "trino": bind_style.QMARK,
    "presto": bind_style.QMARK,
    "athena": bind_style.PYFORMAT,
    "snowflake": bind_style.PYFORMAT,
    "tsql": bind_style.QMARK,
    "redshift": bind_style.PYFORMAT,
    "mysql": bind_style.FORMAT,
    "singlestore": bind_style.FORMAT,
    "sqlite": bind_style.NAMED,
    "oracle": bind_style.NUMERIC,
    "hive": bind_style.PYFORMAT,
    "exasol": bind_style.INLINE,
    "druid": bind_style.NAMED,
    "db2": bind_style.NAMED,
    "saphana": bind_style.NAMED,
}


def _bound(dialect: str, test: str, values: list[Any], style: Any = None):
    said = _KEPT.format(test)
    once = transpile_bound(said, dialect, style or _DRIVERS[dialect], values, generated=True)
    kept = lowered_statement(said, dialect, generated=True).bound(
        style or _DRIVERS[dialect], values
    )
    assert (once.text, once.values) == (kept.text, kept.values)
    return kept


def test_every_dialect_a_statement_is_sent_to_answers_a_bound_list():
    own = {"postgres", "duckdb", "clickhouse", "bigquery", "databricks"}
    assert set(_DRIVERS) == bound_lists.WITHOUT_LISTS
    # Qdrant is sent no SQL.
    assert set(CAPABILITIES) - {"qdrant"} <= own | bound_lists.WITHOUT_LISTS
    tree = sqlglot.parse_one(_KEPT.format(_IN), read="postgres")
    assert all(unsupported(_KEPT.format(_IN), tree, dialect) is None for dialect in CAPABILITIES)


@pytest.mark.parametrize("dialect", sorted(_DRIVERS))
@pytest.mark.parametrize("test", [_IN, _NOT_IN], ids=["in", "not in"])
def test_a_dialect_that_compares_with_no_list_is_sent_its_elements(dialect, test):
    filled = _bound(dialect, test, [[7, None, 9]])
    empty = _bound(dialect, test, [[]])
    null = _bound(dialect, test, [None])
    for bound in (filled, empty, null):
        assert "ANY" not in bound.text.upper()
        assert not any(isinstance(v, list) for v in bound.values)
    assert " IN (" in filled.text
    if dialect == "exasol":  # its driver sends no values: they are written
        assert "IN (7, NULL, 9)" in filled.text
    else:
        assert [v for v in filled.values if v is not None] == [7, 9]
    assert "1 = 0" in empty.text and empty.values == ()
    assert "NULL = NULL" in null.text and null.values == ()


def test_the_trino_engine_is_sent_its_elements():
    style = bind_style.trino_execute_immediate(render_param, compiled=True)
    lowered = lowered_statement(_KEPT.format(_IN + ' AND "n" > $2'), "trino", generated=True)
    bound = lowered.bound(style, [[7, None], 3], wrap=bind_style.execute_immediate)
    assert "IN (?, ?)" in bound.text and "ANY" not in bound.text
    assert bound.text.endswith("USING 7,NULL,3")
    again = lowered.bound(style, [[], 3], wrap=bind_style.execute_immediate)
    assert "1 = 0" in again.text and again.text.endswith("USING 3")


@pytest.mark.parametrize(
    ("test", "values", "ids"),
    [
        ('"n" = ANY($1) AND "n" < $2', [[1, 3], 3], [1]),
        ('"n" = ANY($1) OR "id" = ANY($1)', [[2]], [2]),
        ('"n" <> ALL($1)', [[1]], [3]),
        ('"n" <> ALL($1)', [[]], [1, 2, 3]),
        ('"n" > ANY($1)', [[1, None]], [3]),
        ('"n" >= ALL($1)', [[1, 3]], [3]),
        ('"n" = ANY($1::bigint[])', [[1, 3]], [1, 3]),
        ('("n" = ANY($1)) IS NULL', [[1, None]], [2, 3]),
        ('("n" = ANY($1)) = ANY($2)', [[1], [False]], [3]),
        ('"n" = ANY($1)', [None], []),
    ],
)
def test_sqlite_answers_every_comparison_with_a_bound_list(test, values, ids):
    bound = _bound("sqlite", test, values, bind_style.QMARK)
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (id INTEGER, n INTEGER)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", [(1, 1), (2, None), (3, 3)])
        rows = conn.execute(bound.text, bound.values).fetchall()
    conn.close()
    assert sorted(id_ for (id_,) in rows) == ids
    # Each list is written of its own elements: none stays for the next.
    lowered = lowered_statement(_KEPT.format(_IN), "sqlite", generated=True)
    assert [len(lowered.bound(bind_style.QMARK, [v]).values) for v in ([1, 2], [], [3])] == [
        2,
        0,
        1,
    ]


@pytest.mark.parametrize(
    ("dialect", "element"),
    [("trino", "CAST(? AS TIMESTAMP(6))"), ("mysql", "CAST(%s AS DATETIME(6))")],
)
def test_a_time_in_a_list_keeps_its_microseconds(dialect, element):
    given = ["2024-01-01 10:00:00.123456"]
    assert f"IN ({element})" in _bound(dialect, '"at" = ANY($1::timestamp[])', [given]).text


@pytest.mark.parametrize(
    ("kind", "given", "sent"),
    [
        ("timestamp", "2024-01-01T10:00:00.5", "2024-01-01 10:00:00.500000"),
        ("timestamptz", "2024-01-01T05:00:00-05:00", "2024-01-01 10:00:00+00:00"),
        ("timestamptz", "2024-01-01T10:00:00Z", "2024-01-01 10:00:00+00:00"),
        ("timestamp", "12024-01-01 00:00:00", "12024-01-01 00:00:00"),
        ("date", "2024-01-01", "2024-01-01"),
    ],
)
def test_a_time_in_a_list_is_sent_as_every_engine_reads_it(kind, given, sent):
    assert _bound("trino", f'"at" = ANY($1::{kind}[])', [[given]]).values == (sent,)


@pytest.mark.parametrize(
    ("dialect", "style", "element"),
    [
        ("trino", bind_style.QMARK, "IN (CAST(? AS UUID))"),
        ("tsql", bind_style.QMARK, "IN (CAST(? AS UNIQUEIDENTIFIER))"),
        ("mysql", bind_style.FORMAT, "IN (%s)"),
        ("sqlite", bind_style.QMARK, "IN (?)"),
        ("bigquery", bind_style.BIGQUERY, "IN UNNEST(@p1)"),
    ],
)
def test_a_uuid_in_a_list_is_text_where_the_engine_holds_it_so(dialect, style, element):
    assert element in _bound(dialect, '"code" = ANY($1::uuid[])', [[_CODE]], style).text


def test_bigquery_casts_each_date_of_a_list():
    test = '"day" = ANY($1::date[])'
    text = _bound("bigquery", test, [["2024-01-01"]], bind_style.BIGQUERY).text
    assert "UNNEST(ARRAY(SELECT CAST(_element AS DATE) FROM UNNEST(@p1) AS _element))" in text


def test_a_kept_read_holds_no_statement_written_for_each_list():
    lowered = lowered_statement(_KEPT.format(_IN), "sqlite", generated=True)
    with pytest.raises(TypeError, match="bound list"):
        lowered.numbered(1)
