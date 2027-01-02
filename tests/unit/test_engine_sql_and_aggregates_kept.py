# Copyright (c) 2026 Kenneth Stott
# Canary: 8599089f-397c-47c6-9d98-c0176f76c5eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-24, A READ ON ANY ENGINE IS KEPT): a ``POST /data/sql`` read that the
PostgreSQL or the DuckDB engine runs as one statement, and a GraphQL aggregate on the PostgreSQL
engine, are kept for the compiled HTTP adapter, and answered and recorded as Python does.

A server of its own on each engine. Each request is sent both ways: one with a ``baggage`` header
is always Python's (tests/unit/test_http_graphql_adapter.py)."""

# Requirements: REQ-2404, REQ-1224, REQ-1682

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import importlib.util
import json
import re
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import duckdb
import psutil
import psycopg
import pyarrow as pa
import pytest
import sqlalchemy as sa
import sqlglot
import sqlglot.expressions as exp
from psycopg_pool import ConnectionPool

from provisa.api import http_graphql, http_sql, kept_reads
from provisa.api.data import endpoint_dev
from provisa.api.json_response import dumps
from provisa.cache.hot_tables import HotTableManager
from provisa.core import handed_failure
from provisa.executor.drivers.duckdb_arrow import (
    LOSSLESS_ARROW,
    engine_rows,
    written_as_its_rows,
)
from provisa.executor.drivers.postgresql import PostgreSQLDriver, _Held
from provisa.executor.json_encoders import _encoders, arrow_batches
from provisa.executor.result import QueryResult
from provisa.federation.duckdb_backend import DuckDBBackend
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.pg_runtime import PgFederationRuntime, _of_one_row, postgres_rows
from provisa.pgwire import _pipeline
from provisa.transpiler.bind_style import PYFORMAT
from provisa.transpiler.router import CODE_SOURCES, Route
from provisa.transpiler.server_functions import (
    _WRITTEN_AS_POSTGRES_OWN,
    READS_THE_SERVER,
    acts_on_its_server,
    may_be_the_databases,
    postgres_defines,
    postgres_functions,
)
from provisa.transpiler.transpile import Lowered, duckdb_lowered, lowered, written
from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.helpers import stand_in_plan
from tests.hot_rows import ProcessMarks
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled
from tests.unit import test_http_graphql_adapter as graphql
from tests.unit.table_version import VERSIONS_QUERY, version_in
from tests.unit.test_duckdb_arrow_rows import _SHAPES, _VALUES
from tests.unit.test_duckdb_engine_reads_kept import _MORE_VALUES
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    Answer,
    Records,
    _connect,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
)
from tests.unit.test_http_sql_adapter import _ask, _never_kept, _sent
from tests.unit.test_http_sql_adapter import _stays_kept as _is_kept

_ROLES = ["org_admin", "analyst", "masked", "member"]
_ROWS = 20_000

_SETUP = f"""
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, seen timestamp, day date,
    at time, fare numeric(10, 2), distance double precision, ratio real, shared boolean,
    note text, code uuid, tags jsonb, zone_id integer);
INSERT INTO public.trips VALUES
    (1, 9007199254740993, '2024-01-01 00:00Z', '2024-01-01 00:00', '2024-01-01', '08:30', 10.50,
     1.25, 0.1, true, 'plain', '00000000-0000-0000-0000-000000000007',
     '{{"b": 1.50, "a": [1, null]}}', 1),
    (2, -1, '2024-07-01 12:30:45.123456Z', '2024-07-01 12:30:45.5', '1999-12-31', '23:59:59.5',
     0.00, 1e300, 1e30, false, 'é "q" \\ ' || chr(8232), NULL, '"text"', 2),
    (3, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (4, 0, 'infinity', '-infinity', 'infinity', '00:00', -7.25, 'NaN', '-Infinity', true, '',
     NULL, 'null', 1);
CREATE TABLE public.zones (id integer PRIMARY KEY, name text);
INSERT INTO public.zones VALUES (1, 'north'), (2, 'south');
CREATE TABLE public.many (id integer PRIMARY KEY, label text);
INSERT INTO public.many SELECT i, 'label ' || i FROM generate_series(1, {_ROWS}) i;
CREATE TABLE public.live_trips AS SELECT id, note, fare, zone_id FROM public.trips;
CREATE TABLE public.live_zones AS SELECT * FROM public.zones;
CREATE TABLE public.leaving AS SELECT * FROM public.zones;
CREATE SEQUENCE public.begun;
CREATE TABLE public.pace AS SELECT 0.0::float8 AS seconds;
CREATE FUNCTION public.begins() RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER AS $$
BEGIN
    PERFORM nextval('public.begun');
    PERFORM pg_sleep(seconds) FROM public.pace;
    RETURN true;
END $$;
CREATE VIEW public.live_slow AS
    SELECT id, note, zone_id FROM public.live_trips WHERE id = 1 AND public.begins();
CREATE FUNCTION public.sets_zone(z text) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
BEGIN PERFORM set_config('TimeZone', z, false); RETURN 1; END $$;
CREATE FUNCTION public.takes_lock(k bigint) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
BEGIN PERFORM pg_try_advisory_lock(k); RETURN 1; END $$;
CREATE FUNCTION public.makes_table(k bigint) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
BEGIN EXECUTE format('CREATE TEMP TABLE IF NOT EXISTS made_%s (a integer)', k); RETURN 1; END $$;
CREATE FUNCTION public.hex(k integer) RETURNS integer LANGUAGE sql VOLATILE AS
    $$ SELECT public.takes_lock(k) $$;
CREATE FUNCTION public.locks_row(r record) RETURNS integer LANGUAGE plpgsql VOLATILE AS
    $$ BEGIN RETURN public.takes_lock(r.a); END $$;
CREATE DOMAIN public.locking AS integer CHECK (public.takes_lock(VALUE) = 1);
CREATE VIEW public.live_zoned AS SELECT id, name, public.sets_zone('Asia/Tokyo')
    + public.takes_lock(9700) + public.makes_table(9700) AS told FROM public.zones;
"""
_TRIPS = {
    "id": "integer",
    "meter": "bigint",
    "picked_up": "timestamp with time zone",
    "seen": "timestamp",
    "day": "date",
    "at": "time",
    "fare": "decimal(10,2)",
    "distance": "double",
    "ratio": "real",
    "shared": "boolean",
    "note": "varchar",
    "code": "uuid",
    "tags": "jsonb",
    "zone_id": "integer",
}
_ZONES = {"id": "integer", "name": "varchar"}


def _table(source: str, name: str, columns: dict[str, str], *, copied: bool) -> dict[str, Any]:
    masks = [
        {"to": ["org_admin", "analyst", "member"], "mask": None},
        {"mask": {"type": "constant", "value": None}},
    ]
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        # REQ-236: rows held in memory are read in the table's place, by Python.
        "hot": False,
        "enable_aggregates": True,
        **({"replicate": 0, "cache_ttl": 86_400} if copied else {}),
        "columns": [
            {
                "name": column,
                "data_type": data_type,
                "visible_to": _ROLES,
                "is_primary_key": column == "id",
                **({"masks": masks} if column == "distance" else {}),
            }
            for column, data_type in columns.items()
        ],
    }


def _zone_of(trips: str, zones: str, alias: str = "zone") -> dict[str, Any]:
    return {
        "id": f"{trips}-{alias}",
        "source_table_id": trips,
        "target_table_id": zones,
        "source_column": "zone_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "graphql_alias": alias,
    }


def _role(name: str, **more: Any) -> dict[str, Any]:
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": ["query_development"],
        "domain_access": ["*"],
        **more,
    }


@contextmanager
def _launched(
    postgres: Any, engine: str, *, auth: dict[str, Any] | None = None
) -> Iterator[WorkerBoot]:
    database = f"provisa_kept_sql_on_{engine}{'' if auth is None else '_secured'}"
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    env = {
        "PROVISA_REDIRECT_ENABLED": "false",
        "PROVISA_SOURCE_INDEXES_MINUTES": "1440",
        # More than one batch: an aggregate's one row is no fewer for it.
        "PROVISA_DEFAULT_ROW_LIMIT": "100000",
    }
    if engine == "pg":
        env["PROVISA_ENGINE_URL"] = env["PROVISA_MATERIALIZE_URL"] = postgres.dsn(database)
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        app="tests.kept_reads_main:app",
        database=database,
        engine=engine,
        extra_config={
            "federation_engine": engine,
            "domains": [
                {"id": "sales", "description": "boot harness"},
                {"id": "hr", "description": "Holds no table."},
            ],
            **({} if auth is None else {"auth": auth}),
            "server": {"config_reload_interval": 0.5},
            "sources": [sales, fares, {**fares, "id": "places-pg"}],
            "tables": [
                config["tables"][0],
                _table("fares-pg", "trips", _TRIPS, copied=True),
                _table(
                    "fares-pg",
                    "many",
                    {"id": "integer", "label": "varchar"},
                    copied=True,
                ),
                _table("places-pg", "zones", _ZONES, copied=True),
                _table(
                    "fares-pg",
                    "live_trips",
                    {
                        "id": "integer",
                        "note": "varchar",
                        "fare": "decimal(10,2)",
                        "zone_id": "integer",
                    },
                    copied=False,
                ),
                _table("places-pg", "live_zones", _ZONES, copied=False),
                _table("places-pg", "leaving", _ZONES, copied=False),
                _table("places-pg", "live_zoned", {**_ZONES, "told": "integer"}, copied=False),
                _table(
                    "fares-pg",
                    "live_slow",
                    {"id": "integer", "note": "varchar", "zone_id": "integer"},
                    copied=False,
                ),
                {
                    "source_id": "__derived__",
                    "domain_id": "sales",
                    "schema": "sales",
                    "table": "slowed",
                    "enable_aggregates": True,
                    "view_sql": 'SELECT "t"."id", "t"."note", "z"."name" FROM "sales"."live_slow" '
                    '"t" JOIN "sales"."zones" "z" ON "t"."zone_id" = "z"."id"',
                    "columns": [
                        {"name": column, "data_type": data_type, "visible_to": _ROLES}
                        for column, data_type in (
                            ("id", "integer"),
                            ("note", "varchar"),
                            ("name", "varchar"),
                        )
                    ],
                },
            ],
            "relationships": [
                _zone_of("trips", "zones"),
                _zone_of("live_trips", "live_zones"),
                # The two sources are one database: only with a copy is it the engine that joins them.
                _zone_of("live_slow", "zones"),
                _zone_of("live_trips", "zones", "copied"),
                _zone_of("trips", "live_zones", "live"),
                _zone_of("trips", "leaving", "leaving"),
            ],
            "roles": [_role("masked"), _role("member", session_vars={"zone": "1"})],
            "rls_rules": [
                *(
                    {
                        "description": "Test rule.",
                        "table_id": table,
                        "role_id": "masked",
                        "filter": "id <> 2",
                    }
                    for table in ("trips", "live_trips")
                ),
                {
                    "description": "Test rule.",
                    "table_id": "trips",
                    "role_id": "member",
                    "filter": "zone_id = CAST(current_setting('provisa.zone') AS INTEGER)",
                },
            ],
        },
        env=env,
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(_SETUP.encode())
        for statement in source_login.grant_statements("public"):
            conn.execute(statement)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
        yield boot
    finally:
        said = boot.log_text()
        print(*sorted({s for s in said.splitlines() if " is not kept: " in s}), sep="\n")
        print(said[-3000:])
        boot.cleanup()
        boot.drop_database()


@pytest.fixture(scope="module")
def postgres(embedded_postgres_fdw):
    with psycopg.connect(embedded_postgres_fdw.dsn(), autocommit=True) as conn:
        for statement in source_login.create_statements("provisa"):
            conn.execute(statement)
        yield embedded_postgres_fdw
        conn.execute(f"DROP OWNED BY {source_login.USER}".encode())
        conn.execute(f"DROP ROLE {source_login.USER}".encode())


@pytest.fixture(scope="module", params=["pg", "duckdb"])
def on(request, postgres):
    """A server on each engine, and the records it writes."""
    with _launched(postgres, request.param) as boot:
        yield SimpleNamespace(engine=request.param, boot=boot, records=Records(boot))


def _stays_kept(boot: WorkerBoot, *asked: Any, **how: Any) -> None:
    """:func:`_is_kept`, saying why the last read was not."""
    try:
        _is_kept(boot, *asked, **how)
    except AssertionError as failed:
        answer = how.pop("ask", _ask)(boot, *asked, **how)
        raise AssertionError(_state(boot)["why"], answer) from failed


_ALL = ", ".join(_TRIPS)
READS: dict[str, tuple[str, list[Any] | None]] = {
    "every kind of value": (f"SELECT {_ALL} FROM sales.trips ORDER BY id", None),
    "no row": ("SELECT id, fare FROM sales.trips WHERE id = 99", None),
    "a bound number": ("SELECT id, note FROM sales.trips WHERE id > $1 ORDER BY id", [1]),
    "bound text": ("SELECT id, note FROM sales.trips WHERE note = $1", ["plain"]),
    "a limit": ("SELECT id, fare FROM sales.trips ORDER BY id LIMIT 2", None),
    "a join of two sources": (
        "SELECT t.id, t.fare, z.name FROM sales.trips t JOIN sales.zones z "
        "ON t.zone_id = z.id ORDER BY t.id",
        None,
    ),
    "a join read at its sources": (
        "SELECT t.id, t.note, z.name FROM sales.live_trips t JOIN sales.live_zones z "
        "ON t.zone_id = z.id ORDER BY t.id",
        None,
    ),
    "an aggregate": (
        "SELECT count(*) AS n, sum(fare) AS total, sum(meter) AS meters, avg(fare) AS mean, "
        "max(day) AS latest FROM sales.trips WHERE id <= $1",
        [3],
    ),
    "groups": (
        "SELECT zone_id, count(*) AS n, min(note) AS first FROM sales.trips "
        "GROUP BY zone_id ORDER BY zone_id",
        None,
    ),
}


def _is_pythons_own(on: Any, ask: Any, *asked: Any, records: int, logged: bool, **how: Any) -> Any:
    """The adapter's answer to one more request, which is Python's to the byte and leaves the
    records Python's own leaves."""
    pythons = ask(on.boot, *asked, **how, **_PYTHONS)
    assert pythons.status == 200, pythons
    _stays_kept(on.boot, *asked, ask=ask, **how)
    on.records.settled()
    served = _state(on.boot)["served"]
    assert ask(on.boot, *asked, **how) == pythons
    assert _state(on.boot)["served"] == served + 1
    if logged:
        kept = on.records.take(records)
        ask(on.boot, *asked, **how, **_PYTHONS)
        assert kept == on.records.take(records)
    else:
        ask(on.boot, *asked, **how, **_PYTHONS)
        assert on.records.rest() == []
    return pythons


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_sql_read_is_answered_and_recorded_as_python_does(on, name, role, logged):
    """The masked role's row rule and mask hold in the kept statement, as in Python's."""
    sql, params = READS[name]
    _query_log(on.boot, logged)
    answer = _is_pythons_own(on, _ask, sql, params, role=role, records=1, logged=logged)
    if name == "every kind of value":
        rows = json.loads(answer.body)["data"]["sql"]
        assert [row["id"] for row in rows] == ([1, 3, 4] if role == "masked" else [1, 2, 3, 4])
        assert (rows[0]["distance"] is None) == (role == "masked")


AGGREGATES: dict[str, tuple[str, dict[str, Any] | None]] = {
    "of every row": (
        "{ trips_aggregate { aggregate { count sum { fare meter } avg { fare } "
        "max { id ratio day } } } }",
        None,
    ),
    "of the rows a variable picks": (
        "query($n: Int!) { trips_aggregate(where: {id: {_lte: $n}}) "
        "{ aggregate { count sum { fare } } } }",
        {"n": 2},
    ),
    "of no row": (
        "{ trips_aggregate(where: {id: {_gt: 99}}) { aggregate { count sum { fare } max { id } } } }",
        None,
    ),
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", AGGREGATES)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_aggregate_is_answered_and_recorded_as_python_does(on, name, role, logged):
    query, variables = AGGREGATES[name]
    _query_log(on.boot, logged)
    answer = _is_pythons_own(
        on, graphql._ask, query, variables, role=role, records=2, logged=logged
    )
    assert "errors" not in json.loads(answer.body), answer


#: A value of each kind the engines hold, as SQL says it.
_KINDS = {
    "smallint": "CAST(id AS smallint)",
    "bigint": "CAST(9007199254740993 AS bigint)",
    "integer past 64 bits": "CAST(id AS numeric) * 100000000000000000000",
    "numeric": "CAST('1.500' AS numeric(12,3))",
    "unsized numeric": "SUM(fare) OVER ()",
    "real": "CAST(0.1 AS real)",
    "a large real": "CAST(1e30 AS real)",
    "a whole double": "CAST(3 AS double precision)",
    "a large double": "CAST(1e16 AS double precision)",
    "a small double": "CAST(0.00001 AS double precision)",
    "interval": "CAST('1 year 2 months 3 days 04:05:06.5' AS interval)",
    "time": "CAST('08:30:00.250' AS time)",
    "timestamp": "CAST('2024-01-01 10:00:00.120' AS timestamp)",
    "date": "CAST('2024-01-01' AS date)",
    "a time at the day's end": "CAST('24:00:00' AS time)",
    "a date before the calendar": "CAST('0044-03-15 BC' AS date)",
    "a date past the calendar": "CAST('12024-01-01' AS date)",
    "an infinite date": "CAST('infinity' AS date)",
    "boolean": "id > 2",
    "text of a number": "CAST(id AS varchar)",
    "a count": "COUNT(*) OVER ()",
    "a sum of integers": "SUM(id) OVER ()",
    "a sum of bigints": "SUM(meter) OVER ()",
    "an average": "AVG(id) OVER ()",
    "null": "NULL",
    "an array": "ARRAY[id, 2]",
    "an array of text": "ARRAY['a', NULL]",
}


@pytest.mark.parametrize("kind", _KINDS)
def test_each_kind_of_value_is_written_as_python_writes_it(on, kind):
    """Kept or not, no later answer differs from Python's own."""
    sql = f"SELECT id, {_KINDS[kind]} AS v FROM sales.trips ORDER BY id"
    pythons = _ask(on.boot, sql, **_PYTHONS)
    for _ in range(4):
        assert _ask(on.boot, sql) == pythons
    served = _state(on.boot)["served"]
    assert _ask(on.boot, sql) == pythons
    print(f"{on.engine}: {kind}: kept: {_state(on.boot)['served'] > served}: {pythons.body!r}")


#: A bound value where the statement does more than compare a column with it, and its values.
_GIVEN: dict[str, tuple[str, list[Any]]] = {
    "a fraction times a decimal": ("SELECT id, fare * $1 AS v FROM sales.trips ORDER BY id", [1.5]),
    "a fraction plus a decimal": ("SELECT id, fare + $1 AS v FROM sales.trips ORDER BY id", [0.1]),
    "a fraction selected": ("SELECT id, $1 AS v FROM sales.trips ORDER BY id", [1.5]),
    "a decimal over a fraction": ("SELECT id FROM sales.trips WHERE fare > $1 ORDER BY id", [0.1]),
    "a decimal that is a fraction": ("SELECT id FROM sales.trips WHERE fare = $1", [10.5]),
    "a sum over a fraction": (
        "SELECT id FROM sales.trips WHERE fare + $1 >= 10.6 ORDER BY id",
        [0.1],
    ),
    "an integer selected": ("SELECT id, $1 AS v FROM sales.trips ORDER BY id", [7]),
    "an integer divided": ("SELECT id, id / $1 AS v FROM sales.trips ORDER BY id", [2]),
    "two integers multiplied": (
        "SELECT id, $1 * $2 AS v FROM sales.trips ORDER BY id",
        [20_000, 20_001],
    ),
    "an integer past 32 bits": (
        "SELECT id, id + $1 AS v FROM sales.trips ORDER BY id",
        [3_000_000_000],
    ),
    "a boolean selected": ("SELECT id, $1 AS v FROM sales.trips ORDER BY id", [True]),
    "a boolean compared": ("SELECT id FROM sales.trips WHERE shared = $1 ORDER BY id", [True]),
    "a null selected": ("SELECT id, $1 AS v FROM sales.trips ORDER BY id", [None]),
    "a null compared": ("SELECT id FROM sales.trips WHERE note = $1 ORDER BY id", [None]),
    "text selected": ("SELECT id, $1 AS v FROM sales.trips ORDER BY id", ["a 'b' %s"]),
    "text joined on": ("SELECT id, note || $1 AS v FROM sales.trips ORDER BY id", ["!"]),
    "a list": ("SELECT id FROM sales.trips WHERE id = ANY($1) ORDER BY id", [[1, 4]]),
    "a row count": ("SELECT id FROM sales.trips ORDER BY id LIMIT $1", [2]),
    "a row count and an offset": (
        "SELECT id FROM sales.trips ORDER BY id LIMIT $1 OFFSET $2",
        [2, 1],
    ),
}


@pytest.mark.parametrize("name", _GIVEN)
def test_a_value_means_what_it_means_to_python(on, name):
    """Kept or not, no later answer differs from Python's own: its buffered read of the PostgreSQL
    engine writes a value into the statement, where a kept one binds it."""
    sql, params = _GIVEN[name]
    pythons = _ask(on.boot, sql, params, **_PYTHONS)
    for _ in range(5):
        assert _ask(on.boot, sql, params) == pythons


@pytest.mark.parametrize(
    "sql, value, kept",
    [
        ("SELECT a FROM t LIMIT $1", 5, True),
        ("SELECT a FROM t LIMIT 1 OFFSET $1", 5, True),
        ("SELECT a FROM t WHERE a = $1 LIMIT $1", 5, False),
        ("SELECT a + $1 FROM t", 5, False),
        ("SELECT a FROM t WHERE a > $1", 1.5, False),
        ("SELECT a FROM t WHERE a = ANY($1)", [1], False),
        ("SELECT $1 FROM t", "text", True),
        ("SELECT $1 FROM t", None, True),
        ("SELECT $1 FROM t", True, True),
    ],
)
def test_a_value_a_lent_read_may_give_another_type_is_pythons(sql, value, kept):
    tree = sqlglot.parse_one(sql, read="postgres")
    http_sql._check_constants(tree, [("variable", "$1", [], "Int")])
    if kept:
        http_sql._check_constants(tree, [("constant", value)])
        return
    with pytest.raises(kept_reads.Pythons, match=r"a value of its own, \$1"):
        http_sql._check_constants(tree, [("constant", value)])


def test_an_engine_that_cannot_say_how_columns_are_read_fails_no_request(monkeypatch):
    """The request is answered before the engine is asked: the read is not kept, and no more."""
    monkeypatch.setattr(
        "provisa.federation.execution_auth.plan_authorization", lambda plan: _Auth()
    )

    def fails(statement: Any, *, authorization: Any) -> Any:
        raise TimeoutError("no connection in time")

    engine = SimpleNamespace(
        bound=lambda tree, values: tree,
        lends=lambda statement: True,
        names_its_databases=lambda statement: False,
        execute_engine_lent=fails,
    )
    plan = stand_in_plan(route=Route.ENGINE, exec_params=[])
    tree = sqlglot.parse_one("SELECT 1 AS a", read="postgres")
    with pytest.raises(kept_reads.Pythons, match="no connection in time"):
        kept_reads.lent_columns(plan, tree, SimpleNamespace(federation_engine=engine))


@dataclass(frozen=True)
class _Auth:
    stamp: str = ""


def test_an_aggregate_with_its_rows_is_pythons(on):
    """As on every source: it is no streamed read."""
    query = "{ trips_aggregate(order_by: {id: asc}) { aggregate { count } nodes { id fare } } }"
    pythons = graphql._ask(on.boot, query, **_PYTHONS)
    assert _never_kept(on.boot, query, ask=graphql._ask) == pythons


def test_a_parameters_other_values_are_answered_from_the_same_read(on):
    sql, _ = READS["a bound number"]
    _stays_kept(on.boot, sql, [1])
    for value in (0, 2, 3, 99):
        served = _state(on.boot)["served"]
        kept = _ask(on.boot, sql, [value])
        assert _state(on.boot)["served"] == served + 1
        assert kept == _ask(on.boot, sql, [value], **_PYTHONS)


def test_a_sessions_value_is_read_as_python_reads_it(on):
    """REQ-1682. The PostgreSQL engine compares a column with a parameter as with the literal, as a
    PostgreSQL source does. An engine read by its own driver is Python's, as GraphQL's is."""
    sql = "SELECT id, zone_id FROM sales.trips ORDER BY id"
    pythons = _ask(on.boot, sql, role="member", **_PYTHONS)
    assert _ids(pythons) == [1, 4]
    if on.engine == "pg":
        _stays_kept(on.boot, sql, role="member")
        assert _ask(on.boot, sql, role="member") == pythons
    else:
        assert _never_kept(on.boot, sql, role="member") == pythons


def _ids(answer: Answer) -> list[int]:
    assert answer.status == 200, answer
    return [row["id"] for row in json.loads(answer.body)["data"]["sql"]]


def test_a_result_within_the_threshold_is_kept_and_one_over_it_is_pythons(on):
    """REQ-1224: the kept statement reads no more than one row past the threshold."""
    sql = "SELECT id FROM sales.many WHERE id > $1 ORDER BY id"
    _set(on.boot, redirect__enabled=True, redirect__threshold=2)
    try:
        few = [_ROWS - 2]
        _stays_kept(on.boot, sql, few)
        assert _ask(on.boot, sql, few) == _ask(on.boot, sql, few, **_PYTHONS)
        assert _ids(_ask(on.boot, sql, few)) == [_ROWS - 1, _ROWS]
        served = _state(on.boot)["served"]
        over = _ask(on.boot, sql, [0])
        assert _state(on.boot)["served"] == served
        pythons = _ask(on.boot, sql, [0], **_PYTHONS)
        assert over.status == pythons.status
        assert json.loads(over.body).keys() == json.loads(pythons.body).keys()
    finally:
        _set(on.boot, redirect__enabled=None, redirect__threshold=None)


def test_an_answer_of_many_rows_is_pythons_to_the_byte(on):
    sql = f"SELECT id, label FROM sales.many ORDER BY id LIMIT {_ROWS}"
    _query_log(on.boot, False)
    _set(on.boot, limits__default_row_limit=2 * _ROWS)
    try:
        answer = _is_pythons_own(on, _ask, sql, None, records=1, logged=False)
        assert len(_ids(answer)) == _ROWS
    finally:
        _set(on.boot, limits__default_row_limit=None)


def test_a_row_limit_that_cuts_the_answer_is_told_as_python_tells_it(on):
    sql = "SELECT t.id FROM sales.trips t WHERE t.id > $1 ORDER BY t.id"
    _set(on.boot, limits__default_row_limit=2)
    try:
        _stays_kept(on.boot, sql, [3])
        cut, served = _ask(on.boot, sql, [0]), _state(on.boot)["served"]
        assert cut == _ask(on.boot, sql, [0], **_PYTHONS)
        assert _state(on.boot)["served"] == served
        assert "warnings" in json.loads(cut.body)["extensions"]
    finally:
        _set(on.boot, limits__default_row_limit=None)


def test_the_engines_failure_is_answered_as_python_answers_it(on, postgres):
    sql, _ = READS["a join read at its sources"]
    _query_log(on.boot, True)
    _stays_kept(on.boot, sql)
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.live_trips RENAME TO trips_away")
        try:
            on.records.settled()
            failed = _ask(on.boot, sql)
            kept = on.records.rest()
            on.records.settled()
            pythons = _ask(on.boot, sql, **_PYTHONS)
            its = on.records.rest()
        finally:
            conn.execute("ALTER TABLE public.trips_away RENAME TO live_trips")
    assert failed.status == 400
    assert failed == pythons
    assert [r["status_code"] for r in kept] == [r["status_code"] for r in its] != []
    assert _ask(on.boot, sql).status == 200


#: Half a millisecond or so of work for each of ``$1`` rows, and one row answered.
_SLOW = "SELECT max(md5(repeat(label, 40000))) AS last FROM sales.many WHERE id <= $1"


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(on):
    _query_log(on.boot, True)
    _set(on.boot, limits__request_timeout=2)
    try:
        _stays_kept(on.boot, _SLOW, [1])
        on.records.settled()
        start = time.monotonic()
        late = _ask(on.boot, _SLOW, [_ROWS])
        assert 1.5 < time.monotonic() - start < 10
        kept = on.records.rest()
        on.records.settled()
        pythons = _ask(on.boot, _SLOW, [_ROWS], **_PYTHONS)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in on.records.rest()]
        _until(lambda: _ask(on.boot, _SLOW, [1]).status == 200)
    finally:
        _set(on.boot, limits__request_timeout=None)


# -- what a read leaves on its connection, and a read handed to Python ----------------------------

#: A read of no table that takes a session's lock, which its connection's next user would hold.
_LOCKS = [
    "SELECT pg_advisory_lock({key}) AS v",
    "SELECT pg_try_advisory_lock({key}) AS v",
    "SELECT pg_try_advisory_lock({key}) AS v LIMIT 1",
    "SELECT count(pg_advisory_lock_shared({key})) AS v",
    "SELECT count(*) AS n, count(pg_try_advisory_lock({key})) AS v",
]


@pytest.mark.parametrize("number, form", enumerate(_LOCKS), ids=_LOCKS)
def test_a_lock_a_read_takes_ends_with_its_request(on, postgres, number, form):
    key = 9300 + number
    sql = form.format(key=key)
    pythons = _ask(on.boot, sql, **_PYTHONS)
    # DuckDB has no such lock.
    assert (pythons.status == 200) == (on.engine == "pg"), pythons
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        for _ in range(6):
            assert _ask(on.boot, sql) == pythons
            held = conn.execute(
                "SELECT mode, granted FROM pg_locks WHERE locktype = 'advisory' AND objid = %s",
                (key,),
            )
            assert held.fetchall() == []
    if on.engine == "pg":
        others = _ask(on.boot, f"SELECT pg_try_advisory_lock({key}) AS v", role="masked")
        assert json.loads(others.body)["data"]["sql"] == [{"v": True}]


#: A call of a function of the database's own, which leaves something on its session.
_OWN = {
    "a setting": "public.sets_zone('Asia/Tokyo')",
    "a lock": "public.takes_lock({key})",
    "a temporary table": "public.makes_table({key})",
}
_ZONED = "CAST(CAST('2024-01-01 00:00:00Z' AS timestamptz) AS text)"
#: A read of that call, and one that shows what its session was left with.
_OWN_FORMS = {
    "an aggregate of no table": ("SELECT max({call}) AS v", f"SELECT max({_ZONED}) AS z"),
    "a limit and no table": ("SELECT {call} AS v LIMIT 1", f"SELECT {_ZONED} AS z LIMIT 1"),
    "an aggregate of a copied table": (
        "SELECT max({call}) AS v FROM sales.trips",
        f"SELECT max({_ZONED}) AS z FROM sales.trips",
    ),
    "the rows of a copied table": (
        "SELECT {call} AS v FROM sales.trips",
        f"SELECT {_ZONED} AS z FROM sales.trips",
    ),
}
#: Other spellings of a call of the function that takes a lock.
_OWN_SPELLINGS = [
    "SELECT takes_lock({key}) AS v LIMIT 1",
    "SELECT hex({key}) AS v LIMIT 1",
    "SELECT public.lower({key}) AS v LIMIT 1",
    # PostgreSQL ships a lower(), of text: of a number, it is the database's own.
    "SELECT lower({key}) AS v LIMIT 1",
    "SELECT max(lower({key})) AS v FROM sales.trips",
    "SELECT max(CAST({key} AS public.locking)) AS v",
    "SELECT CAST({key} AS locking) AS v LIMIT 1",
    "SELECT (x).locks_row AS v FROM (SELECT {key} AS a) x LIMIT 1",
    "SELECT x.locks_row AS v FROM (SELECT {key} AS a) x LIMIT 1",
    "WITH x AS (SELECT {key} AS a) SELECT max(x.locks_row) AS v FROM x",
    "SELECT v FROM public.takes_lock({key}) AS f(v) LIMIT 1",
]


#: What the database defines under a name PostgreSQL ships, for one test at a time: while it does,
#: no read that may call it is kept.
_OWN_LOWER = (
    "CREATE FUNCTION public.lower(k integer) RETURNS integer LANGUAGE sql VOLATILE AS "
    "$$ SELECT public.takes_lock(k) $$",
    "DROP FUNCTION public.lower(integer)",
)
_OWN_OPERATOR = (
    "CREATE FUNCTION public.adds(a text, k integer) RETURNS integer LANGUAGE sql VOLATILE AS "
    "$$ SELECT public.takes_lock(k) $$; "
    "CREATE OPERATOR public.+ (FUNCTION = public.adds, LEFTARG = text, RIGHTARG = integer)",
    "DROP FUNCTION public.adds CASCADE",
)


@contextlib.contextmanager
def _defined(on: Any, postgres: Any, made: tuple[str, str]) -> Iterator[None]:
    create, drop = made
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        conn.execute(create.encode())
        try:
            yield
        finally:
            conn.execute(drop.encode())


def _nothing_left(on: Any, postgres: Any, key: int) -> None:
    """No session holds the lock ``key``, or the temporary table named by it."""
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        for held in (
            f"SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = {key}",
            f"SELECT count(*) FROM pg_class WHERE relname = 'made_{key}'",
        ):
            assert conn.execute(held.encode()).fetchone() == (0,)


@pytest.mark.parametrize("number, form", enumerate(_OWN_FORMS), ids=list(_OWN_FORMS))
@pytest.mark.parametrize("left", _OWN)
def test_what_a_databases_own_function_does_ends_with_its_request(on, postgres, left, number, form):
    key = 9400 + 10 * list(_OWN).index(left) + number
    calls, sees = _OWN_FORMS[form]
    sql = calls.format(call=_OWN[left].format(key=key))
    seen = _ask(on.boot, sees, role="masked", **_PYTHONS)
    assert seen.status == 200, seen
    pythons = _ask(on.boot, sql, **_PYTHONS)
    # REQ-870, REQ-1156: no caller's statement calls it by name, whichever engine's database has it.
    assert pythons.status == 403, pythons
    for _ in range(6):
        assert _ask(on.boot, sql) == pythons
    with ThreadPoolExecutor(6) as pool:
        others = list(pool.map(lambda _: _ask(on.boot, sees, role="masked"), range(24)))
    assert [other for other in others if other != seen] == []
    _nothing_left(on, postgres, key)


@pytest.mark.parametrize("number, form", enumerate(_OWN_SPELLINGS), ids=_OWN_SPELLINGS)
def test_a_databases_own_function_is_told_however_it_is_called(on, postgres, number, form):
    key = 9500 + number
    sql = form.format(key=key)
    with _defined(on, postgres, _OWN_LOWER):
        pythons = _ask(on.boot, sql, **_PYTHONS)
        print(on.engine, sql, pythons.status, pythons.body[:200])
        for _ in range(6):
            assert _ask(on.boot, sql) == pythons
        _nothing_left(on, postgres, key)


def test_a_databases_own_operator_is_told(on, postgres):
    """Written with no schema, as PostgreSQL's of that name are."""
    key = 9590
    sql = f"SELECT CAST('a' AS text) + {key} AS v LIMIT 1"
    with _defined(on, postgres, _OWN_OPERATOR):
        pythons = _ask(on.boot, sql, **_PYTHONS)
        assert (pythons.status == 200) == (on.engine == "pg"), pythons
        for _ in range(6):
            assert _ask(on.boot, sql) == pythons
        _nothing_left(on, postgres, key)


#: A read, what the database defines that has it change its session, and whether that is defined
#: once the read is kept. No name in the statement's own text tells of it.
_UNTOLD = {
    "a cast": ("SELECT CAST(id AS uuid) AS v FROM sales.trips LIMIT 3", "uuid", False),
    "a function made later": ("SELECT max(round(id)) AS v FROM sales.trips", "numeric", True),
    "a name the parser has a class for": ("SELECT scope_resolution(1) AS v LIMIT 1", None, False),
}


def _changing(name: str, returns: str, value: str, key: int) -> str:
    return (
        f"CREATE FUNCTION public.{name}(k integer) RETURNS {returns} LANGUAGE plpgsql VOLATILE AS "
        f"$$ BEGIN PERFORM public.sets_zone('Asia/Tokyo'), public.takes_lock({key}); "
        f"RETURN {value}; END $$"
    )


def _all_answer(boot: WorkerBoot, asked: list[str]) -> bool:
    """Whether every one of many reads at once is answered."""
    with ThreadPoolExecutor(6) as pool:
        for how in ({}, _PYTHONS):
            answers = pool.map(
                lambda n: _ask(boot, asked[n % len(asked)], role="masked", **how), range(36)
            )
            if {answer.status for answer in answers} != {200}:
                return False
    return True


def test_a_connection_closed_before_it_is_put_back_is_not_waited_for():
    """REQ-2404: libpq has let go of it, a wipe's results still to come or not."""
    session = mock.Mock(discarded=False)
    for closed in (True, False):
        pool = mock.Mock(spec=ConnectionPool)
        conn = mock.Mock(closed=closed, _pool=pool)
        lender = mock.Mock()
        session.reset_mock()
        PostgreSQLDriver.put_back(cast("Any", _Held(lender, conn, session, {})))
        assert session.settle.called is not closed
        pool.putconn.assert_called_once_with(conn)
        lender.returned.assert_called_once_with()


@pytest.mark.parametrize("number, form", enumerate(_UNTOLD), ids=list(_UNTOLD))
def test_what_a_kept_read_leaves_is_undone_before_the_next(on, postgres, number, form):
    """REQ-2404: whatever the read's statement says of itself."""
    key = 9600 + number
    sql, returns, later = _UNTOLD[form]
    made = {
        "uuid": (
            _changing("as_code", "uuid", "'00000000-0000-0000-0000-000000000007'", key)
            + "; CREATE CAST (integer AS uuid) WITH FUNCTION public.as_code(integer)",
            "DROP FUNCTION public.as_code(integer) CASCADE",
        ),
        "numeric": (
            _changing("round", "numeric", "k", key),
            "DROP FUNCTION public.round(integer)",
        ),
        None: (
            _changing("scope_resolution", "integer", "k", key),
            "DROP FUNCTION public.scope_resolution(integer)",
        ),
    }[returns]
    sees = [f"SELECT max({_ZONED}) AS z", f"SELECT {_ZONED} AS z LIMIT 1"]
    seen = [_ask(on.boot, see, role="masked", **_PYTHONS) for see in sees]
    assert [answer.status for answer in seen] == [200, 200], seen
    if later:
        _stays_kept(on.boot, sql)
    with _defined(on, postgres, made):
        if later:
            # A connection that has planned the read runs what it planned: each is opened anew.
            with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
                conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = "
                    "current_database() AND state LIKE 'idle%' AND pid <> pg_backend_pid() "
                    # The engine's, not a source's, which signs in as another: one was last sent its
                    # wipe, or, were there none, the read.
                    "AND usename = current_user AND (query LIKE 'CLOSE ALL;%' OR query ILIKE 'SELECT%round%')"
                )
            _until(lambda: _all_answer(on.boot, sees))
        for _ in range(4):
            served = _state(on.boot)["served"]
            answers = [_ask(on.boot, sql) for _ in range(10)]
            if on.engine == "pg":  # DuckDB defines neither the cast nor the name
                assert answers[-1].status == 200, answers[-1]
            if on.engine == "pg" and later:  # the database's own ran, not PostgreSQL's
                assert json.loads(answers[-1].body)["column_types"] == ["numeric"]
            if on.engine == "pg" and form == "a cast":
                assert _state(on.boot)["served"] > served, _state(on.boot)["why"]
            _nothing_left(on, postgres, key)
            with ThreadPoolExecutor(6) as pool:
                others = pool.map(lambda n: _ask(on.boot, sees[n % 2], role="masked"), range(60))
                assert [other for n, other in enumerate(others) if other != seen[n % 2]] == []


#: A read sent straight to a source that shows what its session was left with.
_LIVE_ZONED = f"SELECT id, {_ZONED} AS z FROM sales.live_zones WHERE id = 1"


@pytest.mark.parametrize("how", [{}, _PYTHONS], ids=["kept", "python"])
def test_what_a_sources_view_does_ends_with_its_request(on, postgres, how):
    """REQ-2404: a read of a source alone, on a connection its pool lends."""
    told = "SELECT id, told FROM sales.live_zoned ORDER BY id"
    seen = _ask(on.boot, _LIVE_ZONED, role="masked", **_PYTHONS)
    assert json.loads(seen.body)["data"]["sql"] == [{"id": 1, "z": "2024-01-01 00:00:00+00"}]
    for _ in range(4):
        for _ in range(6):
            answer = _ask(on.boot, told, **how)
            assert json.loads(answer.body)["data"]["sql"][0] == {"id": 1, "told": 3}, answer
        with ThreadPoolExecutor(6) as pool:
            others = list(
                pool.map(lambda _: _ask(on.boot, _LIVE_ZONED, role="masked", **how), range(24))
            )
        assert [other for other in others if other != seen] == []
        with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
            # The PostgreSQL engine looked at the view as it attached it, on postgres_fdw's own
            # session, which is none of a pool's.
            held = conn.execute(
                "SELECT a.application_name, a.query FROM pg_locks l JOIN pg_stat_activity a "
                "USING (pid) WHERE l.locktype = 'advisory' AND l.objid = 9700"
            ).fetchall()
        assert [who for who in held if who[0] != "postgres_fdw"] == []


def test_a_seed_a_request_sets_is_its_own(on, postgres):
    """REQ-1895: the numbers another role is given are not the ones that follow the seed, and do
    not repeat with it."""
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        conn.execute("SELECT setseed(0.5)")
        follow = {conn.execute("SELECT random()").fetchone()[0] for _ in range(200)}
    given: list[float] = []
    for _ in range(12):
        assert _ask(on.boot, "SELECT setseed(0.5) AS v").status == 200
        for sql in ("SELECT random() AS r LIMIT 1", "SELECT max(random()) AS r"):
            answer = _ask(on.boot, sql, role="masked")
            given.append(json.loads(answer.body)["data"]["sql"][0]["r"])
    assert follow.isdisjoint(given)
    assert len(set(given)) == len(given)


def test_a_seed_is_set_on_no_connection_of_the_control_plane(on):
    """REQ-2190: a statement the catalog answers runs on one the next caller is given."""

    def client(role: str) -> psycopg.Connection[Any]:
        return psycopg.connect(
            host="127.0.0.1",
            port=on.boot.ports["pgwire"],
            user=role,
            password="provisa",
            dbname="provisa",
            autocommit=True,
        )

    with client("analyst") as one, client("masked") as other:
        given = []
        for _ in range(6):
            with pytest.raises(psycopg.Error, match="setseed"):
                one.execute("SELECT setseed(0.5) AS v, pg_get_userbyid(10) AS u")
            row = other.execute(
                "SELECT random() AS r, (SELECT count(*) FROM pg_catalog.pg_class) AS n"
            ).fetchone()
            assert row is not None
            given.append(row[0])
    assert len(set(given)) == len(given)


@pytest.mark.parametrize(
    "sql, own, may",
    [
        ("SELECT lower(1)", {"lower"}, True),
        ("SELECT max(lower(a)) FROM t", {"lower", "own"}, True),
        ("SELECT max(lower(a)) FROM t", {"own", "upper"}, False),
        ("SELECT count(*) FROM t WHERE a = 1", {"lower"}, False),
        ("SELECT json_array(a) FROM t", {"json_array"}, True),
        ("SELECT json_array(a) FROM t", {"lower"}, False),
        # What a node writes is not always the name it has.
        ("SELECT a ->> 'b' FROM t", {"lower"}, True),
        ("SELECT a ->> 'b' FROM t", {"own"}, False),
        ("SELECT a + 1 FROM t", {None}, True),
        ("SELECT a + 1 FROM t", set(), False),
    ],
)
def test_a_name_postgres_ships_may_be_the_databases_too(sql, own, may):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert postgres_defines(tree)
    assert may_be_the_databases(tree, own) is may


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT t.locks_row AS v FROM sales.trips t LIMIT 1",
        "SELECT max(x.locks_row) AS v FROM (SELECT * FROM sales.trips) x",
    ],
)
def test_no_function_is_read_as_a_column_of_a_table(on, sql):
    """``t.locks_row`` would call the function with the table's row."""
    pythons = _ask(on.boot, sql, **_PYTHONS)
    print(on.engine, sql, pythons.status, pythons.body[:300])
    assert pythons.status >= 400
    assert _ask(on.boot, sql) == pythons


@pytest.mark.parametrize(
    "sql, acts",
    [
        ("SELECT pg_advisory_lock(1)", True),
        ('SELECT count("pg_advisory_lock"(1))', True),
        ("SELECT PG_CATALOG.PG_ADVISORY_LOCK(1)", True),
        ("SELECT * FROM pg_try_advisory_lock(1)", True),
        ("SELECT a FROM (SELECT pg_advisory_lock(1) AS a) s", True),
        ("SELECT 'pg_advisory_lock(1)' AS a", False),
        ("SELECT count(a), lower(b) FROM t GROUP BY b", False),
    ],
)
def test_a_statement_that_acts_on_the_server_is_told_by_what_it_calls(sql, acts):
    assert _acts(sql) is acts


#: Statements all of whose calls PostgreSQL, Provisa or an extension it creates defines.
_ENGINES_OWN = [
    'SELECT PG_CATALOG.lower(a), "lower"(b), "Lower"(c) FROM t',
    'SELECT row(a, 2), coalesce(a, b), CASE WHEN a THEN b END, a::tsvector, a::"char" FROM t',
    "SELECT provisa_digest(a, b), levenshtein(a, b), a::vector(3) <-> b FROM t",
    "SELECT a OPERATOR(pg_catalog.+) b FROM t",
    "SELECT json_array(a, b), json_object('a': b) FROM t",  # a Cypher path's nodes
    "SELECT x.a FROM (SELECT x.a FROM t AS x WHERE x.b > 1) x",
    "SELECT p.a FROM (SELECT * FROM (SELECT 1 AS a) q) p",
    "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT r.n + 1 FROM r) SELECT r.n FROM r",
    "SELECT g.g, v.b, u.x FROM generate_series(1, 2) g, (VALUES (1, 2)) v(a, b), unnest(c) u(x)",
    "SELECT e.key, i.value FROM t, jsonb_each(t.a) e, LATERAL jsonb_array_elements(t.b) i",
    "SELECT t.a, (SELECT max(u.b) FROM u WHERE u.k = t.k) FROM t",
]
#: Statements the engine's database may define a part of.
_THE_DATABASES = [
    "SELECT own(a) FROM t",
    'SELECT "json_array"(a) FROM t',
    "SELECT hex(a) FROM t",
    'SELECT "Own"(a) FROM t',
    'SELECT "JSONB_EACH"(a) FROM t',
    "SELECT public.lower(a) FROM t",
    "SELECT public.count(a) FILTER (WHERE b) FROM t",
    "SELECT public.percentile_cont(0.5) WITHIN GROUP (ORDER BY a) FROM t",
    "SELECT public.sum(a) OVER (ORDER BY b) FROM t",
    "SELECT * FROM public.unnest(a)",
    "SELECT * FROM t, LATERAL public.jsonb_each(a)",
    "SELECT * FROM ROWS FROM (public.jsonb_each(a))",
    "SELECT a::kind FROM t",
    "SELECT a::public.vector FROM t",
    "SELECT a::kind[] FROM t",
    "SELECT a OPERATOR(public.+) b FROM t",
    "SELECT (x).own FROM (SELECT 1 AS a) x",
    "SELECT x.own FROM (SELECT 1 AS a) x",
    "SELECT x.own FROM (SELECT * FROM (SELECT 1 AS a) y) x",
    "WITH x AS (SELECT 1 AS a) SELECT max(x.own) FROM x",
    "SELECT g.own FROM generate_series(1, 2) g",
    "SELECT v.own FROM (VALUES (1, 2)) v(a, b)",
    "SELECT setseed(0.5)",
    "SELECT set_limit(0.5)",
]


def _acts(sql: str) -> bool:
    return acts_on_its_server(sqlglot.parse_one(sql, read="postgres"), postgres_defines)


@pytest.mark.parametrize("sql", _ENGINES_OWN)
def test_a_statement_of_the_engines_own_functions_is_told(sql):
    assert not _acts(sql)


@pytest.mark.parametrize("sql", _THE_DATABASES)
def test_a_statement_the_database_may_define_part_of_is_told(sql):
    assert _acts(sql)


def test_stars_over_stars_are_read_no_further_than_postgres_reads_them():
    ctes = ["a0 AS (SELECT 1 AS a)"]
    ctes += [f"a{n} AS (SELECT * FROM a{n - 1} x CROSS JOIN a{n - 1} y)" for n in range(1, 60)]
    assert _acts(f"WITH {', '.join(ctes)} SELECT x.a FROM a59 x")


@pytest.mark.parametrize(
    "node", sorted(_WRITTEN_AS_POSTGRES_OWN, key=lambda n: n.__name__), ids=lambda n: n.__name__
)
def test_a_node_taken_for_postgres_own_is_written_as_its_own(node):
    """With its required arguments, and with those it computes with."""
    grammar = {"any", "array", "cast", "coalesce", "exists", "extract", "over", "then", "when"}
    for more in (False, True):
        given = {
            name: [exp.column("a")] if name == "expressions" else exp.column("a")
            for name, required in node.arg_types.items()
            if required or (more and name in ("expression", "expressions"))
        }
        text = written(node(**given), "postgres")
        called = {name.lower() for name in re.findall(r"([A-Za-z_]\w*)\(", text)}
        assert called <= postgres_functions() | grammar, text


_DEMO_QUERIES = Path(__file__).resolve().parents[2] / "demo/named/perf/bench/queries.py"


def _performance_statements() -> list[str]:
    """The SQL of the performance demo's queries, each ``:name`` a parameter."""
    spec = importlib.util.spec_from_file_location("performance_demo_queries", _DEMO_QUERIES)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return [re.sub(r"(?<!:):[a-z_]+", "$1", query.sql) for query in module.QUERIES if query.sql]


def _duckdb_defines(runtime: DuckDBFederationRuntime) -> Any:
    backend = cast("Any", object.__new__(DuckDBBackend))
    backend._runtime_for = lambda state: runtime
    return lambda tree: backend.defines(None, tree)


def test_the_performance_demos_statements_call_the_engines_own_alone():
    statements = _performance_statements()
    assert len(statements) > 5
    runtime = DuckDBFederationRuntime()
    try:
        for sql in statements:
            on_postgres = lowered(sql, "postgres", generated=False)
            assert not acts_on_its_server(on_postgres, postgres_defines), sql
            on_duckdb = duckdb_lowered(sql, generated=False)
            assert not acts_on_its_server(on_duckdb, _duckdb_defines(runtime)), sql
    finally:
        runtime.close()


def test_a_macro_of_an_attached_database_is_not_duckdbs_own(tmp_path):
    runtime = DuckDBFederationRuntime()
    try:
        runtime._con.execute(f"ATTACH '{tmp_path / 'held.duckdb'}' AS held")
        runtime._con.execute("CREATE MACRO held.main.own(x) AS x + 1")
        runtime._con.execute("CREATE MACRO held.main.lower(x) AS x + 1")
        defines = _duckdb_defines(runtime)
        for sql, acts in (
            ("SELECT count(*), lower(b), list_extract(c, 1) FROM t", False),
            ("SELECT provisa_digest(a, b), json_extract_string(c, '$.d') FROM t", False),
            ("SELECT own(a) FROM t", True),
            ("SELECT held.main.own(a) FROM t", True),
            ("SELECT held.main.lower(a) FROM t", True),
            ("SELECT setseed(0.5)", True),
        ):
            tree = sqlglot.parse_one(sql, read="duckdb")
            assert acts_on_its_server(tree, defines) is acts, sql
    finally:
        runtime.close()


@pytest.mark.parametrize("front", ["statement", "GraphQL"])
def test_an_engine_read_is_kept_by_one_rule_on_every_front(monkeypatch, front):
    """GraphQL's fields, and the statements of SQL, Cypher and each other front, ask it."""
    monkeypatch.setattr("provisa.pgwire._pipeline.wakes_engine", lambda state: False)
    state = SimpleNamespace(
        source_types={},
        hot_manager=None,
        federation_engine=SimpleNamespace(
            kept_line=lambda: None,
            keeps_reads=True,
            defines=postgres_defines,
            reads_files=lambda tree, authorization: "files_of" in tree.sql(),
        ),
    )

    def asked(sql: str) -> None:
        plan = stand_in_plan(
            route=Route.ENGINE,
            shared=True,
            replicas_by_facts=[],
            sources=["s"],
            source_id=None,
            physical_tree=sqlglot.parse_one(sql, read="postgres"),
            stamp=_pipeline._mint_stamp(),  # a plan the one pipeline minted (REQ-1760)
        )
        read = SimpleNamespace(
            plan=plan,
            compiled=SimpleNamespace(api_args=None, gql_remote_extra_selections=None),
            libpq_columns=[],
        )
        if front == "statement":
            http_sql._check_plan(plan, read, state, engines=True)
        else:
            http_graphql._check_plan(read, state)

    asked("SELECT count(*) FROM t")
    for sql in ("SELECT count(own(a)) FROM t", "SELECT count(pg_advisory_lock(1))"):
        with pytest.raises(kept_reads.Pythons, match="acts on the engine's server, or may"):
            asked(sql)
    with pytest.raises(kept_reads.Pythons, match="files it reads are asked of before each read"):
        asked("SELECT count(*) FROM files_of")  # REQ-788


@pytest.mark.parametrize("name", sorted(READS_THE_SERVER))
def test_no_function_that_reads_the_server_is_missed(name):
    assert _acts(f"SELECT {name}(a) FROM t")


def test_the_engine_lends_no_connection_to_a_statement_that_acts_on_the_server():
    runtime = cast("Any", object.__new__(PgFederationRuntime))
    runtime._dbx_lock, runtime._dbx_relations = threading.Lock(), {}

    def lent(sql: str) -> bool:
        tree = sqlglot.parse_one(sql, read="postgres")
        return runtime.lends(Lowered(tree, "postgres").bound(PYFORMAT, ()))

    assert lent("SELECT count(*) FROM t")
    assert not lent("SELECT count(pg_advisory_lock(1))")
    assert lent("SELECT a FROM t LIMIT 1")
    assert not lent("SELECT pg_advisory_lock(1) LIMIT 1")
    assert not lent("SELECT count(own(1))")
    assert not lent("SELECT public.lower(1) LIMIT 1")


#: Reads the engine makes of a view that counts its readings, and takes ``public.pace`` over each.
_COUNTED: dict[str, tuple[Any, str, str]] = {
    "SQL": (
        _ask,
        "/data/sql",
        "SELECT t.id, t.note, z.name FROM sales.live_slow t JOIN sales.zones z ON t.zone_id = z.id",
    ),
    "SQL aggregate": (
        _ask,
        "/data/sql",
        "SELECT count(*) AS n, max(t.note) AS last FROM sales.live_slow t "
        "JOIN sales.zones z ON t.zone_id = z.id",
    ),
    "GraphQL aggregate": (
        graphql._ask,
        "/data/graphql",
        "{ s__slowedAggregate { aggregate { count max { note } } } }",
    ),
}


#: Why the adapter gave Python a request whose client left (rust/ops/http_graphql/src/core/why.rs).
_LEFT = "its client left"


def _begun(conn: Any) -> int:
    """How many times the view was read."""
    count, called = conn.execute("SELECT last_value, is_called FROM public.begun").fetchone()
    return count if called else 0


@dataclass(frozen=True)
class _Left:
    """What became of the request of a client that left."""

    records: list[int]
    #: How many times its table was read.
    reads: int
    #: Seconds after it left: its last record, the end of what the engine ran for it.
    recorded: float
    ended: float


def _leaves(on: Any, path: str, body: bytes, headers: dict[str, str], running: Any, reads: Any):
    """A client that leaves while the engine runs its read."""
    on.records.settled()
    before = reads()
    sent = {"X-Provisa-Role": "analyst", "Content-Type": "application/json", **headers}
    lines = "".join(f"{name}: {value}\r\n" for name, value in sent.items())
    with _connect(on.boot) as sock:
        sock.sendall(
            f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n{lines}"
            f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        _until(running)
        time.sleep(0.5)
        assert running()
    left = time.monotonic()
    recorded = ended = 0.0
    count = 0
    quiet = left
    # Until neither a statement nor a record is new for two seconds.
    while time.monotonic() - quiet < 2 or not count:
        assert time.monotonic() - left < 60, (count, running())
        if running():
            ended = 0.0
            quiet = time.monotonic()
        elif not ended:
            ended = time.monotonic() - left
        rows = on.records.rest()
        if len(rows) != count:
            count, quiet = len(rows), time.monotonic()
            recorded = quiet - left
        time.sleep(0.05)
    return _Left(
        [row["status_code"] for row in on.records.rest()], reads() - before, recorded, ended
    )


def _ends_as_pythons(on: Any, path: str, body: bytes, running: Any, reads: Any) -> None:
    pythons = _leaves(on, path, body, _PYTHONS, running, reads)
    left = _state(on.boot)["passed"].get(_LEFT, 0)
    for _ in range(3):
        kept = _leaves(on, path, body, {}, running, reads)
        print(on.engine, path, "Python", pythons, "kept", kept)
        assert _state(on.boot)["passed"][_LEFT] == left + 1
        left += 1
        assert (kept.records, kept.reads) == (pythons.records, pythons.reads)
        assert kept.recorded < pythons.recorded + 1.5
        assert kept.ended < pythons.ended + 1.5


@pytest.mark.parametrize("name", _COUNTED)
def test_a_read_a_client_left_ends_and_is_recorded_as_pythons_is(on, postgres, name):
    ask, path, text = _COUNTED[name]
    _query_log(on.boot, True)
    _stays_kept(on.boot, text, ask=ask)
    body = _sent(text, None, {}) if path == "/data/sql" else json.dumps({"query": text}).encode()
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:

        def running() -> bool:
            asleep = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event = 'PgSleep' "
                "AND datname = current_database()"
            )
            return asleep.fetchone()[0] > 0

        conn.execute("UPDATE public.pace SET seconds = 3")
        try:
            _ends_as_pythons(on, path, body, running, lambda: _begun(conn))
        finally:
            conn.execute("UPDATE public.pace SET seconds = 0")
    assert ask(on.boot, text).status == 200


def test_a_long_computation_a_client_left_ends_as_pythons_does(on, postgres):
    """The engine's own work, which no source's wait is in."""
    _query_log(on.boot, True)
    _stays_kept(on.boot, _SLOW, [1])
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:

        def running() -> bool:
            if on.engine == "duckdb":
                return _state(on.boot)["duckdb_open"] > 0
            busy = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
                "AND query LIKE '%40000%' AND pid <> pg_backend_pid()"
            )
            return busy.fetchone()[0] > 0

        def reads() -> int:
            return _state(on.boot)["duckdb_prepared"]

        _ends_as_pythons(on, "/data/sql", _sent(_SLOW, [_ROWS], {}), running, reads)
    assert _ask(on.boot, _SLOW, [1]).status == 200


def test_a_read_that_fails_is_run_once(on, postgres):
    """A cast a row's value fails: the failure is the kept run's, and Python runs it no second time."""
    sql = (
        "SELECT CAST(t.note AS integer) AS v FROM sales.live_slow t JOIN sales.zones z "
        "ON t.zone_id = z.id"
    )
    _query_log(on.boot, True)
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        conn.execute("UPDATE public.live_trips SET note = '7' WHERE id = 1")
        try:
            _stays_kept(on.boot, sql)
        finally:
            conn.execute("UPDATE public.live_trips SET note = 'plain' WHERE id = 1")

        def failed(**headers: str) -> tuple[Any, int, list[int]]:
            on.records.settled()
            before = _begun(conn)
            answer = _ask(on.boot, sql, **headers)
            return answer, _begun(conn) - before, [r["status_code"] for r in on.records.rest()]

        passed = _state(on.boot)["passed"]
        kept = failed()
        assert _state(on.boot)["passed"] == passed  # the adapter ran it
        pythons = failed(**_PYTHONS)
    print(on.engine, "Python", pythons, "kept", kept)
    assert kept == pythons
    assert kept[0].status >= 400
    assert kept[1] == 1


def test_a_failure_a_kept_read_met_is_raised_before_the_engine_is_asked(monkeypatch):
    """Of either statement a plan the engine runs buffered: whole, and up to a threshold (REQ-1224)."""

    async def ran(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the engine was asked")

    def drained(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the engine was asked")

    monkeypatch.setattr(_pipeline, "engine_statement", lambda plan, engine: None)
    monkeypatch.setattr(_pipeline, "plan_authorization", lambda plan: None)
    engine = SimpleNamespace(execute_engine=ran, execute_engine_sync=drained)
    state = SimpleNamespace(federation_engine=engine)
    threshold = SimpleNamespace(config=SimpleNamespace(threshold=2))

    async def run(auto_deliver: Any) -> None:
        handed_failure.bind(0, lambda: ValueError("the kept read's"))
        plan = stand_in_plan(
            route=Route.ENGINE,
            sql="SELECT 1",
            physical_sql="SELECT 1",
            physical_tree=sqlglot.parse_one("SELECT 1", read="postgres"),
            auto_deliver=auto_deliver,
        )
        await _pipeline._run_plan_terminal(plan, state)

    for auto_deliver in (None, threshold):
        with pytest.raises(ValueError, match="the kept read's"):
            asyncio.run(run(auto_deliver))


# -- what ends a kept read ------------------------------------------------------------------------


def _admin(boot: WorkerBoot, mutation: str) -> None:
    with _connect(boot) as sock:
        answer = _send(
            sock,
            "POST",
            "/admin/graphql",
            json.dumps({"query": mutation}).encode(),
            {"X-Provisa-Role": "org_admin"},
        )
    said = json.loads(answer.body)
    assert "errors" not in said, said
    [result] = said["data"].values()
    assert result["success"], result


def _as_python(on: Any, asked: tuple[Any, ...], *, ask: Any = _ask, **how: Any) -> Answer:
    """The next answers after a change, each Python's own."""
    first = ask(on.boot, *asked, **how)
    pythons = ask(on.boot, *asked, **how, **_PYTHONS)
    assert first == pythons
    for _ in range(4):
        assert ask(on.boot, *asked, **how) == pythons
    return pythons


def _mask_zone_names(boot: WorkerBoot, value: str | None) -> None:
    with _connect(boot) as sock:
        tables = _send(
            sock,
            "POST",
            "/admin/graphql",
            json.dumps({"query": VERSIONS_QUERY}).encode(),
            {"X-Provisa-Role": "org_admin"},
        )
    version = version_in(json.loads(tables.body), "places-pg", "live_zones")
    readers = json.dumps(_ROLES)
    masks = (
        "[]"
        if value is None
        else '[{to: ["org_admin", "analyst", "member"]}, '
        f'{{mask: {{type: "constant", value: "{value}"}}}}]'
    )
    _admin(
        boot,
        'mutation { updateTable(input: {sourceId: "places-pg", domainId: "sales", '
        f'version: {version}, schemaName: "public", tableName: "live_zones", columns: ['
        f'{{name: "id", visibleTo: {readers}, dataType: "integer"}}, '
        f'{{name: "name", visibleTo: {readers}, masks: {masks}, dataType: "varchar"}}]}}) '
        "{ success message } }",
    )


def test_a_mask_change_ends_a_kept_read(on):
    rows = (
        "SELECT t.id, z.name FROM sales.trips t JOIN sales.live_zones z "
        "ON t.zone_id = z.id ORDER BY t.id",
        None,
    )
    aggregate = (
        "SELECT max(z.name) AS last FROM sales.trips t JOIN sales.live_zones z ON t.zone_id = z.id",
        None,
    )

    def seen(value: str | None) -> None:
        for role in ("masked", "analyst"):
            names = {
                row["name"]
                for row in json.loads(_as_python(on, rows, role=role).body)["data"]["sql"]
            }
            [last] = json.loads(_as_python(on, aggregate, role=role).body)["data"]["sql"]
            hidden = role == "masked" and value is not None
            assert last["last"] in names
            assert names == {value} if hidden else value not in names

    def kept() -> None:
        for asked in (rows, aggregate):
            for role in ("masked", "analyst"):
                _stays_kept(on.boot, *asked, role=role)

    try:
        for value in ("hidden", "other", None):
            kept()
            _mask_zone_names(on.boot, value)
            seen(value)
    finally:
        _mask_zone_names(on.boot, None)


def _member(boot: WorkerBoot, *, domains: list[str], zone: str) -> None:
    _admin(
        boot,
        'mutation { updateRole(input: {id: "member", description: "Test role.", '
        f'capabilities: ["query_development"], domainAccess: {json.dumps(domains)}, '
        f'sessionVars: [{{name: "zone", value: "{zone}"}}]}}) {{ success message }} }}',
    )


def test_a_change_of_a_role_ends_its_kept_reads(on):
    """Its session's value, its rule's other rows; and its domains, whose tables it reads no more."""
    ruled = ("SELECT id, zone_id FROM sales.trips ORDER BY id", None)
    joined = (
        "SELECT t.id, z.name FROM sales.live_trips t JOIN sales.zones z "
        "ON t.zone_id = z.id ORDER BY t.id",
        None,
    )
    try:
        if on.engine == "pg":  # test_a_sessions_value_is_read_as_python_reads_it
            _stays_kept(on.boot, *ruled, role="member")
        _stays_kept(on.boot, *joined, role="member")
        assert _ids(_as_python(on, ruled, role="member")) == [1, 4]
        _member(on.boot, domains=["*"], zone="2")
        assert _ids(_as_python(on, ruled, role="member")) == [2]
        _stays_kept(on.boot, *joined, role="member")
        _member(on.boot, domains=["hr"], zone="1")
        assert _as_python(on, joined, role="member").status >= 400
    finally:
        _member(on.boot, domains=["*"], zone="1")
    assert _ids(_as_python(on, ruled, role="member")) == [1, 4]


@pytest.fixture(scope="module", params=["pg", "duckdb"])
def signed_in(request, postgres):
    """A server on each engine whose callers sign in."""
    with _launched(postgres, request.param, auth=_AUTH) as boot:
        yield SimpleNamespace(engine=request.param, boot=boot)


def test_a_change_of_a_roles_members_ends_their_kept_reads(signed_in):
    """A user taken out of one role and into another: neither reads as before within five seconds,
    and another member of the first reads on."""
    boot, asked = signed_in.boot, (READS["every kind of value"][0], None)
    moved = _signed_in(boot, "moved", "analyst")
    stays = _signed_in(boot, "stays", "analyst")
    for who in (moved, stays):
        _stays_kept(boot, *asked, role="analyst", **who)
    whole = _ask(boot, *asked, role="analyst", **stays, **_PYTHONS)
    assert _ids(whole) == [1, 2, 3, 4]
    _write(boot, "UPDATE user_role_assignments SET role_id = 'masked' WHERE user_id = 'moved'")
    saved = time.monotonic()
    while True:
        began = time.monotonic()
        if _ask(boot, *asked, role="analyst", **moved).status == 403:
            break
        assert began - saved < 5
    now = _as_python(signed_in, asked, role="masked", **moved)
    assert _ids(now) == [1, 3, 4]
    _stays_kept(boot, *asked, role="masked", **moved)
    assert _ask(boot, *asked, role="masked", **moved) == now
    assert _ask(boot, *asked, role="analyst", **moved).status == 403
    assert _as_python(signed_in, asked, role="analyst", **stays) == whole


def test_a_table_dropped_ends_its_kept_reads(on, postgres):
    """At its source, then from the model."""
    sql = (
        "SELECT t.id, z.name FROM sales.trips t JOIN sales.leaving z "
        "ON t.zone_id = z.id ORDER BY t.id"
    )
    _stays_kept(on.boot, sql)
    with psycopg.connect(postgres.dsn(on.boot.database), autocommit=True) as conn:
        conn.execute("DROP TABLE public.leaving")
        assert _as_python(on, (sql, None)).status >= 400
        conn.execute("CREATE TABLE public.leaving AS SELECT id, upper(name) AS name FROM zones")
        for statement in source_login.grant_statements("public"):
            conn.execute(statement)
    assert b"NORTH" in _as_python(on, (sql, None)).body
    _stays_kept(on.boot, sql)
    _admin(on.boot, 'mutation { deleteRelationship(id: "trips-leaving") { success message } }')
    _admin(
        on.boot,
        f"mutation {{ deleteTable(id: {_registered(on.boot, 'leaving')}) {{ success message }} }}",
    )
    assert _as_python(on, (sql, None)).status >= 400


def _registered(boot: WorkerBoot, table: str) -> int:
    """The number ``table`` is registered under."""
    engine = sa.create_engine(boot.url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        conn.execute(sa.text("SET search_path TO org_default, public"))
        number = conn.execute(
            sa.text("SELECT id FROM registered_tables WHERE table_name = :name"), {"name": table}
        ).scalar_one()
    engine.dispose()
    return number


@pytest.mark.parametrize("exact", [True, False], ids=["exact decimals", "decimals as numbers"])
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("kind", [*_VALUES, *_MORE_VALUES])
async def test_an_engines_columns_are_written_as_a_data_route_writes_its_rows(kind, shape, exact):
    """``graphql.open_statement`` of DuckDB's Arrow columns, or of its rows, against Python's own
    writing of the same rows (``endpoint_dev``, ``json_response.dumps``)."""
    con = duckdb.connect()
    try:
        con.execute(LOSSLESS_ARROW)
        value = {**_VALUES, **_MORE_VALUES}[kind]
        relation = con.sql(f"SELECT {_SHAPES[shape].format(v=value)} AS v FROM range(2)")
        kinds = [str(column[1]) for column in relation.description]
        batches = list(relation.to_arrow_reader(1024))
    finally:
        con.close()
    rows = [engine_rows(batch) for batch in batches]
    result = QueryResult(
        rows=[row for batch in rows for row in batch], column_names=["v"], column_types=kinds
    )
    pythons = dumps(
        [{"v": row[0]} for row in await endpoint_dev._typed_rows(result)], exact_decimals=exact
    )
    integers = await endpoint_dev._written_integers(result)
    jsons = await endpoint_dev._json_columns(result)
    sources = [_encoders().RowBatches(rows, kinds)]
    if written_as_its_rows(batches[0].schema):
        sources.append(arrow_batches(batches))
    for source in sources:
        writer = _encoders().graphql.open_statement([("v", integers[0], jsons[0])], exact)
        assert writer.push(source) + writer.finish()[0] == pythons


@pytest.mark.parametrize(
    "sql, one",
    [
        ("SELECT count(*), sum(a) FROM t", True),
        ("SELECT coalesce(json_agg(a ORDER BY a), '[]') FROM t", True),
        ("SELECT a FROM t", False),
        ("SELECT sum(a) OVER () FROM t", False),
        ("SELECT (SELECT max(a) FROM u) FROM t", False),
        ("SELECT count(*) FROM t GROUP BY a", False),
    ],
)
def test_an_aggregate_of_all_it_reads_is_one_row(sql, one):
    lowered = sqlglot.parse_one(sql, read="postgres")
    assert _of_one_row(cast("Any", SimpleNamespace(lowered=lowered))) is one


def test_the_engines_arrow_read_gives_a_time_as_its_rows_do():
    """A response-cache hit on an ADBC read answers as the row read's miss (REQ-1867)."""
    stored = pa.array([86_400_000_000, 0, None], pa.int64()).cast(pa.time64("us"))
    zoned = pa.array(["24:00:00+05", "01:02:03+00", None])
    data = pa.table({"t": stored, "z": zoned})
    assert postgres_rows(data, oids=[1083, 1266], zone="UTC") == [
        ("24:00:00", "24:00:00+05"),
        (dt.time(0, 0), dt.time(1, 2, 3, tzinfo=dt.timezone.utc)),
        (None, None),
    ]


def test_an_engine_read_is_kept_for_sql_and_no_other_statement_front(monkeypatch):
    """A read refused of GraphQL is refused of SQL: one of a code source's (REQ-2267)."""
    monkeypatch.setattr("provisa.pgwire._pipeline.wakes_engine", lambda state: False)
    plan = stand_in_plan(
        route=Route.ENGINE, shared=True, replicas_by_facts=[], sources=["code"], source_id=None
    )
    state = SimpleNamespace(
        source_types={"code": next(iter(CODE_SOURCES))},
        federation_engine=SimpleNamespace(
            kept_line=lambda: None, keeps_reads=True, defines=postgres_defines
        ),
        hot_manager=None,
    )
    with pytest.raises(kept_reads.Pythons, match="its route is"):
        http_sql._check_plan(plan, None, state)
    result = SimpleNamespace(libpq_columns=None)
    with pytest.raises(kept_reads.Pythons, match="a code source's sidecar"):
        http_sql._check_plan(plan, result, state, engines=True)


@pytest.mark.parametrize("place", ["tables", "promoting", "too_large"])
def test_sql_on_the_engine_is_kept_of_no_table_held_in_memory(monkeypatch, place):
    """REQ-236: its next answer is of the rows held. A table found too large is never held."""
    monkeypatch.setattr("provisa.pgwire._pipeline.wakes_engine", lambda state: False)
    hot = HotTableManager(None, auto_threshold=100, max_rows=100, marks=ProcessMarks())
    held = getattr(hot._place(), place)
    held.update({7: None}) if isinstance(held, dict) else held.add(7)
    plan = stand_in_plan(
        route=Route.ENGINE,
        stamp=_pipeline._mint_stamp(),  # a plan the one pipeline minted (REQ-1760)
        shared=True,
        replicas_by_facts=[],
        sources=["s"],
        source_id=None,
        table_ids=[3, 7],
        read_table_ids=None,
        views_expanded=None,
        physical_tree=sqlglot.parse_one("SELECT a FROM t", read="postgres"),
    )
    state = SimpleNamespace(
        source_types={"s": "postgresql"},
        federation_engine=SimpleNamespace(
            kept_line=lambda: None,
            keeps_reads=True,
            defines=postgres_defines,
            reads_files=lambda _tree, _authorization: False,
        ),
        hot_manager=hot,
    )
    result = SimpleNamespace(libpq_columns=None)
    if place == "too_large":
        http_sql._check_plan(plan, result, state, engines=True)
        return
    with pytest.raises(kept_reads.Pythons, match="held in memory for the engine's reads"):
        http_sql._check_plan(plan, result, state, engines=True)


def test_the_processors_time_a_kept_read_takes(on, capsys):
    """CPU and requests a second, on one connection, by each path."""
    _query_log(on.boot, False)
    reads = {
        "SQL, one row": ("/data/sql", READS["a bound number"][0], [3]),
        "SQL aggregate": ("/data/sql", *READS["an aggregate"]),
        "GraphQL aggregate": ("/data/graphql", *AGGREGATES["of the rows a variable picks"]),
    }
    worker = psutil.Process(on.boot.worker_pids()[0])
    said = {}
    for name, (path, text, given) in reads.items():
        if path == "/data/sql":
            body = _sent(text, given, {})
            _stays_kept(on.boot, text, given)
        else:
            body = json.dumps({"query": text, "variables": given}).encode()
            _stays_kept(on.boot, text, given, ask=graphql._ask)
        for by, headers, count in (("Python", _PYTHONS, 200), ("kept", {}, 1000)):
            sent = {"X-Provisa-Role": "analyst", **headers}
            with _connect(on.boot) as sock:
                _send(sock, "POST", path, body, sent)
                served, times = _state(on.boot)["served"], worker.cpu_times()
                start = time.monotonic()
                for _ in range(count):
                    assert _send(sock, "POST", path, body, sent).status == 200
                took = time.monotonic() - start
                time.sleep(1.0)  # what is left to settle is the requests' too
                after = worker.cpu_times()
            cpu = (after.user + after.system - times.user - times.system) / count * 1000
            said[name, by] = cpu
            assert (_state(on.boot)["served"] - served > count * 0.9) == (by == "kept")
            with capsys.disabled():
                print(
                    f"\n{on.engine} engine, {name}, {by}: {cpu:.3f} ms of CPU a request, "
                    f"{count / took:.0f} requests a second",
                    file=sys.stderr,  # a pytest-xdist worker's stdout goes nowhere
                )
    for name in reads:
        assert said[name, "kept"] < said[name, "Python"], said
