# Copyright (c) 2026 Kenneth Stott
# Canary: 8520fc40-6083-473c-9db1-c370f0f95743
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What Provisa gains on one PostgreSQL database when PostgreSQL writes the JSON and the bytes pass
through (REQ-2396, REQ-2403). A measurement: nothing in the product changes.

On a PostgreSQL of its own (the tests' embedded server: its own data directory, socket and leased
port, deleted at the end) with the bench's TLC tables it boots Provisa, sends the bench's
``trips_N`` and ``zone_trips_N`` GraphQL queries, and reads from PostgreSQL's log the statement
Provisa sent for each. It then runs, through the product's own driver, encoder and answer-parts
store, over the socket:

* ``today``: the captured statement, read and encoded as ``/data/graphql`` does it;
* ``today_raw``: the same statement, the encoder reading libpq's result (``fetch_raw``) and no
  Python row built: code the product has and this surface does not use;
* ``nested_parsed`` (zone_trips): PostgreSQL's JSON list of trips in a column beside the zone's,
  which the encoder parses and writes again: how Provisa reads a nested list with no ``order_by``.
  The bench's query orders its trips, so ``today`` is a typed join of one row a trip;
* ``rows_num`` / ``rows_str``: PostgreSQL writes one JSON value per root row, joined undecoded;
* ``whole_num`` / ``whole_str``: PostgreSQL writes the whole list, held in memory and sent;
* ``whole_landed``: ``whole_num`` landed in the answer-parts store as one entry, as every list of
  a GraphQL answer is (REQ-2399); what it costs over ``whole_num`` is the store's;
* ``hasura``: the statement Hasura v2 sends, its one value passed through.

``_num`` has decimals as PostgreSQL's JSON numbers, ``_str`` as strings of their digits. Nothing is
timed until every variant gives ``today``'s answer (but for the stated decimal form and Hasura's
names) and ``today`` gives the booted server's bytes. Each time is from the send of the statement to
the last chunk of the response body being ready, with no HTTP in it; the booted server's own HTTP
time is reported beside them.

Usage (one machine-wide heavy job at a time)::

    ~/.provisa-agent/heavy.sh .venv/bin/python demo/named/perf/bench/pg_json_passthrough.py run \\
        --cache-dir ~/.cache/provisa-bench-tlc --out DIR
    python demo/named/perf/bench/pg_json_passthrough.py tables DIR/passthrough.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import ctypes
import json
import os
import random
import re
import resource
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path[:0] = [str(HERE), str(REPO)]

import competitor_check as cc  # noqa: E402
import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import tlc  # noqa: E402

FORMS = ("trips", "zone_trips")
VARIANTS = (
    "today",
    "today_raw",
    "nested_parsed",
    "rows_num",
    "rows_str",
    "whole_num",
    "whole_str",
    "whole_landed",
    "hasura",
)
#: The variants whose rows or lists go through the encoder; the others' bytes pass through.
ENCODED = ("today", "today_raw", "nested_parsed")


def variants_of(form: str) -> list[str]:
    """A flat form nests no list to parse."""
    return [v for v in VARIANTS if form == "zone_trips" or v != "nested_parsed"]


ITERATIONS = {1: 200, 10: 200, 100: 100, 1_000: 60, 10_000: 30, 100_000: 20}
HTTP_ITERATIONS = {1: 100, 10: 100, 100: 60, 1_000: 40, 10_000: 20, 100_000: 10}
DECIMALS = tuple(
    c.name
    for c in tlc.TRIP_COLUMNS
    if c.name in cv.TRIP_FORM_COLUMNS and c.pg_type.startswith("numeric")
)
DATABASE = "provisa_bench"
ROOT = {"trips": "pb__taxiTrips", "zone_trips": "pb__taxiZones"}
CHILD = "taxiTrips"


# --------------------------------------------------------------------------------------------
# The statements
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Statement:
    """A statement in PostgreSQL's own ``$N`` form with its values, and whether its rows are few
    enough to be fetched at once (None: the driver decides from its trailing LIMIT)."""

    sql: str
    values: tuple[Any, ...]
    bounded: bool | None = None


def trip_fields(decimals: str, alias: str) -> str:
    """The form's trip columns under their GraphQL names, decimals as ``num`` or ``str``."""
    cast = {"num": "", "str": "::text"}[decimals]
    return ", ".join(
        f'{alias}.{c}{cast if c in DECIMALS else ""} AS "{cc.camel(c)}"'
        for c in cv.TRIP_FORM_COLUMNS
    )


def zone_rows(decimals: str) -> str:
    """The zone ``$2`` with its first ``$1`` trips as one JSON list."""
    trips = trip_fields(decimals, "t")
    zones = ", ".join(f'z.{c} AS "{cc.camel(c)}"' for c in cv.ZONE_FORM_COLUMNS)
    return (
        f"SELECT {zones}, "
        f"(SELECT coalesce(json_agg(row_to_json(x)), '[]') FROM (SELECT {trips} "
        f"FROM public.{tlc.TRIPS_TABLE} t WHERE t.{tlc.TRIP_ZONE} = z.{tlc.ZONE_KEY} "
        f'ORDER BY t.{tlc.TRIP_KEY} LIMIT $1) x) AS "{CHILD}" '
        f"FROM public.{tlc.ZONES_TABLE} z WHERE z.{tlc.ZONE_KEY} = $2"
    )


def row_objects(form: str, decimals: str) -> str:
    """One JSON object per root row, as a SELECT of one column: ``$1`` is the number of trips and,
    nested, ``$2`` the zone."""
    rows = zone_rows(decimals)
    if form == "trips":
        rows = (
            f"SELECT {trip_fields(decimals, 't')} FROM public.{tlc.TRIPS_TABLE} t "
            f"ORDER BY t.{tlc.TRIP_KEY} LIMIT $1"
        )
    return f"SELECT row_to_json(r) AS j FROM ({rows}) r"


def hasura_statement(form: str, size: int, zone: int) -> Statement:
    """What Hasura v2.51 sends. The flat statement is the one PostgreSQL logged in the limits run
    (2026-12-11, competitor-limits-2026-12-10.md); the nested one is that form with the lateral
    join Hasura's generator writes for an array relationship, its zone bound."""

    def obj(base: str, columns: Sequence[str], more: str = "") -> str:
        fields = ", ".join(f'"{base}"."{c}" AS "{c}"' for c in columns)
        return f'row_to_json((SELECT "_e" FROM (SELECT {fields}{more}) AS "_e"))'

    if form == "trips":
        return Statement(
            'SELECT coalesce(json_agg("root" ORDER BY "root.pg.trip_id" ASC NULLS LAST), \'[]\') '
            f'AS "root" FROM (SELECT {obj("_root.base", cv.TRIP_FORM_COLUMNS)} AS "root", '
            '"_root.base"."trip_id" AS "root.pg.trip_id" FROM (SELECT * FROM "public"."taxi_trips" '
            f'WHERE (\'true\') ORDER BY "trip_id" ASC NULLS LAST LIMIT {size}) AS "_root.base" '
            'ORDER BY "root.pg.trip_id" ASC NULLS LAST) AS "_root"',
            (),
            True,
        )
    rel = "_root.ar.root.taxi_trips"
    key = "root.ar.root.taxi_trips.pg.trip_id"
    nested = f', "{rel}"."taxi_trips" AS "taxi_trips"'
    return Statement(
        'SELECT coalesce(json_agg("root"), \'[]\') AS "root" FROM (SELECT '
        f'{obj("_root.base", cv.ZONE_FORM_COLUMNS, nested)} AS "root" FROM (SELECT * FROM '
        '"public"."taxi_zones" WHERE (("public"."taxi_zones"."location_id") = (($1)::integer))) '
        'AS "_root.base" LEFT OUTER JOIN LATERAL (SELECT coalesce(json_agg("taxi_trips" ORDER BY '
        f'"{key}" ASC NULLS LAST), \'[]\') AS "taxi_trips" FROM (SELECT '
        f'{obj(rel + ".base", cv.TRIP_FORM_COLUMNS)} AS "taxi_trips", "{rel}.base"."trip_id" AS '
        f'"{key}" FROM (SELECT * FROM "public"."taxi_trips" WHERE (("_root.base"."location_id") = '
        f'("pickup_zone_id")) ORDER BY "trip_id" ASC NULLS LAST LIMIT {size}) AS "{rel}.base" '
        f'ORDER BY "{key}" ASC NULLS LAST) AS "{rel}") AS "{rel}" ON (\'true\')) AS "_root"',
        (zone,),
        True,
    )


def statements(form: str, size: int, zone: int, captured: Statement) -> dict[str, Statement]:
    """Each variant's statement."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    values = (size,) if form == "trips" else (size, zone)
    few = form == "zone_trips" or size <= _STREAM_BATCH_ROWS
    out = {"today": captured, "today_raw": captured}
    if form == "zone_trips":
        out["nested_parsed"] = Statement(zone_rows("str"), values, True)
    for decimals in ("num", "str"):
        rows = row_objects(form, decimals)
        out[f"rows_{decimals}"] = Statement(rows, values, few)
        out[f"whole_{decimals}"] = Statement(
            f"SELECT coalesce(json_agg(j), '[]') FROM ({rows}) q", values, True
        )
    out["whole_landed"] = out["whole_num"]
    out["hasura"] = hasura_statement(form, size, zone)
    return out


# --------------------------------------------------------------------------------------------
# One request, through the product's driver, encoder and parts store
# --------------------------------------------------------------------------------------------


def form_columns(variant: str, form: str) -> list[Any]:
    """The compiled columns the encoder is given: checked against the booted server's own bytes,
    so a change of the compiler's is refused here, not measured as something else."""
    from provisa.compiler.sql_types import ColumnRef

    types = {c.name: c.provisa_type for c in (*tlc.TRIP_COLUMNS, *tlc.ZONE_COLUMNS)}

    def plain(names: Sequence[str], nested_in: str | None, cardinality: str | None) -> list[Any]:
        return [
            ColumnRef(None, n, cc.camel(n), nested_in, cardinality, integer=types[n] == "integer")
            for n in names
        ]

    if form == "trips":
        return plain(cv.TRIP_FORM_COLUMNS, None, None)
    zones = plain(cv.ZONE_FORM_COLUMNS, None, None)
    if variant == "nested_parsed":
        return [*zones, ColumnRef(None, CHILD, CHILD, None, "one-to-many", json=True)]
    # The typed join's row identities (REQ-2405): each trip is a row, the zone is numbered.
    trip, zone = "__provisa_row_t1", "__provisa_row_t0"
    return [
        *zones,
        *plain(cv.TRIP_FORM_COLUMNS, CHILD, "one-to-many"),
        ColumnRef(None, trip, trip, CHILD, "one-to-many", row_id="row"),
        ColumnRef(None, zone, zone, None, row_id="number"),
    ]


class Stages:
    """Wall and CPU seconds of each stage of one request, when one is profiled."""

    def __init__(self) -> None:
        self.wall: dict[str, float] = {}
        self.cpu: dict[str, float] = {}

    @contextlib.contextmanager
    def stage(self, name: str) -> Iterator[None]:
        wall, cpu = time.perf_counter(), time.process_time()
        yield
        self.wall[name] = self.wall.get(name, 0.0) + time.perf_counter() - wall
        self.cpu[name] = self.cpu.get(name, 0.0) + time.process_time() - cpu


class NoStages:
    @staticmethod
    def stage(_name: str) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


NO_STAGES = NoStages()


class Runner:
    """The one pooled connection and the embedded parts store requests run on."""

    def __init__(self, socket_dir: str, port: int) -> None:
        self._address = (socket_dir, port)
        self.driver: Any = None
        self.parts: Any = None
        self.backend = 0

    async def open(self) -> Runner:
        from provisa.cache.parts import PartsStore
        from provisa.cache.store import RedisCacheStore
        from provisa.executor.drivers.postgresql import PostgreSQLDriver

        self.driver = PostgreSQLDriver()
        host, port = self._address
        await self.driver.connect(host, port, DATABASE, "provisa", "provisa", 1, 1)
        with self.driver._borrow() as conn:  # noqa: SLF001
            self.backend = conn.info.backend_pid
        # The part sizes and the embedded store the GraphQL endpoint uses (_PART_SIZES).
        self.parts = await PartsStore.open(RedisCacheStore(None), None, batch_rows=1, range_rows=1)
        return self

    async def _stream(self, statement: Statement) -> Any:
        from provisa.executor.drivers.postgresql import _PgDirectStream
        from provisa.transpiler.bind_style import PYFORMAT, BoundStatement

        text = statement.sql
        if statement.values:
            text = re.sub(r"\$(\d+)", r"%(p\1)s", text.replace("%", "%%"))
        bound = BoundStatement(text, statement.values, PYFORMAT)
        if statement.bounded is None:
            return await self.driver.open_stream(bound)
        stream = _PgDirectStream(self.driver, bound)
        if statement.bounded:
            stream._open_bounded()  # noqa: SLF001
        else:
            stream._open_cursor(self.driver._FIRST_BATCH_ROWS)  # noqa: SLF001
        return stream

    async def _encoded(
        self, variant: str, form: str, statement: Statement, stages: Any
    ) -> AsyncIterator[bytes]:
        """The root's part entries as ``endpoint._StreamedField.rows`` makes them; for ``today_raw``
        the encoder reads libpq's result in place of psycopg's rows."""
        from provisa.executor.json_encoders import _encoders, plan_tuples
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        encoders = _encoders()
        writer = encoders.graphql.open_field(plan_tuples(form_columns(variant, form)), None)
        with stages.stage("execute"):
            stream = await self._stream(statement)
        kinds = [None if t is None else str(t) for t in stream.column_types]
        while True:
            with stages.stage("execute"):
                batch = await stream.fetch_raw(_STREAM_BATCH_ROWS)
            if not batch:
                break
            if variant == "today_raw":
                source = encoders.PgBatches([batch.pg_result], batch.zone, batch.kinds)
            else:
                with stages.stage("driver rows"):
                    rows = batch.rows()
                source = encoders.RowBatches([rows], kinds)
            with stages.stage("encode"):
                entry = writer.push(source).removeprefix(b"[").removeprefix(b",")
            if entry:
                yield entry
        with stages.stage("execute"):
            await stream.close()
        tail = writer.finish()[0]
        if tail not in (b"]", b"[]"):
            yield tail.removeprefix(b"[").removesuffix(b"]").removeprefix(b",")

    async def _passed(self, statement: Statement, stages: Any) -> AsyncIterator[bytes]:
        """Each fetch's one-column JSON values joined as they are: no decode, no parse."""
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        with stages.stage("execute"):
            stream = await self._stream(statement)
        while True:
            with stages.stage("execute"):
                batch = await stream.fetch_raw(_STREAM_BATCH_ROWS)
            if not batch:
                break
            with stages.stage("join"):
                value = batch.pg_result.get_value
                entry = b",".join([value(i, 0) for i in range(len(batch))])
            yield entry
        with stages.stage("execute"):
            await stream.close()

    async def _unbracketed(self, statement: Statement, stages: Any) -> AsyncIterator[bytes]:
        """The whole list's entries as one part entry."""
        async for value in self._passed(statement, stages):
            yield value[1:-1]

    async def answer(
        self, variant: str, form: str, statement: Statement, stages: Any = NO_STAGES
    ) -> list[bytes]:
        """The response body's chunks."""
        from provisa.cache.parts import ListRoot, ValueRoot

        name = ROOT[form]
        if variant in ENCODED:
            root: Any = ListRoot(name, self._encoded(variant, form, statement, stages))
        elif variant == "whole_landed":
            root = ListRoot(name, self._unbracketed(statement, stages))
        elif variant.startswith("rows"):
            root = ListRoot(name, self._passed(statement, stages))
        else:
            (value,) = [v async for v in self._passed(statement, stages)]
            root = ValueRoot(name, value)
        landing = await self.parts.land([root])
        if landing.errors:
            raise RuntimeError(f"{variant} {form}: {landing.errors}")
        body = [chunk async for chunk in landing.body()]
        await landing.finish(None)
        return body


# --------------------------------------------------------------------------------------------
# Process figures
# --------------------------------------------------------------------------------------------


def cpu_seconds(pid: int) -> float:
    import psutil

    t = psutil.Process(pid).cpu_times()
    return t.user + t.system


def check_cpu_clock() -> None:
    """psutil's CPU seconds of a process agree with the kernel's own for this one."""
    began, own = cpu_seconds(os.getpid()), time.process_time()
    while time.process_time() - own < 0.5:
        pass
    seen, spent = cpu_seconds(os.getpid()) - began, time.process_time() - own
    if abs(seen - spent) > 0.05:
        raise RuntimeError(f"psutil reads {seen:.3f} CPU seconds where {spent:.3f} were spent")


def peak_bytes() -> int:
    """This process's peak memory: macOS's lifetime physical footprint, which counts pages the
    system compressed, elsewhere the peak resident set."""
    if sys.platform != "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    buffer = (ctypes.c_uint64 * 64)()
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    if libproc.proc_pid_rusage(os.getpid(), 4, ctypes.byref(buffer)) != 0:
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    # rusage_info_v4: a 16-byte uuid, then uint64 fields; ri_lifetime_max_phys_footprint is the
    # 29th of them (sys/resource.h).
    return int(buffer[2 + 28])


def busiest_processes() -> list[str]:
    """The processes using the most CPU now: what else the machine is doing."""
    out = subprocess.run(
        ["ps", "-Aceo", "pcpu=,comm="], capture_output=True, text=True, check=True
    ).stdout
    rows = sorted((line.split(None, 1) for line in out.splitlines()), key=lambda r: -float(r[0]))
    return [f"{cmd.strip()} {cpu}%" for cpu, cmd in rows[:8]]


# --------------------------------------------------------------------------------------------
# The same answer
# --------------------------------------------------------------------------------------------


def parsed(body: bytes) -> Any:
    """The document with every number and string as its text, so 12.50 and "12.50" compare by
    digits; a number and a string are told apart by the caller's column lists."""
    return json.loads(body, parse_float=lambda t: ("number", t), parse_int=lambda t: ("number", t))


def in_todays_names(document: Any, form: str, variant: str) -> list[Any]:
    """Hasura's rows under Provisa's names."""
    rows = document["data"][ROOT[form]]
    if variant != "hasura":
        return rows

    def renamed(value: Any) -> Any:
        if isinstance(value, list):
            return [renamed(v) for v in value]
        if isinstance(value, dict):
            return {cc.camel(k): renamed(v) for k, v in value.items()}
        return value

    return renamed(rows)


def nested_in_order(rows: list[Any], form: str) -> bool:
    """Each nested list is in the ``trip_id`` order the query asks for; puts one that is not in
    that order. ``today``'s statement sorts its joined rows by the zone alone, and once PostgreSQL
    sorts them on disk (from 100,000 trips, at 4MB of work_mem) it keeps no order among them: the
    run records it, and every other variant must give the order itself."""
    if form == "trips":
        return True
    kept = True
    for zone in rows:
        ordered = sorted(zone[CHILD], key=lambda t: int(t[cc.camel(tlc.TRIP_KEY)][1]))
        kept = kept and ordered == zone[CHILD]
        zone[CHILD] = ordered
    return kept


def check_same(today: bytes, other: bytes, form: str, variant: str) -> bool:
    """``other`` is ``today``'s answer, but that its decimals are numbers where the variant says
    so: the same digits either way. Whether ``today`` gave its nested lists in the order asked."""
    decimals = {cc.camel(c) for c in DECIMALS}
    numbers = not variant.endswith("_str") and variant not in ENCODED

    def trips(rows: list[Any]) -> list[dict[str, Any]]:
        return rows if form == "trips" else [t for zone in rows for t in zone[CHILD]]

    want = in_todays_names(parsed(today), form, "today")
    got = in_todays_names(parsed(other), form, variant)
    kept = nested_in_order(want, form)
    if variant in ("today", "today_raw"):
        nested_in_order(got, form)
    if numbers:
        for trip in trips(want):
            for name in decimals:
                if trip[name] is not None:
                    trip[name] = ("number", trip[name])
    if want != got:
        pairs = zip(trips(want), trips(got), strict=False)
        first = next(((w, g) for w, g in pairs if w != g), (want[:1], got[:1]))
        raise RuntimeError(f"{variant} {form}: not today's answer: {str(first)[:800]}")
    return kept


# --------------------------------------------------------------------------------------------
# PostgreSQL and the captured statements
# --------------------------------------------------------------------------------------------


def start_postgres() -> Any:
    from tests.embedded_pg import start_local_postgres

    pg = start_local_postgres(
        settings={
            "shared_buffers": "512MB",
            "work_mem": "4MB",
            "logging_collector": "on",
            "log_destination": "csvlog",
        }
    )
    import psycopg

    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {DATABASE}")
    return pg


def logged(pg: Any, after: int) -> tuple[int, list[tuple[str, str]]]:
    """The bench database's logged (message, detail) pairs past the first ``after`` records."""
    records = []
    for path in sorted((pg.data / "log").glob("*.csv")):
        with path.open(newline="") as f:
            records += [r for r in csv.reader(f) if r[2] == DATABASE]
    return len(records), [(r[13], r[14]) for r in records[after:]]


_EXECUTED = re.compile(r"^execute [^:]*: (?:DECLARE \S+ NO SCROLL CURSOR FOR )?(.*)$", re.DOTALL)


def captured_statement(records: list[tuple[str, str]]) -> Statement:
    """The one statement over the taxi tables PostgreSQL executed, with the values it was sent."""
    found = set()
    for message, detail in records:
        match = _EXECUTED.match(message)
        if match is None or tlc.TRIPS_TABLE not in match.group(1):
            continue
        values = [int(v) for _, v in re.findall(r"\$(\d+) = '([^']*)'", detail)]
        found.add(Statement(match.group(1), tuple(values)))
    if len(found) != 1:
        raise RuntimeError(f"{len(found)} statements captured, wanted one: {records[:6]}")
    return found.pop()


def graphql_body(form: str, size: int, zone: int) -> dict[str, Any]:
    f = cv.flat_form(size) if form == "trips" else cv.nested_form(size, zone)
    spelling = f.spellings["provisa"]
    return {"query": spelling.query, "variables": dict(spelling.variables)}


def capture(pg: Any, sizes: Sequence[int], zone: int, out: Path) -> dict[str, Any]:
    """Boot Provisa (lean) on the PostgreSQL, send each form at each size, and keep the statement
    PostgreSQL received, the answer's bytes and, with the log off again, the HTTP time."""
    import httpx
    import local_proof as lp
    import psycopg
    import yaml

    def set_logging(value: str) -> None:
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:
            conn.execute(f"ALTER SYSTEM SET log_statement = '{value}'")  # type: ignore[arg-type]
            conn.execute("SELECT pg_reload_conf()")

    conf = cf.configuration("provisa", cf.LEAN)
    config = out / "provisa-lean.yaml"
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    config.write_text(yaml.safe_dump(cf.provisa_config(perf, conf), sort_keys=False))
    lp.control_plane_on_stack({cc.PROVISA_SOURCE: pg.port})
    server = lp._proof_server_class()(  # noqa: SLF001
        f"pgjson{os.getpid()}",
        engine="duckdb",
        control_plane="own",
        config=str(config),
        env={
            "PROVISA_BENCH_POSTGRESQL_HOST": "127.0.0.1",
            "PROVISA_BENCH_POSTGRESQL_PORT": str(pg.port),
            **cf.environment(conf),
        },
    )
    results: dict[str, Any] = {}
    server.start(timeout=600)
    try:
        url = server.base_url + cc.GRAPHQL_PATH["provisa"]
        headers = {"X-Provisa-Role": cc.PROVISA_ROLE}
        with httpx.Client(timeout=300.0) as client:

            def ask(form: str, size: int) -> bytes:
                answer = client.post(url, json=graphql_body(form, size, zone), headers=headers)
                if answer.status_code != 200 or b'"errors"' in answer.content[-2000:]:
                    raise RuntimeError(f"{form} {size}: {answer.status_code} {answer.text[:600]}")
                return answer.content

            set_logging("all")
            for size in sizes:
                for form in FORMS:
                    ask(form, size)
                    time.sleep(0.3)  # the log collector writes behind the statement
                    seen, _ = logged(pg, 0)
                    (out / f"server-{form}-{size}.json").write_bytes(ask(form, size))
                    time.sleep(0.3)
                    statement = captured_statement(logged(pg, seen)[1])
                    results[f"{form}_{size}"] = {
                        "sql": statement.sql,
                        "values": list(statement.values),
                    }
            set_logging("none")
            for size in sizes:
                for form in FORMS:
                    samples = []
                    ask(form, size)
                    for _ in range(HTTP_ITERATIONS[size]):
                        began = time.perf_counter()
                        ask(form, size)
                        samples.append((time.perf_counter() - began) * 1000)
                    samples.sort()
                    results[f"{form}_{size}"]["http_p50_ms"] = cv.percentile(samples, 50)
                    results[f"{form}_{size}"]["http_p95_ms"] = cv.percentile(samples, 95)
                    print(f"http {form}_{size}: {cv.percentile(samples, 50):.2f} ms", flush=True)
    finally:
        server.stop_process()
    return results


# --------------------------------------------------------------------------------------------
# The runs
# --------------------------------------------------------------------------------------------


async def measure(
    runner: Runner, form: str, size: int, work: dict[str, Statement], server_body: bytes
) -> dict[str, Any]:
    """Every variant's requests taken in turn, in a new order each round, so what else the machine
    does falls on all of them alike."""
    today = b"".join(await runner.answer("today", form, work["today"]))
    if today != server_body:
        raise RuntimeError(f"{form} {size}: the harness's bytes are not the server's")
    lengths = {}
    kept = True
    for variant in variants_of(form):
        body = b"".join(await runner.answer(variant, form, work[variant]))
        kept = check_same(today, body, form, variant)
        lengths[variant] = len(body)
    for _ in range(6):  # past PostgreSQL's five custom plans of a prepared statement
        for variant in variants_of(form):
            await runner.answer(variant, form, work[variant])
    wall: dict[str, list[float]] = {v: [] for v in variants_of(form)}
    ours = dict.fromkeys(variants_of(form), 0.0)
    theirs = dict.fromkeys(variants_of(form), 0.0)
    load = [os.getloadavg()[0]]
    order = variants_of(form)
    shuffle = random.Random(size).shuffle
    for _ in range(ITERATIONS[size]):
        shuffle(order)
        for variant in order:
            pg_cpu, own_cpu = cpu_seconds(runner.backend), time.process_time()
            began = time.perf_counter()
            body = await runner.answer(variant, form, work[variant])
            wall[variant].append((time.perf_counter() - began) * 1000)
            ours[variant] += time.process_time() - own_cpu
            theirs[variant] += cpu_seconds(runner.backend) - pg_cpu
            del body
    load.append(os.getloadavg()[0])
    n = ITERATIONS[size]
    result = {
        "today_in_the_order_asked": kept,
        "load_1m": load,
        "busiest": busiest_processes(),
        "variants": {},
    }
    for variant in variants_of(form):
        ordered = sorted(wall[variant])
        result["variants"][variant] = {
            "n": n,
            "p50_ms": cv.percentile(ordered, 50),
            "p95_ms": cv.percentile(ordered, 95),
            "min_ms": ordered[0],
            "pg_cpu_ms": theirs[variant] / n * 1000,
            "python_cpu_ms": ours[variant] / n * 1000,
            "bytes": lengths[variant],
        }
        print(f"{form}_{size} {variant}: {result['variants'][variant]}", flush=True)
    return result


async def profile(runner: Runner, form: str, work: dict[str, Statement]) -> dict[str, Any]:
    """Each variant's stages at the largest size: the median wall and CPU of ten requests."""
    out: dict[str, Any] = {}
    for variant in variants_of(form):
        taken = []
        for _ in range(10):
            stages = Stages()
            pg_cpu, own, began = (
                cpu_seconds(runner.backend),
                time.process_time(),
                time.perf_counter(),
            )
            await runner.answer(variant, form, work[variant], stages)
            stages.wall["total"] = time.perf_counter() - began
            stages.cpu["total"] = time.process_time() - own
            stages.cpu["postgresql"] = cpu_seconds(runner.backend) - pg_cpu
            taken.append(stages)
        out[variant] = {
            clock: {
                k: sorted(getattr(s, clock)[k] for s in taken)[5] * 1000
                for k in getattr(taken[0], clock)
            }
            for clock in ("wall", "cpu")
        }
        print(f"profile {form} {variant}: {out[variant]}", flush=True)
    return out


async def memory_worker(args: argparse.Namespace) -> None:
    """One variant in a process of its own: its peak memory after one-row requests, and after
    three of the size asked for."""
    captured = json.loads(Path(args.captured).read_text())
    runner = await Runner(args.socket, args.port).open()
    peaks = []
    for size, times in ((1, 3), (args.size, 3)):
        c = captured[f"{args.form}_{size}"]
        work = statements(args.form, size, args.zone, Statement(c["sql"], tuple(c["values"])))
        for _ in range(times):
            await runner.answer(args.variant, args.form, work[args.variant])
        peaks.append(peak_bytes())
    await runner.driver.close()
    print(json.dumps(peaks))


def memory(pg: Any, captured_path: Path, form: str, size: int, zone: int) -> dict[str, Any]:
    out = {}
    for variant in variants_of(form):
        command = [sys.executable, str(Path(__file__).resolve()), "memory-worker"]
        command += ["--captured", str(captured_path), "--socket", str(pg.data)]
        command += ["--port", str(pg.port), "--form", form, "--size", str(size)]
        command += ["--zone", str(zone), "--variant", variant]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise RuntimeError(f"memory worker {variant} {form}: {done.stderr[-3000:]}")
        base, peak = json.loads(done.stdout.splitlines()[-1])
        out[variant] = {"base_bytes": base, "peak_bytes": peak}
        print(f"memory {form}_{size} {variant}: {(peak - base) / 1e6:.1f} MB", flush=True)
    return out


def explained(pg: Any, work: dict[str, Statement]) -> dict[str, list[str]]:
    """Each variant's plan with its run time in PostgreSQL, its output neither sent nor counted."""
    import psycopg

    plans = {}
    with psycopg.connect(pg.dsn(DATABASE), autocommit=True) as conn:
        for variant, statement in work.items():
            text = re.sub(r"\$(\d+)", lambda m: str(statement.values[int(m[1]) - 1]), statement.sql)
            conn.execute("EXPLAIN (ANALYZE, TIMING OFF) " + text)  # type: ignore[arg-type]
            rows = conn.execute("EXPLAIN (ANALYZE, TIMING OFF) " + text)  # type: ignore[arg-type]
            plans[variant] = [r[0] for r in rows]
    return plans


async def run_sizes(pg: Any, args: argparse.Namespace, out: Path, result: dict[str, Any]) -> None:
    runner = await Runner(str(pg.data), pg.port).open()
    largest = max(args.sizes)
    for size in sorted(args.sizes):
        for form in FORMS:
            c = result["captured"][f"{form}_{size}"]
            work = statements(form, size, result["zone"], Statement(c["sql"], tuple(c["values"])))
            body = (out / f"server-{form}-{size}.json").read_bytes()
            result["runs"][f"{form}_{size}"] = await measure(runner, form, size, work, body)
            if size == largest:
                result["profile"][form] = await profile(runner, form, work)
                result["plans"][form] = explained(pg, work)
            (out / "passthrough.json").write_text(json.dumps(result, indent=1))
    await runner.driver.close()


def run(args: argparse.Namespace) -> int:
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    check_cpu_clock()
    result: dict[str, Any] = {"runs": {}, "profile": {}, "plans": {}, "memory": {}}
    pg = start_postgres()
    try:
        loaded = tlc.load(pg.dsn(DATABASE), Path(args.cache_dir).expanduser(), months=["2024-01"])
        zone = cv.busiest_zone(pg.dsn(DATABASE), max(args.sizes))
        result |= {"loaded": loaded, "zone": zone, "busiest_before": busiest_processes()}
        result["captured"] = capture(pg, sorted({1, *args.sizes}), zone, out)
        captured_path = out / "captured.json"
        captured_path.write_text(json.dumps(result["captured"], indent=1))
        asyncio.run(run_sizes(pg, args, out, result))
        for size in [s for s in (10_000, 100_000) if s in args.sizes]:
            for form in FORMS:
                key = f"{form}_{size}"
                result["memory"][key] = memory(pg, captured_path, form, size, zone)
        (out / "passthrough.json").write_text(json.dumps(result, indent=1))
    finally:
        pg.stop()
    print(tables(result))
    return 0


# --------------------------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------------------------


def _ms(value: float) -> str:
    return f"{value:.2f}" if value < 10 else f"{value:.1f}" if value < 100 else f"{value:.0f}"


def tables(result: dict[str, Any]) -> str:
    """The result as the report's markdown tables."""
    lines = []
    for title, keys in (
        ("p50 / p95 (ms)", ("p50_ms", "p95_ms")),
        ("CPU per request, PostgreSQL + Python (ms)", ("pg_cpu_ms", "python_cpu_ms")),
    ):
        lines += [f"### {title}", "", "| Form | " + " | ".join(VARIANTS) + " |"]
        lines.append("|---" * (len(VARIANTS) + 1) + "|")
        joint = " / " if "p95_ms" in keys else " + "
        for form in FORMS:
            for name, r in result["runs"].items():
                if name.rsplit("_", 1)[0] == form:
                    cells = [
                        joint.join(_ms(r["variants"][v][k]) for k in keys)
                        if v in r["variants"]
                        else "-"
                        for v in VARIANTS
                    ]
                    lines.append(f"| {name} | " + " | ".join(cells) + " |")
        lines.append("")
    lines += ["### Response bytes", "", "| Form | " + " | ".join(VARIANTS) + " |"]
    lines.append("|---" * (len(VARIANTS) + 1) + "|")
    for name, r in result["runs"].items():
        cells = [f"{r['variants'][v]['bytes']:,}" if v in r["variants"] else "-" for v in VARIANTS]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "### Peak memory over a one-row request (MB)", ""]
    lines += ["| Form | " + " | ".join(VARIANTS) + " |", "|---" * (len(VARIANTS) + 1) + "|"]
    for name, m in result["memory"].items():
        cells = [
            f"{(m[v]['peak_bytes'] - m[v]['base_bytes']) / 1e6:.0f}" if v in m else "-"
            for v in VARIANTS
        ]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "### Booted Provisa over HTTP, p50 / p95 (ms), and the load average", ""]
    lines += ["| Form | HTTP | Load before, after |", "|---|---|---|"]
    for name, r in result["runs"].items():
        c = result["captured"][name]
        load = ", ".join(f"{x:.1f}" for x in r["load_1m"])
        lines.append(f"| {name} | {_ms(c['http_p50_ms'])} / {_ms(c['http_p95_ms'])} | {load} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="measure everything on a PostgreSQL of its own")
    r.add_argument("--cache-dir", required=True, help="where the pinned TLC files are kept")
    r.add_argument("--out", required=True)
    r.add_argument("--sizes", type=int, nargs="+", default=list(cv.SIZES), choices=cv.SIZES)
    t = sub.add_parser("tables", help="print a result's tables")
    t.add_argument("result", type=Path)
    m = sub.add_parser("memory-worker", help="one variant's peak memory (started by run)")
    for name in ("captured", "socket", "form", "variant"):
        m.add_argument(f"--{name}", required=True)
    for name in ("port", "size", "zone"):
        m.add_argument(f"--{name}", required=True, type=int)
    args = parser.parse_args(argv)
    if args.command == "tables":
        print(tables(json.loads(args.result.read_text())))
        return 0
    if args.command == "memory-worker":
        asyncio.run(memory_worker(args))
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
