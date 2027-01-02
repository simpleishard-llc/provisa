# Copyright (c) 2026 Kenneth Stott
# Canary: f7565423-9db7-4c1b-a64c-4ce78ed6f15c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2149: what one server holds levels off, whatever its callers send.

One server answers the same query over and over, the same query with other values, queries it has
not seen, and callers of one role after another, over HTTP (SQL and GraphQL) and over Bolt (Cypher),
of a PostgreSQL table and of one the DuckDB engine reads from its copy. At the start, the middle and
the end of each, and between, its memory is read and so is the size of everything it keeps between
requests (tests/served_memory_main.py). Each reading waits until the audit log has caught up and
every connection its batches are sent on has its send buffer at full size, so what the two readings
differ by is what the requests between them left."""

# Requirements: REQ-2149, REQ-2404

from __future__ import annotations

import http.client
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import psycopg
import pytest

from tests import source_login
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled
from tests.unit.test_bolt_answer import Client

pytestmark = [pytest.mark.integration, pytest.mark.local_platform, pytest.mark.leak]

_ROWS = 50
_ROLES = [f"reader_{n}" for n in range(12)]
#: The table of each engine, and the name Cypher has for it.
_TABLES = {"postgresql": ("parts", "Parts"), "duckdb": ("copies", "Copies")}
#: How many steps each case takes on each front: past what fills every store (served_memory_main).
_STEPS = {"same": 2000, "values": 1600, "roles": 4800, "texts": 600}
#: The quickest to ask takes more: 400 bytes kept of each step since the middle are past _GROWTH.
_MORE_STEPS = {("http", "postgresql", "roles"): 24_000}
#: How many times each step of a case asks: a text is kept once it has been asked again.
_TIMES = {"same": 1, "values": 1, "roles": 1, "texts": 3}
#: The case whose growth is told by the line of Python that holds it, too: each reading of that
#: walks every allocation.
_BY_LINE = ("texts",)
#: The most the server may hold more at the end of a case than at its middle: room for what is
#: made once, whenever it is. What is kept of each request is in the table, in bytes.
_GROWTH = {"python": 2 * 2**20, "native": 4 * 2**20}
#: At how many points of a case the server is read, its start and its end among them.
_READINGS = 5


def _table(name: str, **more: Any) -> dict[str, Any]:
    return {
        "source_id": "stock-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": ["org_admin", *_ROLES],
                "is_primary_key": column == "id",
            }
            for column, kind in {"id": "integer", "label": "varchar", "weight": "integer"}.items()
        ],
        **more,
    }


@pytest.fixture(scope="module")
def server():
    host, port = os.environ.get("PG_HOST", "localhost"), int(os.environ.get("PG_PORT", "5432"))
    database = "provisa_served_memory"
    sales = _config(host, port, database)["sources"][0]
    boot = WorkerBoot(
        1,
        pg_host=host,
        pg_port=port,
        app="tests.served_memory_main:app",
        database=database,
        extra_config={
            "federation_engine": "duckdb",
            "sources": [
                sales,
                {**sales, "id": "stock-pg", "gql_naming_convention": "hasura-default"},
            ],
            "tables": [_table("parts"), _table("copies", replicate=0, cache_ttl=36000)],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
                for role in _ROLES
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": table,
                    "role_id": role,
                    "filter": f"weight <> {number}",
                }
                for table, _ in _TABLES.values()
                for number, role in enumerate(_ROLES)
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_SOURCE_INDEXES_MINUTES": "1440",
            "PROVISA_LEAK_PROBE": "1",
            "PYTHONTRACEMALLOC": "1",
        },
    )
    boot.create_database()
    try:
        with psycopg.connect(
            boot.url.replace("postgresql+psycopg", "postgresql"), autocommit=True
        ) as conn:
            for table, _ in _TABLES.values():
                conn.execute(
                    f"CREATE TABLE public.{table} (id integer PRIMARY KEY, label text, "
                    "weight integer)".encode()
                )
                conn.execute(
                    f"INSERT INTO public.{table} SELECT n, 'part ' || n, n "
                    f"FROM generate_series(1, {_ROWS}) n".encode()
                )
            for statement in source_login.grant_statements("public"):
                conn.execute(statement)
        boot.start()
        boot.wait_all_ready(timeout=900)
        kept_reads_settled(boot, timeout=600)
        _read(boot, 0, grown=True, lines=True)  # what a reading keeps for the next is there now
        yield boot
    finally:
        boot.cleanup()
        boot.drop_database()


class _Http:
    """SQL and GraphQL in turn, on one connection."""

    def __init__(self, boot: WorkerBoot, table: str) -> None:
        self._conn = http.client.HTTPConnection("127.0.0.1", boot.ports["http"], timeout=120)
        self._table = table

    def _ask(self, path: str, body: dict[str, Any], role: str) -> None:
        sent = {"Content-Type": "application/json", "X-Provisa-Role": role}
        self._conn.request("POST", path, json.dumps(body), sent)
        answer = self._conn.getresponse()
        said = answer.read()
        assert answer.status == 200 and b'"errors"' not in said, (body, answer.status, said[:2000])

    def ask(self, name: str, value: int, role: str) -> None:
        sql = f"SELECT id AS {name}, label FROM sales.{self._table} WHERE id <> {value}"
        self._ask("/data/sql", {"sql": sql}, role)
        graphql = f"{{ {self._table}(where: {{id: {{_neq: {value}}}}}) {{ {name}: id label }} }}"
        self._ask("/data/graphql", {"query": graphql}, role)

    def close(self) -> None:
        self._conn.close()


class _Bolt:
    """Cypher, a session of each role's own."""

    def __init__(self, boot: WorkerBoot, label: str) -> None:
        self._boot = boot
        self._label = label
        self._held: tuple[str, Client] | None = None

    def ask(self, name: str, value: int, role: str) -> None:
        if self._held is None or self._held[0] != role:
            self.close()
            self._held = (role, Client(self._boot, role, (5, 4)))
        query = f"MATCH (p:{self._label}) WHERE p.id <> $v RETURN p.id AS {name}, p.label AS label"
        told, records = self._held[1].asked(query, v=value)
        assert isinstance(told, dict) and records, told

    def close(self) -> None:
        if self._held is not None:
            self._held[1].__exit__(None, None, None)
            self._held = None


#: What the request numbered ``n`` of each case asks: a name its text holds, a value, a role.
_CASES: dict[str, Callable[[int], tuple[str, int, str]]] = {
    "same": lambda n: ("named", 1, "org_admin"),
    "values": lambda n: ("named", n, "org_admin"),
    "roles": lambda n: ("named", 1, _ROLES[n % len(_ROLES)]),
    "texts": lambda n: (f"named_{n}", 1, "org_admin"),
}


class _Reading(NamedTuple):
    at: int
    resident: int
    python: int
    #: The C allocator's, less tracemalloc's own tables.
    native: int
    tracer: int
    served: int
    engine: int
    stores: dict[str, list[int | None]]
    caches: dict[str, list[int | None]]
    grown: list[dict[str, Any]]
    lines: list[list[Any]]


def _get(boot: WorkerBoot, path: str) -> Any:
    conn = http.client.HTTPConnection("127.0.0.1", boot.ports["http"], timeout=600)
    try:
        conn.request("GET", path)
        answer = conn.getresponse()
        said = answer.read()
        assert answer.status == 200, (path, answer.status, said[:4000])
        return json.loads(said)
    finally:
        conn.close()


def _read(boot: WorkerBoot, at: int, *, grown: bool = False, lines: bool = False) -> _Reading:
    asked = f"grown={str(grown).lower()}&lines={str(lines).lower()}"
    told = _get(boot, f"/test/memory?{asked}")
    state = _get(boot, "/test/state")
    return _Reading(
        at,
        told["resident"],
        told["traced"],
        told["native"] - told["tracer"],
        told["tracer"],
        state["served"],
        state["duckdb_prepared"],
        told["stores"],
        told["caches"],
        told["grown"],
        told["lines"],
    )


def _mib(size: int) -> str:
    return f"{size / 2**20:.1f}"


def _said(name: str, readings: list[_Reading], took: float, why: str) -> str:
    """One case's lines: its memory at each reading, and every store whose size changed."""
    first, last = readings[0], readings[-1]
    lines = [
        f"## {name}: {last.at} steps, {took:.0f} s, {last.served - first.served} answered by the "
        f"adapter, {last.engine - first.engine} run by the DuckDB engine; last not kept: {why}"
    ]
    middle = readings[_READINGS // 2]
    for what in ("resident", "python", "native", "tracer"):
        each = (getattr(last, what) - getattr(middle, what)) / (last.at - middle.at)
        sizes = " ".join(f"{_mib(getattr(r, what)):>8}" for r in readings)
        lines.append(f"  {what:<9}{sizes}  {each:+.0f} bytes a step since the middle")
    for kind in ("stores", "caches"):
        for store, (size, limit) in getattr(last, kind).items():
            sizes = [getattr(r, kind).get(store, [0])[0] for r in readings]
            if len(set(sizes)) > 1:
                lines.append(f"  {kind[:-1]} {store}: {sizes} of {limit}")
    lines += [f"  grew since the middle {g}" for g in last.grown]
    lines += [f"  line since the middle +{n} {at}" for at, n in last.lines]
    return "\n".join(lines)


def _run(boot: WorkerBoot, front: str, engine: str, case: str) -> tuple[list[_Reading], str]:
    table, label = _TABLES[engine]
    asks = _CASES[case]
    client = _Http(boot, table) if front == "http" else _Bolt(boot, label)
    steps = _MORE_STEPS.get((front, engine, case), _STEPS[case])
    # Names of this cell's own: a text one cell sent is not new to the next.
    begun = time.monotonic()
    try:
        for n in range(20):
            client.ask(*asks(n if case != "texts" else steps + n))
        readings = [_read(boot, 0)]
        for part in range(1, _READINGS):
            for n in range(steps * (part - 1) // (_READINGS - 1), steps * part // (_READINGS - 1)):
                for _ in range(_TIMES[case]):
                    client.ask(*asks(n))
            at = steps * part // (_READINGS - 1)
            compared = part in (_READINGS // 2, _READINGS - 1)
            readings.append(_read(boot, at, grown=compared, lines=compared and case in _BY_LINE))
    finally:
        client.close()
    why = _get(boot, "/test/state")["why"]
    return readings, _said(f"{front} {engine} {case}", readings, time.monotonic() - begun, why)


def _tell(capsys: pytest.CaptureFixture[str], said: str) -> None:
    """In the log of a run that passes too, and beside the server's own where a lane keeps it."""
    with capsys.disabled():
        print("\n" + said, flush=True)
    if kept := os.environ.get("PROVISA_TEST_SERVER_LOG_DIR"):
        Path(kept).mkdir(parents=True, exist_ok=True)
        with (Path(kept) / "served-query-memory.txt").open("a") as out:
            out.write(said + "\n")


def _wrong(engine: str, case: str, readings: list[_Reading]) -> list[str]:
    """What of one case's readings is not as it should be."""
    first, middle, last = readings[0], readings[_READINGS // 2], readings[-1]
    wrong = []
    # Texts never seen are never answered from what is kept: the engine named runs them.
    if case == "texts" and (last.engine > first.engine) != (engine == "duckdb"):
        wrong.append("not read by the engine it names")
    for what, most in _GROWTH.items():
        if (more := getattr(last, what) - getattr(middle, what)) > most:
            wrong.append(f"{more} more {what} bytes than at the middle")
    if not last.caches:
        wrong.append("no function cache was read")
    before = {**middle.stores, **middle.caches}
    for store, (size, limit) in {**last.stores, **last.caches}.items():
        assert size is not None
        if limit is not None and size > limit:
            wrong.append(f"{store} holds {size} of {limit}")
        # One with no limit holds what the product's own code names, not what was asked.
        had = before.get(store, [0, None])[0] or 0
        if limit is None and size - had > (last.at - middle.at) // 2:
            wrong.append(f"{store}, of no limit, went from {had} to {size}")
    return wrong


@pytest.mark.parametrize("case", list(_CASES))
def test_what_the_server_holds_levels_off(server, capsys, case):
    wrong = []
    for engine in _TABLES:
        for front in ("http", "bolt"):
            readings, said = _run(server, front, engine, case)
            _tell(capsys, said)
            wrong += [f"{front} {engine}: {what}" for what in _wrong(engine, case, readings)]
    held = {**readings[-1].stores, **readings[-1].caches}
    _tell(capsys, f"## kept after {case}: " + json.dumps(held))
    assert not wrong, "\n".join(wrong)
