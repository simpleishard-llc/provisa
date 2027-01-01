# Copyright (c) 2026 Kenneth Stott
# Canary: 255e8169-5dc1-433e-93bc-93c693a90dc0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""PostgreSQL writing an answer's JSON against Provisa's encoder writing it (REQ-2396, REQ-2404).

A measurement, no product code: the same read of one PostgreSQL in each form (pgjson/src/lib.rs):

* ``typed``: typed columns, written by the product's compiled encoder, a decimal as the string of
  its exact digits (what the product answers today); ``typed_num`` the same with decimals as JSON
  numbers, the encoder's form for a Float column;
* ``rows``: PostgreSQL writes each root row as one JSON value, passed through undecoded with only
  the outer document added; ``whole``: PostgreSQL writes the whole list as one value. Both in
  PostgreSQL's JSON form (REQ-2171): its own spelling, a decimal as a string;
* ``rows_raw``, ``whole_raw``: the same with nothing formatted: decimals are PostgreSQL's numbers;
* ``fetch``: the typed read alone, nothing written.

The reads are flat: eight columns of one type at a time (text, integer, decimal, date,
timestamptz, float), then three whole answers: the TLC trips (five integers, three decimals), a
text and integer table, and one heavy in decimals, dates, timestamps and timestamptz. Latency is
from the statement's send to the answer's last byte in memory; no HTTP. The client runs on the
product's CPUs and its process CPU is Provisa's; PostgreSQL's is its container's cgroup.

The HTTP part reads the trips from the running products: Provisa, and Hasura with decimals as JSON
numbers (its default) and as strings (its setting), for the cost of exact decimals there.

    python pg_json_forms.py run --out DIR --mem-limit 16g --months 2024-01
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import competitor_check as cc
import competitor_stack as cs
import competitor_volume as cv
import configurations as cf
import loadgen
import tlc

SCHEMA = "bench_json"
ROWS = 100_000
SIZES = (1, 1_000, 100_000)
CLIENTS = (1, 16)
ROUNDS = 2
WARMUP_S, WINDOW_S = 1.0, 4.0
# At least this many answers a connection, however long one takes.
LEAST = {1: 5, 16: 2}
CRATE = Path(__file__).resolve().parent / "pgjson"
DECIMAL = "numeric"


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    name: str
    pg_type: str
    value: str = ""  # its SQL for row ``i``


@dataclass(frozen=True)
class Table:
    name: str
    relation: str
    key: str
    columns: tuple[Column, ...]
    kind: str  # "one type" or "whole answer"

    @property
    def decimals(self) -> bool:
        return any(c.pg_type.startswith(DECIMAL) for c in self.columns)


def _eight(name: str, pg_type: str, value: Callable[[int], str]) -> Table:
    columns = tuple(Column(f"c{k}", pg_type, value(k)) for k in range(1, 9))
    return Table(name, f"{SCHEMA}.{name}", "id", columns, "one type")


def _moment(k: int) -> str:
    """A time with microseconds, different in every row and column."""
    return f"timestamp '2024-01-01' + (i * {k} * 1.234567 + {k} * 0.000001) * interval '1 second'"


ONE_TYPE = (
    _eight("text", "text", lambda k: f"md5(i || '-{k}')"),
    _eight("integer", "integer", lambda k: f"((i::bigint * {7919 * k}) % 1000003)::integer"),
    _eight("decimal", "numeric(12,2)", lambda k: f"((i::bigint * {7919 * k}) % 10000019) / 100.0"),
    _eight("date", "date", lambda k: f"date '2000-01-01' + (i * {k}) % 9000"),
    _eight("timestamptz", "timestamptz", lambda k: f"({_moment(k)}) AT TIME ZONE 'UTC'"),
    _eight("float", "double precision", lambda k: f"sqrt(i::double precision * {k})"),
)
TEXT_INTEGER = Table(
    "text_integer",
    f"{SCHEMA}.text_integer",
    "id",
    (
        Column("order_id", "integer", "i"),
        Column("customer_id", "integer", "(i * 7919) % 50021"),
        Column("quantity", "integer", "1 + i % 40"),
        Column("zone_id", "integer", "1 + i % 265"),
        Column("customer", "text", "'Customer ' || (i * 7919) % 50021"),
        Column("city", "text", "(ARRAY['Astoria','Brooklyn Heights','JFK Airport'])[1 + i % 3]"),
        Column("status", "text", "(ARRAY['open','paid','shipped','returned'])[1 + i % 4]"),
        Column("note", "text", "'Leave \"' || left(md5(i::text), 12) || '\" at the door'"),
    ),
    "whole answer",
)
MONEY_AND_TIME = Table(
    "money_time",
    f"{SCHEMA}.money_time",
    "id",
    (
        Column("entry_id", "integer", "i"),
        Column("amount", "numeric(12,2)", "((i::bigint * 7919) % 10000019) / 100.0"),
        Column("rate", "numeric(18,6)", "((i::bigint * 104729) % 99999989) / 1000000.0"),
        Column("fee", "numeric(12,2)", "((i::bigint * 31) % 50021) / 100.0"),
        Column("due_on", "date", "date '2000-01-01' + i % 9000"),
        Column("booked_at", "timestamp", _moment(1)),
        Column("created_at", "timestamptz", f"({_moment(2)}) AT TIME ZONE 'UTC'"),
        Column("settled_at", "timestamptz", f"({_moment(3)}) AT TIME ZONE 'UTC'"),
    ),
    "whole answer",
)
_TRIP_TYPES = {c.name: c.pg_type for c in tlc.TRIP_COLUMNS}
TRIPS = Table(
    "trips",
    f"public.{tlc.TRIPS_TABLE}",
    tlc.TRIP_KEY,
    tuple(Column(n, _TRIP_TYPES[n]) for n in cv.TRIP_FORM_COLUMNS),
    "whole answer",
)
MADE = (*ONE_TYPE, TEXT_INTEGER, MONEY_AND_TIME)
TABLES = (*ONE_TYPE, TRIPS, TEXT_INTEGER, MONEY_AND_TIME)


def create_sql(table: Table, rows: int = ROWS) -> str:
    columns = ", ".join(f"{c.name} {c.pg_type}" for c in table.columns)
    values = ", ".join(c.value for c in table.columns)
    return (
        f"CREATE TABLE {table.relation} ({table.key} integer PRIMARY KEY, {columns});\n"
        f"INSERT INTO {table.relation} SELECT i, {values} FROM generate_series(1, {rows}) AS i;\n"
    )


# --------------------------------------------------------------------------------------------
# The forms
# --------------------------------------------------------------------------------------------

TYPED, TYPED_NUM = "typed", "typed_num"
ROWS_FORM, ROWS_RAW = "rows", "rows_raw"
WHOLE, WHOLE_RAW = "whole", "whole_raw"
FETCH = "fetch"
FORMS = (TYPED, TYPED_NUM, ROWS_FORM, ROWS_RAW, WHOLE, WHOLE_RAW, FETCH)
WITH_DECIMALS_ONLY = (TYPED_NUM, ROWS_RAW, WHOLE_RAW)
# The native answerer's name of each form (pgjson/src/lib.rs).
NATIVE = {
    TYPED: "typed",
    TYPED_NUM: "typed",
    ROWS_FORM: "rows",
    ROWS_RAW: "rows",
    WHOLE: "whole",
    WHOLE_RAW: "whole",
    FETCH: "fetch",
}


def forms_of(table: Table) -> list[str]:
    """Without a decimal a form that differs only in how decimals are written is the other one."""
    return [f for f in FORMS if table.decimals or f not in WITH_DECIMALS_ONLY]


def form_sql(table: Table, form: str, size: int) -> str:
    """The read of the first ``size`` rows in ``form``."""
    text = form in (ROWS_FORM, WHOLE)

    def field(c: Column) -> str:
        return (
            f't.{c.name}{"::text" if text and c.pg_type.startswith(DECIMAL) else ""} AS "{c.name}"'
        )

    read = (
        f"SELECT {', '.join(field(c) for c in table.columns)} FROM {table.relation} t "
        f"ORDER BY t.{table.key} LIMIT {size}"
    )
    if NATIVE[form] == "rows":
        return f"SELECT row_to_json(r) FROM ({read}) r"
    if NATIVE[form] == "whole":
        return f"SELECT coalesce(json_agg(row_to_json(r)), '[]') FROM ({read}) r"
    return read


def encoder_columns(table: Table, form: str) -> list[tuple]:
    """The columns as the product's compiler gives them to its encoder."""
    from provisa.compiler.sql_types import ColumnRef
    from provisa.executor.json_encoders import plan_tuples

    return plan_tuples(
        [
            ColumnRef(
                None,
                c.name,
                c.name,
                None,
                integer=c.pg_type == "integer",
                number=form == TYPED_NUM and c.pg_type.startswith(DECIMAL),
            )
            for c in table.columns
        ]
    )


_READ: dict[str, Callable[[Any], Any]] = {
    "numeric": lambda v: Decimal(str(v)),
    "date": date.fromisoformat,
    "timestamp": datetime.fromisoformat,
    "timestamptz": datetime.fromisoformat,
}


def rows_of(table: Table, answer: bytes) -> list[tuple]:
    """The answer's rows as values, so two spellings of one value are the same."""
    reads = [_READ.get(c.pg_type.split("(")[0], lambda v: v) for c in table.columns]
    rows = json.loads(answer, parse_float=None)["data"]["rows"]
    return [
        tuple(read(row[c.name]) for read, c in zip(reads, table.columns, strict=True))
        for row in rows
    ]


# --------------------------------------------------------------------------------------------
# The answerer
# --------------------------------------------------------------------------------------------


def build_crate(directory: Path) -> None:
    """Compile pgjson and put its module where this process imports it."""
    target = directory / "pgjson-target"
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "--manifest-path", str(CRATE / "Cargo.toml")],
        check=True,
        env=os.environ | {"CARGO_TARGET_DIR": str(target), "PYO3_PYTHON": sys.executable},
    )
    (built,) = (target / "release").glob("libbench_pgjson.so")
    module = directory / "bench_pgjson.so"
    module.write_bytes(built.read_bytes())
    sys.path.insert(0, str(directory))


@contextlib.contextmanager
def connections(dsn: str, n: int) -> Iterator[list[Any]]:
    """``n`` connections that read as the product's pooled ones do."""
    import psycopg

    from provisa.executor.drivers.postgresql import _configure

    # psycopg prepares nothing itself: the statements on these are the answerer's
    held = [
        psycopg.connect(dsn, autocommit=True, prepare_threshold=None, options="-c TimeZone=UTC")
        for _ in range(n)
    ]
    for conn in held:
        _configure(conn)
    try:
        yield held
    finally:
        for conn in held:
            conn.close()


def answerer(table: Table, form: str, size: int, held: Sequence[Any]) -> Any:
    import bench_pgjson  # pyright: ignore[reportMissingImports] -- build_crate made it

    from provisa.executor.drivers.postgresql import _psycopg_libpq, _raw_kinds
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    sql = form_sql(table, form, size)
    read: list[tuple[int, int]] = []
    if NATIVE[form] == "typed":
        result = held[0].pgconn.exec_(f"{form_sql(table, form, 1)}".encode())
        oids = [result.ftype(i) for i in range(result.nfields)]
        kinds = _raw_kinds(held[0], oids)
        if kinds is None:
            raise RuntimeError(f"{table.name}: the product's raw reader does not read {oids}")
        read = list(zip(oids, kinds, strict=True))
    # An answerer prepares its statement itself; two forms may read with the same text.
    for conn in held:
        conn.execute("DEALLOCATE ALL")
    return bench_pgjson.Answerer(
        _psycopg_libpq(),
        [conn.pgconn.pgconn_ptr for conn in held],
        NATIVE[form],
        sql,
        encoder_columns(table, form),
        read,
        zone="UTC",
        rows=size,
        batch=_STREAM_BATCH_ROWS,
    )


def check_same(table: Table, size: int, held: Sequence[Any]) -> dict[str, dict[str, int]]:
    """Every form's answer holds the same values; its sizes, for the report."""
    sizes: dict[str, dict[str, int]] = {}
    want: list[tuple] | None = None
    for form in forms_of(table):
        body, wire, rows = answerer(table, form, size, held[:1]).answer()
        sizes[form] = {"answer_bytes": len(body), "wire_bytes": wire, "wire_rows": rows}
        if form == FETCH:
            continue
        got = rows_of(table, body)
        want = got if want is None else want
        if len(got) != size or got != want:
            raise RuntimeError(f"{table.name} {size}: {form} answers other rows than {TYPED}")
    return sizes


# --------------------------------------------------------------------------------------------
# PostgreSQL's memory
# --------------------------------------------------------------------------------------------


def host_pid(backend: int) -> int:
    """The backend's pid outside its container, from ``NSpid``."""
    found = []
    for status in Path("/proc").glob("[0-9]*/status"):
        try:
            fields = dict(line.split(":", 1) for line in status.read_text().splitlines())
        except (FileNotFoundError, ProcessLookupError):  # a process that ended meanwhile
            continue
        inside = fields["NSpid"].split()
        if fields["Name"].strip() == "postgres" and len(inside) > 1 and int(inside[-1]) == backend:
            found.append(int(status.parent.name))
    if len(found) != 1:
        raise RuntimeError(f"backend {backend} is {found} on the host")
    return found[0]


def anon_bytes(pid: int) -> int:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("RssAnon:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError(f"/proc/{pid}/status names no RssAnon")


def peak_memory(table: Table, form: str, size: int, dsn: str) -> dict[str, int]:
    """The anonymous memory one request adds to its PostgreSQL backend and to this process: each
    read every 2 ms over one request on a new connection, over what it was before it."""
    with connections(dsn, 1) as held:
        ready = answerer(table, form, size, held)
        # what earlier requests freed goes back first, or this one would reuse it uncounted
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        pids = {"postgresql": host_pid(held[0].info.backend_pid), "client": os.getpid()}
        before = {name: anon_bytes(pid) for name, pid in pids.items()}
        peak = dict(before)
        done = threading.Event()

        def watch() -> None:
            while not done.is_set():
                for name, pid in pids.items():
                    peak[name] = max(peak[name], anon_bytes(pid))
                time.sleep(0.002)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            ready.answer_dropped()
        finally:
            done.set()
            watcher.join()
    return {name: peak[name] - before[name] for name in pids}


# --------------------------------------------------------------------------------------------
# Each type's text
# --------------------------------------------------------------------------------------------

# A type, a value of it and how the product's compiler marks such a column (ColumnRef).
TYPE_VALUES: tuple[tuple[str, str, str], ...] = (
    ("smallint", "'-7'::smallint", "integer"),
    ("integer", "42", "integer"),
    ("bigint", "9007199254740993", "integer"),
    ("numeric(12,2)", "12.50::numeric(12,2)", ""),
    ("numeric", "12.500::numeric", "number"),
    ("numeric NaN", "'NaN'::numeric(12,2)", ""),
    ("money", "'1234.50'::money", "number"),
    ("real", "0.1::real", ""),
    ("double precision", "0.1::float8", ""),
    ("double precision, whole", "3::float8", ""),
    ("double precision, large", "1e21::float8", ""),
    ("double precision infinity", "'Infinity'::float8", ""),
    ("boolean", "true", ""),
    ("text", "'a \"b\" é'", ""),
    ("text, control character", "E'a\\tb\\x01'", ""),
    ("character(5)", "'ab'::char(5)", ""),
    ("uuid", "'5f2b6e5e-8b7c-4b52-9a6b-0d6f0a5c2f11'::uuid", ""),
    ("date", "date '2024-02-29'", ""),
    ("date infinity", "'infinity'::date", ""),
    ("time", "time '09:05:07.5'", ""),
    ("timetz", "timetz '09:05:07+02'", ""),
    ("timestamp", "timestamp '2024-02-29 09:05:07'", ""),
    ("timestamp, tenths", "timestamp '2024-02-29 09:05:07.5'", ""),
    ("timestamptz", "timestamptz '2024-02-29 09:05:07+02'", ""),
    ("timestamptz, tenths", "timestamptz '2024-02-29 09:05:07.5+02'", ""),
    ("interval", "interval '1 day 02:03:04'", ""),
    ("json", '\'{"a": 1.50, "b":[1, 2]}\'::json', "json"),
    ("jsonb", '\'{"a": 1.50, "b":[1, 2]}\'::jsonb', "json"),
    ("bytea", "'\\xdeadbeef'::bytea", ""),
    ("inet", "'10.0.0.1/24'::inet", ""),
    ("integer[]", "ARRAY[1, 2, NULL]", ""),
    ("text[]", "ARRAY['a', 'b c']", ""),
    ("numeric(12,2)[]", "ARRAY[1.50, 2.00]::numeric(12,2)[]", ""),
    ("timestamptz[]", "ARRAY[timestamptz '2024-02-29 09:05:07+00']", ""),
)


def type_texts(conn: Any) -> list[dict[str, Any]]:
    """Each type's value as the product's encoder writes it and as ``row_to_json`` does (with
    decimals cast to text, REQ-2171), and whether the texts are the same."""
    from provisa.compiler.sql_types import ColumnRef
    from provisa.executor.drivers.postgresql import _raw_rows
    from provisa.executor.json_encoders import _encoders, plan_tuples

    out = []
    for name, value, mark in TYPE_VALUES:
        typed = conn.pgconn.exec_params(f"SELECT {value} AS v".encode(), None)
        if typed.error_message:
            raise RuntimeError(f"{name}: {typed.error_message.decode()}")
        raw = _raw_rows(conn, typed)
        encoders = _encoders()
        if raw is not None:
            source = encoders.PgBatches([raw.pg_result], raw.zone, raw.kinds)
        else:
            from psycopg.adapt import Transformer

            loaded = Transformer.from_context(conn)
            loaded.set_pgresult(typed)
            source = encoders.RowBatches([loaded.load_rows(0, 1, tuple)], [None])
        columns = [ColumnRef(None, "v", "v", None, **({mark: True} if mark else {}))]
        ours = encoders.graphql.encode_field(source, plan_tuples(columns), None)[0].decode()
        cast = "::text" if name.split("(")[0].split(" ")[0] == DECIMAL and "[]" not in name else ""
        cell = conn.execute(f"SELECT row_to_json(r)::text FROM (SELECT ({value}){cast} AS v) r")
        theirs = f"[{cell.fetchone()[0]}]"
        out.append(
            {
                "type": name,
                "encoder": ours,
                "postgresql": theirs,
                "same_text": ours == theirs,
                "same_value": json.loads(ours) == json.loads(theirs),
            }
        )
    return out


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def measure_point(
    table: Table,
    form: str,
    size: int,
    held: Sequence[Any],
    sizes: Mapping[str, int],
    database_cpu: str,
    warmup_s: float,
    window_s: float,
) -> dict[str, Any]:
    ready = answerer(table, form, size, held)
    took, cpu_s, database_cpu_s, wall_s = ready.measure(
        warmup_s, window_s, LEAST[len(held)], sizes["answer_bytes"], database_cpu
    )
    ordered = sorted(took)
    return {
        "table": table.name,
        "kind": table.kind,
        "form": form,
        "rows": size,
        "clients": len(held),
        "n": len(ordered),
        "p50_ms": cv.percentile(ordered, 50),
        "p95_ms": cv.percentile(ordered, 95),
        "rps": len(ordered) / wall_s,
        "client_cpu_ms": cpu_s * 1000 / len(ordered),
        "postgresql_cpu_ms": database_cpu_s * 1000 / len(ordered),
        **sizes,
    }


def http_points(stack: cs.Stack, binary: Path, args: argparse.Namespace) -> list[dict[str, Any]]:
    """The trips over HTTP: Provisa (decimals as strings), Hasura by default (JSON numbers) and
    Hasura told to write them as strings."""
    stringify = {"HASURA_GRAPHQL_STRINGIFY_NUMERIC_TYPES": "true"}
    setups = (
        ("provisa", "strings", {}),
        ("hasura", "numbers", {}),
        ("hasura", "strings", stringify),
    )
    out = []
    for product, decimals, env in setups:
        stack.extra_env[product] = env
        stack.bring_up(cf.configuration(product, cf.LEAN))
        stack.settle(product)
        for size in args.sizes:
            form = cv.flat_form(size)
            spelling = form.spellings[product]
            body = {"query": spelling.query, "variables": dict(spelling.variables)}
            headers = cc.headers_for(product)
            answer = cs.httpx.post(stack.url(product), json=body, headers=headers, timeout=600.0)
            answer.raise_for_status()
            rows = form.spellings[product].extract(answer.json()["data"])
            if len(rows) != size:
                raise RuntimeError(f"{product} {form.id}: {len(rows)} rows")
            as_text = isinstance(rows[0]["fare_amount"], str)
            if as_text != (decimals == "strings"):
                raise RuntimeError(f"{product}: decimals are not {decimals}: {rows[0]}")
            for _ in range(4 * stack.workers):  # every worker has kept the read
                cs.httpx.post(stack.url(product), json=body, headers=headers, timeout=600.0)
            for clients in args.clients:
                step = loadgen.step(
                    binary,
                    stack.url(product),
                    body,
                    headers,
                    clients,
                    loadgen.data_size(answer.content),
                    args.warmup_s,
                    args.window_s * (4 if size == max(SIZES) else 1),
                    {
                        "product": lambda p=product: stack.cpu_seconds(p),
                        "postgresql": stack.postgresql_cpu_seconds,
                    },
                )
                head = {"product": product, "decimals": decimals, "rows": size}
                out.append(head | {"answer_bytes": len(answer.content)} | step)
        stack.stop(product)
    return out


def run_all(args: argparse.Namespace) -> int:
    with cs.Stack(args) as stack:
        out = stack.out.resolve()
        binary = loadgen.build(out)
        build_crate(out)
        stack.execute(f"CREATE SCHEMA {SCHEMA};\n" + "".join(create_sql(t) for t in MADE))
        stack.vacuum()
        result: dict[str, Any] = {
            "host": cs.host_facts(stack.plan),
            "settings": {
                "warmup_s": args.warmup_s,
                "window_s": args.window_s,
                "rounds": args.rounds,
                "provisa_workers": stack.workers,
            },
            "load": stack.loaded,
        }

        def save(**more: Any) -> None:
            result.update(more)
            (out / "pgjson.json").write_text(json.dumps(result, indent=1))

        # The client is Provisa's part of the read: it runs on the product's CPUs.
        os.sched_setaffinity(0, stack.plan.product)
        with connections(stack.dsn, 1) as held:
            save(types=type_texts(held[0]))
            sizes = {(t.name, n): check_same(t, n, held) for t in TABLES for n in args.sizes}
        database_cpu = str(stack.postgresql_cgroup() / "cpu.stat")
        points = [
            (t, f, n, c)
            for t in TABLES
            for f in forms_of(t)
            for n in args.sizes
            for c in args.clients
        ]
        measured: list[dict[str, Any]] = []
        with connections(stack.dsn, max(args.clients)) as held:
            for turn in range(args.rounds):
                random.Random(turn).shuffle(points)
                for table, form, size, clients in points:
                    point = measure_point(
                        table,
                        form,
                        size,
                        held[:clients],
                        sizes[table.name, size][form],
                        database_cpu,
                        args.warmup_s,
                        args.window_s,
                    )
                    measured.append({"round": turn} | point)
                save(points=measured)
        largest = max(args.sizes)
        memory = [
            {"table": t.name, "form": f, "rows": largest} | peak_memory(t, f, largest, stack.dsn)
            for t in (TRIPS, TEXT_INTEGER, MONEY_AND_TIME)
            for f in forms_of(t)
            if f != FETCH
        ]
        save(memory=memory)
        os.sched_setaffinity(0, stack.plan.harness)
        save(http=http_points(stack, binary, args))
    return 0


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------

FIGURES = ("p50_ms", "p95_ms", "rps", "client_cpu_ms", "postgresql_cpu_ms")
FORM_LABEL = {
    TYPED: "typed columns, encoder writes",
    TYPED_NUM: "typed columns, encoder writes, decimals as numbers",
    ROWS_FORM: "PostgreSQL writes each row",
    ROWS_RAW: "PostgreSQL writes each row, nothing formatted",
    WHOLE: "PostgreSQL writes the whole list",
    WHOLE_RAW: "PostgreSQL writes the whole list, nothing formatted",
    FETCH: "typed columns read, nothing written",
}
# Two figures closer than this are the same: the two rounds of one point differ by as much.
SAME = 0.05


def averaged(points: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int, int], dict[str, Any]]:
    """(table, rows, clients) -> form -> its figures, each the mean of its rounds'."""
    grouped: dict[tuple[str, int, int], dict[str, list[Mapping[str, Any]]]] = {}
    for p in points:
        key = (p["table"], p["rows"], p["clients"])
        grouped.setdefault(key, {}).setdefault(p["form"], []).append(p)
    return {
        key: {
            form: {f: statistics.mean(r[f] for r in rounds) for f in FIGURES}
            | {"wire_bytes": rounds[0]["wire_bytes"], "answer_bytes": rounds[0]["answer_bytes"]}
            for form, rounds in forms.items()
        }
        for key, forms in grouped.items()
    }


def cpu_ms(figures: Mapping[str, Any]) -> float:
    return figures["client_cpu_ms"] + figures["postgresql_cpu_ms"]


def verdict(typed: Mapping[str, Any], built: Mapping[str, Any]) -> str:
    """Who is faster at p50, and what PostgreSQL writing the JSON does to the CPU in all."""
    ratio = built["p50_ms"] / typed["p50_ms"]
    if abs(ratio - 1) <= SAME:
        faster = "same latency"
    else:
        faster = "PostgreSQL faster" if ratio < 1 else "encoder faster"
    total = cpu_ms(built) / cpu_ms(typed)
    if total < 1 - SAME:
        cpu = "less CPU in all"
    elif built["client_cpu_ms"] < typed["client_cpu_ms"]:
        cpu = "CPU only moved to PostgreSQL" if total <= 1 + SAME else "moved, and more in all"
    else:
        cpu = "same CPU in all" if total <= 1 + SAME else "more CPU in all"
    return f"{faster} ({ratio:.2f}x), {cpu} ({total:.2f}x)"


def figures_table(result: Mapping[str, Any], clients: int, size: int) -> list[str]:
    lines = [
        "| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes "
        "| Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    got = averaged(result["points"])
    for table in TABLES:
        forms = got.get((table.name, size, clients), {})
        for form in FORMS:
            if form not in forms:
                continue
            f = forms[form]
            lines.append(
                f"| {table.name} | {FORM_LABEL[form]} | {f['p50_ms']:,.3f} | {f['p95_ms']:,.3f} "
                f"| {f['rps']:,.1f} | {f['wire_bytes']:,} | {f['client_cpu_ms']:,.3f} "
                f"| {f['postgresql_cpu_ms']:,.3f} | {cpu_ms(f):,.3f} |"
            )
    return lines


def verdict_table(result: Mapping[str, Any], form: str) -> list[str]:
    """``form`` against the encoder, decimals as strings in both."""
    got = averaged(result["points"])
    keys = sorted({(n, c) for _, n, c in got})
    head = [f"{n:,} rows, {c} client{'s' if c > 1 else ''}" for n, c in keys]
    lines = [f"| Read | {' | '.join(head)} |", "|---" * (len(keys) + 1) + "|"]
    for table in TABLES:
        cells = [
            verdict(got[table.name, n, c][TYPED], got[table.name, n, c][form]) for n, c in keys
        ]
        lines.append(f"| {table.name} | {' | '.join(cells)} |")
    return lines


def memory_table(result: Mapping[str, Any]) -> list[str]:
    lines = [
        "| Read | Form | Rows | PostgreSQL backend, MiB | Provisa, MiB |",
        "|---|---|---|---|---|",
    ]
    return lines + [
        f"| {m['table']} | {FORM_LABEL[m['form']]} | {m['rows']:,} "
        f"| {m['postgresql'] / (1 << 20):,.1f} | {m['client'] / (1 << 20):,.1f} |"
        for m in result["memory"]
    ]


def types_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Type | Encoder | PostgreSQL | Same value |", "|---|---|---|---|"]
    return lines + [
        f"| {t['type']} | `{t['encoder']}` | `{t['postgresql']}` "
        f"| {'yes' if t['same_value'] else 'no'} |"
        for t in result["types"]
        if not t["same_text"]
    ]


def http_table(result: Mapping[str, Any]) -> list[str]:
    lines = [
        "| Product | Decimals as | Rows | Clients | p50 ms | p95 ms | Requests/s | Errors "
        "| Answer bytes | Product CPU ms | PostgreSQL CPU ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in result["http"]:
        cpu = s["cpu_ms_per_request"]
        lines.append(
            f"| {cc.LABEL[s['product']]} | {s['decimals']} | {s['rows']:,} | {s['connections']} "
            f"| {s['p50_ms']:,.2f} | {s['p95_ms']:,.2f} | {s['rps']:,.1f} | {s['errors']} "
            f"| {s['answer_bytes']:,} | {cpu['product']:,.2f} | {cpu['postgresql']:,.2f} |"
        )
    return lines


def print_tables(path: Path) -> int:
    result = json.loads(path.read_text())
    for form in (ROWS_FORM, WHOLE):
        print(f"\n{FORM_LABEL[form]}, against the encoder\n")
        print("\n".join(verdict_table(result, form)))
    for clients in CLIENTS:
        for size in SIZES:
            print(f"\n{size:,} rows, {clients} client{'s' if clients > 1 else ''}\n")
            print("\n".join(figures_table(result, clients, size)))
    for title, lines in (
        ("Memory of one request", memory_table(result)),
        ("Types whose text differs", types_table(result)),
        ("Over HTTP", http_table(result)),
    ):
        print(f"\n{title}\n")
        print("\n".join(lines))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    cs.add_arguments(run)
    run.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS), choices=sorted(LEAST))
    run.add_argument("--rounds", type=int, default=ROUNDS)
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    tables = sub.add_parser("tables")
    tables.add_argument("result", type=Path)
    args = parser.parse_args()
    return print_tables(args.result) if args.command == "tables" else run_all(args)


if __name__ == "__main__":
    raise SystemExit(main())
