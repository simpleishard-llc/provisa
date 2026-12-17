# Copyright (c) 2026 Kenneth Stott
# Canary: cc2e3691-8f50-4fda-826e-61eb36d84868
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What one small repeated read costs on each direct source and on each engine (REQ-2404): internal
figures, for deciding which reads the compiled path can take next.

    python direct_sources.py --out DIR --engine pg --target postgresql --target mysql
    python direct_sources.py --out DIR --engine trino --target replica

The same trips (tlc.py's first rows, eight columns) are loaded into every database asked for. One
Provisa server reads them over HTTP GraphQL, one row and a hundred rows a request:

* ``postgresql``: the direct read the compiled path (Rust) answers; ``postgresql-python`` is the
  same read sent to Python, which answers every other target;
* ``mysql``, ``oracle``, ``sqlserver``: direct reads through each source's own driver;
* ``replica``: a PostgreSQL table served by the engine from its landed, fresh replica. The landing
  is no part of any figure, and the freshness check is timed apart;
* ``replica-kept`` (pg engine, after ``replica``): the same with the engine's read pool keeping
  every connection it opens. As it is, the pool keeps one and closes the others after each call.

Each target is timed under load (requests a second, the product's CPU a request), then its driver
call alone (driver_probe): CPU, wall time, and the time it holds the GIL, sampled by py-spy.

With ``--pinned`` (Linux, cgroup v2, sudo) the databases, the product and the generator have cores
of their own, as competitor_stack.py splits them. Without it the run proves the forms on any host
and its figures are no measurement. Publish no figure of Oracle's or SQL Server's: their licences
restrict it.
"""

# Requirements: REQ-2404

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

import competitor_check as cc
import competitor_limits as cl
import competitor_stack as cs
import competitor_volume as cv
import loadgen
import tlc

REPO = Path(__file__).resolve().parents[4]
PROBE = Path(__file__).resolve().parent / "driver_probe"
PROJECT = "provisa-benchdirect"
COLUMNS = cv.TRIP_FORM_COLUMNS
MONEY = frozenset(c.name for c in tlc.TRIP_COLUMNS if c.pg_type.startswith("numeric"))
# A request with this header is Python's: the compiled path hands it over.
TO_PYTHON = {"baggage": "bench=direct-sources"}
ENGINE_DATABASE = "provisa_engine"
# The parts of the engine beside the databases. Trino's own catalogs at boot need the object store.
TRINO_PARTS = ("trino", "zaychik", "minio")
ZAYCHIK_IMAGE = "provisa-bench-zaychik"
OTEL_BUCKET = "provisa-otel"
MINIO_LOGIN = "minioadmin"  # the test stack's (tests/store_credentials.py)
REPLICA_TTL_S = 86_400  # past the run, so the replica stays fresh
SPY_HERTZ = 500

# The goal a target is judged against: requests a second on so many CPUs, with headroom.
GOAL_RPS, GOAL_CPUS, HEADROOM = 3_000, 16, 0.3
# The compiled path's own CPU a request with its PostgreSQL read in it, one row, as the bench VM
# measured it (job cached-read-timing, 2026-12-13, 16 clients): the cost a driver call is added to.
ADAPTER_MS = 0.178


# --------------------------------------------------------------------------------------------
# The databases
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Database:
    """One database: its image (the test stack's pins), its port inside, the source a Provisa
    config names it with, and the types of the trips table."""

    name: str
    image: str
    port: int
    environment: Mapping[str, str]
    health: str
    source: Mapping[str, Any]
    schema: str
    integer: str
    money: str
    quote: str
    command: tuple[str, ...] = ()


DATABASES = {
    d.name: d
    for d in (
        Database(
            "postgresql",
            "pgvector/pgvector:pg16-trixie",
            5432,
            {
                "POSTGRES_USER": "provisa",
                "POSTGRES_PASSWORD": "provisa",
                "POSTGRES_DB": "provisa_bench",
            },
            "pg_isready -U provisa -d provisa_bench -h 127.0.0.1 -p $$PGPORT",
            {"database": "provisa_bench", "username": "provisa", "password": "provisa"},
            "public",
            "integer",
            "numeric(10,2)",
            '""',
        ),
        Database(
            "mysql",
            "mysql@sha256:8c233bad33d520a7aae1c1e619c3a9775f4a1ba2d463d692fada04ec7f40be00",
            3306,
            {"MYSQL_ROOT_PASSWORD": "provisa", "MYSQL_DATABASE": "provisa"},
            "mysqladmin ping -h 127.0.0.1 -uroot -pprovisa",
            {"database": "provisa", "username": "root", "password": "provisa"},
            "provisa",
            "int",
            "decimal(10,2)",
            "``",
        ),
        Database(
            "oracle",
            "gvenzl/oracle-free@sha256:"
            "48a3d9db7fa7c2a2fdbdf5fff7502c93e807349a2d625718fe61668cc3daa844",
            1521,
            {"ORACLE_PASSWORD": "provisa"},
            "healthcheck.sh",
            {"database": "FREEPDB1", "username": "system", "password": "provisa"},
            "SYSTEM",
            "number(10)",
            "number(10,2)",
            '""',
        ),
        Database(
            "sqlserver",
            "mcr.microsoft.com/mssql/server@sha256:"
            "11927f5edc5122658e90b3a80ee36e8aef779310bf771415c1d89271859c73fd",
            1433,
            {"ACCEPT_EULA": "Y", "MSSQL_SA_PASSWORD": "Provisa_2026!"},
            "/opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P 'Provisa_2026!' -Q 'SELECT 1'",
            {"database": "master", "username": "sa", "password": "Provisa_2026!"},
            "dbo",
            "int",
            "decimal(10,2)",
            "[]",
        ),
    )
}


@dataclass(frozen=True)
class Target:
    name: str
    database: str
    replicate: int = -1
    headers: Mapping[str, str] | None = None
    keeps_connections: bool = False

    @property
    def table(self) -> str:
        return f"trips_{'replica' if self.replicate == 0 else self.database}"

    @property
    def field(self) -> str:
        return f"pb__{cv.camel(self.table)}"


TARGETS = {
    t.name: t
    for t in (
        Target("postgresql", "postgresql"),
        Target("postgresql-python", "postgresql", headers=TO_PYTHON),
        Target("mysql", "mysql"),
        Target("oracle", "oracle"),
        Target("sqlserver", "sqlserver"),
        Target("replica", "postgresql", replicate=0),
        Target("replica-kept", "postgresql", replicate=0, keeps_connections=True),
    )
}


def create_table(db: Database, table: str) -> str:
    """The trips table of ``db``, its names quoted so each database keeps them as written."""
    left, right = db.quote
    body = ", ".join(
        f"{left}{c}{right} {db.money if c in MONEY else db.integer}"
        + (" NOT NULL PRIMARY KEY" if c == tlc.TRIP_KEY else "")
        for c in COLUMNS
    )
    return f"CREATE TABLE {left}{table}{right} ({body})"


def insert_rows(db: Database, table: str, marks: Sequence[str]) -> str:
    left, right = db.quote
    names = ", ".join(f"{left}{c}{right}" for c in COLUMNS)
    return f"INSERT INTO {left}{table}{right} ({names}) VALUES ({', '.join(marks)})"


def trips(cache: Path, rows: int) -> list[tuple[Any, ...]]:
    """The first ``rows`` trips, as the values every database is given."""
    with httpx.Client(timeout=600.0) as client:
        path = tlc.download(tlc.TRIP_FILES[0], cache, client)
    out: list[tuple[Any, ...]] = []
    for batch in tlc.trip_batches(path, 1, rows):
        columns = [batch[c].to_pylist() for c in COLUMNS]
        out += [
            tuple(value(c, v) for c, v in zip(COLUMNS, row, strict=True))
            for row in zip(*columns, strict=True)
        ]
    if len(out) != rows:
        raise RuntimeError(f"{path.name} gave {len(out)} trips, not {rows}")
    return out


def value(column: str, v: Any) -> Any:
    if v is None:
        return None
    return Decimal(str(v)).quantize(Decimal("0.01")) if column in MONEY else int(v)


def connect(db: Database, port: int) -> Any:
    """A DB-API connection as the source's own login."""
    user, password, database = (db.source[k] for k in ("username", "password", "database"))
    if db.name == "postgresql":
        import psycopg2

        return psycopg2.connect(
            host="127.0.0.1", port=port, user=user, password=password, dbname=database
        )
    if db.name == "mysql":
        import pymysql

        return pymysql.connect(
            host="127.0.0.1", port=port, user=user, password=password, database=database
        )
    if db.name == "oracle":
        import oracledb

        return oracledb.connect(user=user, password=password, dsn=f"127.0.0.1:{port}/{database}")
    import pyodbc

    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER=127.0.0.1,{port};DATABASE={database};"
        f"UID={user};PWD={password};TrustServerCertificate=yes"
    )


def load(db: Database, port: int, table: str, rows: Sequence[tuple[Any, ...]]) -> None:
    marks = {
        "oracle": [f":{i + 1}" for i in range(len(COLUMNS))],
        "sqlserver": ["?"] * len(COLUMNS),
    }.get(db.name, ["%s"] * len(COLUMNS))
    conn = connect(db, port)
    try:
        cur = conn.cursor()
        cur.execute(create_table(db, table))
        if db.name == "postgresql":
            from psycopg2.extras import execute_values

            names = ", ".join(f'"{c}"' for c in COLUMNS)
            execute_values(cur, f'INSERT INTO "{table}" ({names}) VALUES %s', rows, page_size=5000)
        else:
            if db.name == "sqlserver":
                cur.fast_executemany = True
            for at in range(0, len(rows), 5000):
                cur.executemany(insert_rows(db, table, marks), rows[at : at + 5000])
        conn.commit()
        cur.close()
    finally:
        conn.close()


# --------------------------------------------------------------------------------------------
# The containers
# --------------------------------------------------------------------------------------------


def _health(command: str) -> dict[str, Any]:
    return {
        "test": ["CMD-SHELL", command],
        "interval": "3s",
        "timeout": "10s",
        "retries": 120,
    }


def services(
    databases: Iterable[str], engine: str, ports: Mapping[str, int], cpuset: str | None
) -> dict[str, Any]:
    """The databases asked for and, for Trino, its coordinator with Provisa's own configuration
    and the Flight SQL proxy in front of it. PostgreSQL listens inside on the port it is published
    on, so its own server (the pg engine's foreign servers) and the host name it alike."""
    out: dict[str, Any] = {}
    for name in databases:
        db = DATABASES[name]
        environment, inner = dict(db.environment), db.port
        if name == "postgresql":
            inner = ports[name]
            environment["PGPORT"] = str(inner)
        out[name] = {
            "image": db.image,
            "environment": environment,
            "ports": [f"127.0.0.1:{ports[name]}:{inner}"],
            "healthcheck": _health(db.health),
        }
    out["postgresql"] |= {
        "command": ["postgres", "-c", "max_connections=300", "-c", "shared_buffers=512MB"],
        "shm_size": "1g",
    }
    if engine == "trino":
        etc = REPO / "trino" / "etc"
        mounted = [
            f"{etc / f}:/etc/trino/{f}:ro"
            for f in (
                "config.properties",
                "exchange-manager.properties",
                "jvm.config",
                "node.properties",
                "resource-groups.json",
                "resource-groups.properties",
            )
        ]
        out["trino"] = {
            "image": "trinodb/trino:481",
            "volumes": [*mounted, f"{REPO / 'observability' / 'trino-otel'}:/etc/trino/otel:ro"],
            "tmpfs": ["/data/provisa/exchange:uid=1000,gid=1000,mode=0755"],
            "environment": {
                "JAVA_TOOL_OPTIONS": "-Dotel.javaagent.enabled=false",
                "PROVISA_TRINO_SHARED_SECRET": uuid.uuid4().hex,
            },
            "ports": [f"127.0.0.1:{ports['trino']}:8080"],
            "healthcheck": _health("trino --execute 'SELECT 1'"),
        }
        out["zaychik"] = {
            # Built for this checkout: a zaychik:latest kept from an older one is refused.
            "image": ZAYCHIK_IMAGE,
            "build": {"context": str(REPO / "zaychik")},
            "environment": {
                "TF_TRINO_HOST": "trino",
                "TF_TRINO_PORT": "8080",
                "TF_TRINO_SSL": "false",
                "TF_FLIGHT_HOST": "0.0.0.0",
                "TF_FLIGHT_PORT": "8480",
                "TF_FLIGHT_SSL": "false",
                "TF_FLIGHT_AUTH_TYPE": "trino",
                "TF_FLIGHT_BATCH_SIZE": "10000",
                "TF_TRINO_ALLOWED_SERVERS": "",
            },
            "ports": [f"127.0.0.1:{ports['zaychik']}:8480"],
            "healthcheck": _health("timeout 2 bash -c '</dev/tcp/localhost/8480'"),
        }
        out["minio"] = {
            "image": "bitnamilegacy/minio:latest",
            "environment": {"MINIO_ROOT_USER": MINIO_LOGIN, "MINIO_ROOT_PASSWORD": MINIO_LOGIN},
            "entrypoint": ["sh", "-c"],
            "command": [
                f"mkdir -p /bitnami/minio/data/{OTEL_BUCKET} && "
                "exec minio server /bitnami/minio/data"
            ],
            "ports": [f"127.0.0.1:{ports['minio']}:9000"],
            "healthcheck": _health("mc ready local"),
        }
    for service in out.values():
        service["labels"] = {"com.provisa.bench": "direct-sources"}
        if cpuset is not None:
            service["cpuset"] = cpuset
    return {"services": out}


def provisa_config(
    perf: Mapping[str, Any], engine: str, targets: Sequence[Target], ports: Mapping[str, int]
) -> dict[str, Any]:
    """The perf demo's settings with one source a database and one table a target."""
    stock = cv.provisa_tlc_config(perf)
    model = next(t for t in stock["tables"] if t["table"] == tlc.TRIPS_TABLE)
    visible_to = model["columns"][0]["visible_to"]
    types = {c.name: c.provisa_type for c in tlc.TRIP_COLUMNS}
    tables: dict[str, dict[str, Any]] = {}
    for t in targets:
        tables[t.table] = {
            "source_id": f"bench-{t.database}",
            "domain_id": model["domain_id"],
            "schema": DATABASES[t.database].schema,
            "table": t.table,
            "description": "NYC TLC yellow-cab trips",
            "replicate": t.replicate,
            "columns": [
                {"name": c, "data_type": types[c], "visible_to": visible_to}
                | ({"is_primary_key": True} if c == tlc.TRIP_KEY else {})
                for c in COLUMNS
            ],
        } | ({"cache_ttl": REPLICA_TTL_S} if t.replicate == 0 else {})
    return {
        **{k: v for k, v in stock.items() if k not in ("sources", "tables", "relationships")},
        "federation_engine": engine,
        "sources": [
            {
                "id": f"bench-{name}",
                "type": name,
                "host": "127.0.0.1",
                "port": ports[name],
                **DATABASES[name].source,
            }
            for name in dict.fromkeys(t.database for t in targets)
        ],
        "tables": list(tables.values()),
        "relationships": [],
    }


def provisa_env(engine: str, ports: Mapping[str, int], probe: Path) -> dict[str, str]:
    """The server's environment: the engine, its store, and everything that observes a request
    off, as the published comparison's lean configuration has it."""
    login = f"provisa:provisa@127.0.0.1:{ports['postgresql']}"
    env = {
        "PROVISA_AUDIT_QUERY_LOG": "false",
        "OTEL_SDK_DISABLED": "true",
        "PYTHONPATH": os.pathsep.join(filter(None, [str(PROBE), os.environ.get("PYTHONPATH")])),
        "PROVISA_BENCH_DRIVER_PROBE": str(probe),
    }
    if engine == "pg":  # the replicas store is the engine's own database
        store = f"postgresql://{login}/{ENGINE_DATABASE}"
        return env | {"PROVISA_ENGINE_URL": store, "PROVISA_MATERIALIZE_URL": store}
    return env | {  # the replicas store is the platform's PostgreSQL, Trino's default
        "PROVISA_OTEL_S3_ENDPOINT": f"http://127.0.0.1:{ports['minio']}",
        "PROVISA_OTEL_S3_ACCESS_KEY": MINIO_LOGIN,
        "PROVISA_OTEL_S3_SECRET_KEY": MINIO_LOGIN,
        "PROVISA_ENGINE_OTEL_S3_ENDPOINT": "http://minio:9000",
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(ports["trino"]),
        "ZAYCHIK_HOST": "127.0.0.1",
        "ZAYCHIK_PORT": str(ports["zaychik"]),
        "PROVISA_ENGINE_CONTROL_PLANE_HOST": "postgresql",
        "PROVISA_ENGINE_CONTROL_PLANE_PORT": str(ports["postgresql"]),
    }


def read_body(target: Target, rows: int) -> dict[str, Any]:
    fields = " ".join(cv.camel(c) for c in COLUMNS)
    query = (
        f"query($n: Int!) {{ {target.field}(order_by: {{tripId: asc}}, limit: $n) {{ {fields} }} }}"
    )
    return {"query": query, "variables": {"n": rows}}


def wrong_rows(
    target: Target, status: int, body: bytes, want: Sequence[tuple[Any, ...]]
) -> str | None:
    """Why an answer is not ``want``, in its order; None when it is."""
    if status != 200:
        return f"HTTP {status}: {body[:500].decode(errors='replace')}"
    answer = json.loads(body)
    if answer.get("errors"):
        return f"GraphQL errors: {json.dumps(answer['errors'])[:500]}"
    got = [
        tuple(value(c, row[cv.camel(c)]) for c in COLUMNS) for row in answer["data"][target.field]
    ]
    if got != list(want):
        first = next((i for i, pair in enumerate(zip(got, want)) if pair[0] != pair[1]), None)
        return f"{len(got)} rows for {len(want)}, the first other at {first}"
    return None


# --------------------------------------------------------------------------------------------
# The probe in the server's workers
# --------------------------------------------------------------------------------------------


def ask(path: Path, do: str, **what: Any) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(300)
        s.connect(str(path))
        s.sendall(json.dumps({"do": do, **what}).encode())
        s.shutdown(socket.SHUT_WR)
        answer = json.loads(b"".join(iter(lambda: s.recv(1 << 16), b"")))
    if "failed" in answer:
        raise RuntimeError(f"the probe failed to {do} {what}:\n{answer['failed']}")
    return answer


def gil_samples(raw: str) -> int:
    """The samples of py-spy's raw output: with ``--gil``, those whose thread held the GIL.

    A stack ends its line with its count. A name py-spy read while the process changed it may hold
    lines of its own; those have no count."""
    return sum(int(count) for count in re.findall(r" (\d+)$", raw, re.MULTILINE))


def per_call(replayed: Mapping[str, Any], idle_cpus: float) -> dict[str, float]:
    """A replay's milliseconds a call: the CPU of every thread of the process (a driver may work
    on threads of its own) without what the process uses idle, the calling thread's alone, and
    the time the call took, a connection held."""
    calls = replayed["calls"]
    if calls == 0:
        raise ValueError("the replay made no call")
    return {
        "cpu_ms": (replayed["process_cpu_s"] - idle_cpus * replayed["wall_s"]) * 1000 / calls,
        "thread_cpu_ms": replayed["thread_cpu_s"] * 1000 / calls,
        "wall_ms": replayed["busy_s"] * 1000 / calls,
        "calls_per_s": calls / replayed["wall_s"],
    }


def budget_ms(rps: float = GOAL_RPS, cpus: int = GOAL_CPUS, headroom: float = HEADROOM) -> float:
    """The CPU a request may cost for ``rps`` on ``cpus`` with ``headroom`` of them kept free."""
    return cpus * 1000 * (1 - headroom) / rps


def verdict(driver_cpu_ms: float, adapter_ms: float = ADAPTER_MS) -> dict[str, Any]:
    """Whether a driver call leaves room under the goal for the compiled path around it."""
    together, most = driver_cpu_ms + adapter_ms, budget_ms()
    return {
        "driver_cpu_ms": driver_cpu_ms,
        "adapter_ms": adapter_ms,
        "together_ms": together,
        "budget_ms": most,
        "cpus_at_goal": GOAL_RPS * together / 1000 / (1 - HEADROOM),
        "fits": together <= most,
    }


def connections_needed(wall_ms: float, rps: float = GOAL_RPS, headroom: float = HEADROOM) -> float:
    """The connections ``rps`` calls a second hold on average (Little's law), over the share of a
    pool that is to be busy."""
    return rps * wall_ms / 1000 / (1 - headroom)


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out).resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        # A socket's path is short (104 bytes on macOS)
        self.probe = Path.home() / f".bdp{os.getpid()}"
        self.targets = [TARGETS[n] for n in args.target]
        self.databases = list(dict.fromkeys(["postgresql", *(t.database for t in self.targets)]))
        self.plan: cs.CpuPlan | None = None
        if args.pinned:
            self.plan = cs.cpu_plan(
                cs.physical_cores(cs.read_siblings()),
                args.database_cores,
                args.product_cores,
                args.harness_cores,
            )
            os.sched_setaffinity(0, self.plan.harness)
        self.workers = args.workers or (len(self.plan.product) if self.plan else 1)
        self.compose = ["docker", "compose", "-p", PROJECT, "-f", str(self.out / "compose.json")]
        self.ports: dict[str, int] = {}
        self.cgroup: cl.Cgroup | None = None
        self.server: Any = None
        self.result: dict[str, Any] = {
            "engine": args.engine,
            "pinned": args.pinned,
            "workers": self.workers,
            "targets": {},
        }

    # ---- up and down
    def __enter__(self) -> Run:
        from provisa.core.port_lease import lease_ports

        names = [*self.databases, *(TRINO_PARTS if self.args.engine == "trino" else ())]
        self.ports = dict(zip(names, lease_ports(len(names)), strict=True))
        cpuset = cs.cpuset_text(self.plan.postgresql) if self.plan else None
        stack = services(self.databases, self.args.engine, self.ports, cpuset)
        (self.out / "compose.json").write_text(json.dumps(stack, indent=1))
        self.probe.mkdir()
        try:
            subprocess.run([*self.compose, "up", "-d", "--build", "--wait"], check=True)
            rows = trips(Path(self.args.cache_dir).expanduser(), self.args.rows)
            self.want = rows[: max(self.args.sizes)]
            for database, table in dict.fromkeys((t.database, t.table) for t in self.targets):
                load(DATABASES[database], self.ports[database], table, rows)
            self._settle_databases()
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self.server is not None:
            (self.out / "server.stderr").write_text(self.server.dump_stderr_debug())
            self.server.stop_process()
        logs = subprocess.run(
            [*self.compose, "logs", "--no-color", "--tail", "300"], capture_output=True, text=True
        )
        (self.out / "compose.log").write_text(logs.stdout + logs.stderr)
        subprocess.run([*self.compose, "down", "-v", "--remove-orphans"], check=True)
        shutil.rmtree(self.probe)

    def _settle_databases(self) -> None:
        conn = connect(DATABASES["postgresql"], self.ports["postgresql"])
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE {ENGINE_DATABASE}")
                cur.execute("VACUUM ANALYZE")
        finally:
            conn.close()

    def _start(self) -> None:
        import yaml

        import local_proof as lp

        lp.control_plane_on_stack({"bench-postgresql": self.ports["postgresql"]})
        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        config = self.out / "provisa.yaml"
        config.write_text(
            yaml.safe_dump(provisa_config(perf, self.args.engine, self.targets, self.ports))
        )
        self.server = lp._proof_server_class()(  # noqa: SLF001
            f"benchdirect{os.getpid()}",
            engine=self.args.engine,
            control_plane="own",
            config=str(config),
            env=provisa_env(self.args.engine, self.ports, self.probe),
        )
        if self.workers > 1:  # as competitor_stack.py starts it (REQ-1900)
            self.server._extra_env.update(  # noqa: SLF001
                {
                    "UVICORN_WORKERS": str(self.workers),
                    "UVICORN_UDS": str(self.probe / "supervisor"),
                    "PROVISA_WORKERS": str(self.workers),
                    "PROVISA_HTTP_LISTEN": f"127.0.0.1:{self.server.http_port}",
                    "PROVISA_LAUNCH_ID": str(uuid.uuid4()),
                }
            )
        if self.plan:
            path = cl.make_cgroup(PROJECT, cl.parse_bytes("24g"), cs.cpuset_text(self.plan.product))
            self.cgroup = cl.Cgroup("provisa", path)
            self.server.launch_prefix = cl.join_cgroup(path)
        self.server.start(timeout=600)
        if self.workers > 1:
            cs.wait_workers(self.server.base_url, self.workers)
        if self.plan:
            self._check_placement(self.plan)
        self.url = self.server.base_url + cc.GRAPHQL_PATH["provisa"]

    @property
    def _pid(self) -> int:
        return self.server._proc.pid  # noqa: SLF001

    def _check_placement(self, plan: cs.CpuPlan) -> None:
        assert self.cgroup is not None
        wrong = {
            pid: cpus
            for pid, cpus in cs.cgroup_affinities(self.cgroup.path).items()
            if cpus != plan.product
        }
        if wrong:
            raise RuntimeError(f"Provisa's processes are not on the product's cores: {wrong}")

    def processes(self) -> list[Any]:
        import psutil

        root = psutil.Process(self._pid)
        return [root, *root.children(recursive=True)]

    def product_cpu(self) -> float:
        if self.cgroup is not None:
            return self.cgroup.read().cpu_s
        times = [p.cpu_times() for p in self.processes()]
        return sum(t.user + t.system for t in times)

    def database_cpu(self, *names: str) -> Callable[[], float]:
        groups = [cl.Cgroup(n, cl.container_cgroup(f"{PROJECT}-{n}-1")) for n in names if self.plan]
        return lambda: sum(g.read().cpu_s for g in groups)

    def probes(self) -> list[Path]:
        """The probes of the processes that answer requests."""
        paths = [self.probe / f"{p.pid}.sock" for p in self.processes()]
        serving = [p for p in paths if p.exists() and ask(p, "serves")["serves"]]
        if len(serving) != self.workers:
            raise RuntimeError(f"{len(serving)} of {self.workers} workers answer the probe")
        return serving

    # ---- one target
    def measure(self, binary: Path, target: Target) -> dict[str, Any]:
        sizes: dict[str, Any] = {}
        self.result["targets"][target.name] = sizes
        if target.keeps_connections:
            for p in self.probes():
                ask(p, "keep")
        for size in self.args.sizes:
            sizes[str(size)] = self._measure(binary, target, size)
            (self.out / "direct.json").write_text(json.dumps(self.result, indent=1))
        return sizes

    def _measure(self, binary: Path, target: Target, size: int) -> dict[str, Any]:
        body = read_body(target, size)
        headers = cc.headers_for("provisa") | dict(target.headers or {})
        expect = self._checked(target, body, headers, size)
        names = [target.database]
        if target.replicate == 0 and self.args.engine == "trino":
            names = ["postgresql", "trino", "zaychik"]
        cpu = {"product": self.product_cpu, "database": self.database_cpu(*names)}
        # Every worker has answered it often before a step counts: the connections of the widest
        # step reach all of them, whichever the kernel gives each to.
        loadgen.step(
            binary, self.url, body, headers, 16 * self.workers, expect, 0, self.args.warmup_s, cpu
        )
        row: dict[str, Any] = {"bytes": expect, "steps": []}
        for clients in self.args.clients:
            step = loadgen.step(
                binary, self.url, body, headers, clients, expect, 1.0, self.args.window_s, cpu
            )
            if step["errors"]:
                raise RuntimeError(f"{target.name} {size}: {step['error_samples']}")
            if self.plan:
                cpus = {
                    "product": len(self.plan.product),
                    "database": len(self.plan.postgresql),
                    "harness": len(self.plan.harness),
                }
                step["limited_by"] = loadgen.limits(step, cpus)
            row["steps"].append(step)
            say = {k: round(step[k], 3) for k in ("rps", "p50_ms", "p99_ms")}
            print(target.name, size, clients, say, step["cpu_ms_per_request"], flush=True)
        row["calls"] = self._calls(target, body, headers, size)
        return row

    def _checked(
        self, target: Target, body: Mapping[str, Any], headers: Mapping[str, str], size: int
    ) -> int:
        resp = httpx.post(self.url, json=dict(body), headers=dict(headers), timeout=600.0)
        why = wrong_rows(target, resp.status_code, resp.content, self.want[:size])
        if why is not None:
            raise RuntimeError(f"{target.name}, {size} rows: {why}")
        return len(resp.content)

    def _calls(
        self, target: Target, body: Mapping[str, Any], headers: Mapping[str, str], size: int
    ) -> dict[str, Any]:
        """The calls the read made below the product, each made again alone in its worker."""
        probes = self.probes()
        for p in probes:
            ask(p, "watch", table=target.table)
        try:
            self._checked(target, body, headers, size)
        finally:
            found = {p: ask(p, "found") for p in probes}
        out: dict[str, Any] = {}
        for path, kept in found.items():
            for key, statements in kept.items():
                if key == "freshness" and "engine" not in kept:
                    continue
                out[key] = self._replayed(path, key, size) | {"statement": statements}
                print(target.name, size, key, out[key]["one"], flush=True)
        return out

    def _replayed(self, path: Path, key: str, size: int) -> dict[str, Any]:
        seconds = self.args.replay_s
        idle = ask(path, "idle", seconds=2.0)
        idle_cpus = idle["cpu_s"] / idle["wall_s"]
        out: dict[str, Any] = {"idle_cpus": idle_cpus}
        for name, threads in (("one", 1), ("pool", self.args.pool_threads)):
            got = ask(path, "replay", key=key, seconds=seconds, threads=threads)
            if key != "freshness" and got["rows"] != got["calls"] * size:
                raise RuntimeError(f"{key}: {got['rows']} rows in {got['calls']} calls of {size}")
            out[name] = per_call(got, idle_cpus) | {"threads": threads, "calls": got["calls"]}
        if self.args.gil:
            out["gil"] = self._gil(path, key)
        return out

    def _gil(self, path: Path, key: str) -> dict[str, float]:
        """The time a call holds the GIL: the share of py-spy's samples that found it held, over
        the share it finds when one thread holds it all the time, times the time of a call."""
        seconds = self.args.replay_s
        whole = self._held(path, lambda: ask(path, "spin", seconds=seconds + 2))[0]
        held, got = self._held(
            path, lambda: ask(path, "replay", key=key, seconds=seconds + 2, threads=1)
        )
        return {
            "sampled_of_spin": whole,
            "sampled": held,
            "ms": held / whole * got["busy_s"] * 1000 / got["calls"],
        }

    def _held(self, path: Path, work: Callable[[], dict[str, Any]]) -> tuple[float, Any]:
        from concurrent.futures import ThreadPoolExecutor

        spy = shutil.which("py-spy")
        if spy is None:
            raise RuntimeError("--gil needs py-spy on the host")
        raw, seconds = self.probe / "gil.raw", max(1, round(self.args.replay_s))
        with ThreadPoolExecutor(1) as pool:
            working = pool.submit(work)
            time.sleep(1.0)  # past the replay's warm-up
            record = ["sudo", "-n", spy, "record", "--gil", "--nonblocking", "--format", "raw"]
            record += ["--rate", str(SPY_HERTZ), "--duration", str(seconds)]
            said = subprocess.run(
                [*record, "--pid", path.stem, "-o", str(raw)], capture_output=True, text=True
            )
            got = working.result()
        if said.returncode:
            raise RuntimeError(f"py-spy failed: {said.stdout}{said.stderr}")
        samples = gil_samples(raw.read_text()) if raw.exists() else 0
        subprocess.run(["sudo", "-n", "rm", "-f", str(raw)], check=True)
        return samples / (SPY_HERTZ * seconds), got


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------


def tables(results: Iterable[Mapping[str, Any]]) -> str:
    """The figures of every run, as Markdown: the reads under load, the calls alone, and what
    they say of the goal."""
    load_rows = [
        "| Read | Rows | Clients | Requests/s | p50 ms | p99 ms | CPU ms/request | "
        "Database CPU ms | At its limit |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    call_rows = [
        "| Read | Rows | Call | CPU ms | of it the calling thread | GIL held ms | wall ms | "
        "calls/s, one worker, 5 at once | with the adapter ms | CPUs at 3,000/s | fits | "
        "connections at 3,000/s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for result in results:
        for name, sizes in result["targets"].items():
            read = f"{name} ({result['engine']})" if name.startswith("replica") else name
            for size, row in sizes.items():
                for s in row["steps"]:
                    used = s["cpu_ms_per_request"]
                    load_rows.append(
                        f"| {read} | {size} | {s['connections']} | {s['rps']:,.0f} | "
                        f"{s['p50_ms']:.2f} | {s['p99_ms']:.2f} | {used['product']:.3f} | "
                        f"{used['database']:.3f} | {', '.join(s.get('limited_by', []))} |"
                    )
                for key, call in row["calls"].items():
                    one, said = call["one"], verdict(call["one"]["cpu_ms"])
                    gil = f"{call['gil']['ms']:.3f}" if "gil" in call else ""
                    goal = (
                        f"{said['together_ms']:.3f} | {said['cpus_at_goal']:.1f} | "
                        f"{'yes' if said['fits'] else 'no'} | "
                        f"{connections_needed(call['pool']['wall_ms']):.0f}"
                        if key != "freshness"
                        else " |  |  | "
                    )
                    call_rows.append(
                        f"| {read} | {size} | {key} | {one['cpu_ms']:.3f} | "
                        f"{one['thread_cpu_ms']:.3f} | {gil} | {one['wall_ms']:.3f} | "
                        f"{call['pool']['calls_per_s']:,.0f} | {goal} |"
                    )
    return "\n".join([*load_rows, "", *call_rows, ""])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--engine", required=True, choices=("pg", "trino"))
    parser.add_argument("--target", action="append", required=True, choices=tuple(TARGETS))
    parser.add_argument("--rows", type=int, default=100_000, help="trips loaded in each database")
    parser.add_argument("--sizes", type=int, nargs="+", default=[1, 100])
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 16])
    parser.add_argument("--window-s", type=float, default=8.0)
    parser.add_argument("--warmup-s", type=float, default=5.0)
    parser.add_argument("--replay-s", type=float, default=4.0)
    parser.add_argument("--pool-threads", type=int, default=10, help="a source pool's default size")
    parser.add_argument("--cache-dir", default="~/.cache/provisa-bench-tlc")
    parser.add_argument("--workers", type=int, help="default: one a product CPU, or 1 unpinned")
    parser.add_argument("--pinned", action="store_true")
    parser.add_argument("--gil", action="store_true", help="sample the GIL (py-spy, sudo)")
    parser.add_argument("--database-cores", type=int, default=3)
    parser.add_argument("--product-cores", type=int, default=2)
    parser.add_argument("--harness-cores", type=int, default=2)
    args = parser.parse_args(argv)
    with Run(args) as run:
        binary = loadgen.build(run.out)
        for target in run.targets:
            run.measure(binary, target)
    (run.out / "tables.md").write_text(tables([run.result]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
