# Copyright (c) 2026 Kenneth Stott
# Canary: 77b11b91-cb47-41f3-818b-d45feb26320a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a GraphQL read kept for the compiled HTTP adapter is answered as Python answers it.

A server of its own (a PostgreSQL source and control plane on the session's embedded server) is sent
each request both ways. A request that carries a ``baggage`` header is always Python's and is
answered as one without it, so the two answers, and the records they leave, are compared whole."""

from __future__ import annotations

import json
import re
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

import bcrypt
import psutil
import psycopg
import pytest
import sqlalchemy as sa

from provisa.encryption.service import NullEncryption
from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled

_PYTHONS = {"baggage": "a=b"}


_TRIPS_TABLE = """
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, dropped_off timestamp, day date,
    fare numeric(10, 2), distance double precision, shared boolean, zone text);
INSERT INTO public.trips VALUES
    (1, 9007199254740993, '2024-01-01 00:57:55+02', '2024-01-01 01:17:43.5', '2024-01-01', 17.70, 1.72, false, 'Ün"it\\'),
    (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (3, -5, '1999-12-31 23:59:59.123456Z', '1999-12-31', '1999-12-31', -0.50, 1e-7, true, '')
"""
#: Each column of it with the type the model gives it.
_TRIPS_COLUMNS = {
    "id": "integer",
    "meter": "bigint",
    "picked_up": "timestamp with time zone",
    "dropped_off": "timestamp",
    "day": "date",
    "fare": "decimal(10,2)",
    "distance": "double",
    "shared": "boolean",
    "zone": "varchar",
}
#: A column of each type whose values GraphQL has no type for, and is given as text or as JSON.
_PARCELS_TABLE = """
CREATE TABLE public.parcels (
    id integer PRIMARY KEY, code uuid, seal bytea, tags jsonb, held interval, due time,
    weight numeric(30, 12), worth numeric(25, 0));
INSERT INTO public.parcels VALUES
    (1, '00000000-0000-0000-0000-000000000007', '\\x00ff', '{"a": [1, "x"]}', '1 day 02:00:00', '08:30', 123456789012345678.000000000001, 1234567890123456789012345),
    (2, 'ffffffff-ffff-ffff-ffff-ffffffffffff', '\\x61', '{"b": 2}', '3 days', '17:45:30.5', 123456789012345678.000000000002, 9223372036854775808),
    (3, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (4, NULL, NULL, '{"b": null}', NULL, NULL, NULL, NULL)
"""
_PARCELS_COLUMNS = {
    "id": "integer",
    "code": "uuid",
    "seal": "varbinary",
    "tags": "jsonb",
    "held": "interval",
    "due": "time",
    "weight": "decimal(30,12)",
    "worth": "decimal(25,0)",
}


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    """The session's server, with the login the sources sign in as."""
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        for statement in source_login.create_statements("provisa"):
            conn.execute(statement)
        yield embedded_postgres
        conn.execute(f"DROP OWNED BY {source_login.USER}".encode())
        conn.execute(f"DROP ROLE {source_login.USER}".encode())


@contextmanager
def _launched(
    postgres: Any,
    database: str,
    env: dict[str, str] | None = None,
    setup: str = _TRIPS_TABLE,
    columns: tuple[dict[str, Any], ...] = (),
    tables: tuple[dict[str, Any], ...] = (),
    workers: int = 1,
    app: str = "tests.kept_reads_main:app",
    **more: Any,
) -> Iterator[WorkerBoot]:
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    orders = config["tables"][0]
    orders["columns"][0]["is_primary_key"] = True
    orders["columns"][1]["visible_to"] = ["org_admin", "analyst", "masked"]
    orders["columns"][1]["masks"] = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": "***"}},
    ]
    orders["columns"][0]["visible_to"] = ["org_admin", "analyst", "masked", "reader"]
    distance_masks = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": None}},
    ]
    trips = {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "trips",
        "columns": [
            {
                "name": name,
                "data_type": data_type,
                "visible_to": ["org_admin", "analyst", "masked"],
                "is_primary_key": name == "id",
                **({"masks": distance_masks} if name == "distance" else {}),
            }
            for name, data_type in _TRIPS_COLUMNS.items()
        ]
        + [{**column, "visible_to": ["org_admin", "analyst", "masked"]} for column in columns],
    }
    boot = WorkerBoot(
        workers,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        app=app,
        database=database,
        extra_config={
            "sources": [sales, fares],
            "tables": [orders, trips, *tables],
            "roles": [
                {
                    "id": "masked",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                },
                # Reads, and is shown no statement (REQ-2155): it has no query_development.
                {
                    "id": "reader",
                    "description": "Test role.",
                    "capabilities": ["write"],
                    "domain_access": ["*"],
                },
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "masked",
                    "filter": "id < 2",
                },
                {
                    "description": "Test rule.",
                    "table_id": "trips",
                    "role_id": "masked",
                    "filter": "id <> 3",
                },
            ],
            **more,
        },
        env={"PROVISA_REDIRECT_ENABLED": "false", **(env or {})},
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(setup)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()
        boot.drop_database()


@pytest.fixture(scope="module")
def server(postgres):
    alike = {
        "id": "trips-alike",
        "source_table_id": "trips",
        "target_table_id": "trips",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "one-to-many",
        "graphql_alias": "alike",
    }
    parcels_alike = {
        **alike,
        "id": "parcels-alike",
        "source_table_id": "parcels",
        "target_table_id": "parcels",
    }
    parcels = {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "parcels",
        "columns": [
            {"name": n, "data_type": t, "visible_to": ["analyst"], "is_primary_key": n == "id"}
            for n, t in _PARCELS_COLUMNS.items()
        ],
    }
    with _launched(
        postgres,
        "provisa_kept_reads",
        setup=_TRIPS_TABLE + ";" + _PARCELS_TABLE,
        tables=(parcels,),
        relationships=[alike, parcels_alike],
    ) as boot:
        yield boot


class Answer(NamedTuple):
    status: int
    headers: list[tuple[str, str]]
    body: bytes


#: A request's phase timings in its document (REQ-2441): measured on every request, so two answers
#: of one read differ in them alone. ``_send`` writes each value as 0 unless asked for them.
_TIMINGS = re.compile(
    rb'"timings":\{"prep_ms":[0-9.]+,"query_ms":[0-9.]+,"audit_ms":[0-9.]+,"stats_ms":[0-9.]+\}'
)
_UNTIMED = b'"timings":{"prep_ms":0,"query_ms":0,"audit_ms":0,"stats_ms":0}'
#: The extensions of an answer that carries nothing but its timings, as ``_send`` gives them.
UNTIMED = {"timings": {"prep_ms": 0, "query_ms": 0, "audit_ms": 0, "stats_ms": 0}}


def _untimed(fields: list[tuple[str, str]], body: bytes) -> tuple[list[tuple[str, str]], bytes]:
    """``body`` with its timings' values written as 0, and a length that says so."""
    body, found = _TIMINGS.subn(_UNTIMED, body)
    if not found:
        return fields, body
    return [(k, str(len(body)) if k == "content-length" else v) for k, v in fields], body


def _connect(boot: WorkerBoot) -> socket.socket:
    return socket.create_connection(("127.0.0.1", boot.ports["http"]), timeout=60)


def _send(
    sock: socket.socket,
    method: str,
    path: str,
    body: bytes,
    headers: dict[str, str],
    *,
    timed: bool = False,
) -> Answer:
    """One request on a connection kept alive, and its answer as it was sent, unchunked; with its
    timings' values written as 0 unless ``timed``."""
    head = {"Host": "127.0.0.1", "Content-Type": "application/json", **headers}
    lines = "".join(f"{k}: {v}\r\n" for k, v in head.items())
    sock.sendall(
        f"{method} {path} HTTP/1.1\r\n{lines}Content-Length: {len(body)}\r\n\r\n".encode() + body
    )
    got = b""
    while b"\r\n\r\n" not in got:
        got += _more(sock, got)
    top, _, rest = got.partition(b"\r\n\r\n")
    first, *named = top.decode("latin-1").split("\r\n")
    fields = [(k.lower(), v.strip()) for k, _, v in (line.partition(":") for line in named)]
    if ("transfer-encoding", "chunked") in fields:
        while not rest.endswith(b"0\r\n\r\n"):
            rest += _more(sock, rest)
        answer = b""
        while rest:
            size, _, rest = rest.partition(b"\r\n")
            answer += rest[: int(size, 16)]
            rest = rest[int(size, 16) + 2 :]
    else:
        length = int(dict(fields)["content-length"])
        while len(rest) < length:
            rest += _more(sock, rest)
        answer = rest
    assert re.fullmatch(r"\w{3}, \d\d \w{3} \d{4} \d\d:\d\d:\d\d GMT", dict(fields)["date"])
    fields = [f for f in fields if f[0] != "date"]
    if not timed:
        fields, answer = _untimed(fields, answer)
    return Answer(int(first.split()[1]), fields, answer)


def _more(sock: socket.socket, got: bytes) -> bytes:
    data = sock.recv(1 << 20)
    assert data, got
    return data


def _ask(
    boot: WorkerBoot,
    query: str,
    variables: dict[str, Any] | None = None,
    *,
    role: str = "analyst",
    timed: bool = False,
    **headers: str,
) -> Answer:
    body: dict[str, Any] = {"query": query}
    if variables is not None:
        body["variables"] = variables
    sent = {"X-Provisa-Role": role, **headers}
    with _connect(boot) as sock:
        return _send(sock, "POST", "/data/graphql", json.dumps(body).encode(), sent, timed=timed)


def _state(boot: WorkerBoot) -> dict[str, int]:
    with _connect(boot) as sock:
        return json.loads(_send(sock, "GET", "/test/state", b"", {}).body)


def _set(boot: WorkerBoot, **values: Any) -> None:
    sent = {key.replace("__", "."): value for key, value in values.items()}
    with _connect(boot) as sock:
        assert _send(sock, "PUT", "/test/setting", json.dumps(sent).encode(), {}).status == 200


def _query_log(boot: WorkerBoot, on: bool) -> None:
    _set(boot, audit__query_log=on)


def _read_text(row: dict[str, Any]) -> dict[str, Any]:
    """``row`` with its statement's text in place of the stored form of it. The server sets no
    ``encryption.provider``, so it stores the text with the passthrough service (REQ-684)."""
    stored = row.pop("query_text_enc")
    row["query_text"] = NullEncryption().decrypt(bytes(stored)).decode("utf-8")
    return row


class Records:
    """The audit rows written since the last look."""

    #: What differs between two runs of one request. The text is compared as it was written:
    #: ``query_text_enc`` is read back as ``query_text``. How many bytes its answer had is a run's
    #: own too (its timings' digits), whether it has any is not: :meth:`compared`.
    _ITS_OWN = ("id", "duration_ms", "executed_at", "created_at", "logged_at")

    def __init__(self, boot: WorkerBoot) -> None:
        assert boot.workers == 1, "each worker writes its own records, and one is asked for them"
        self._boot = boot
        # No pool: each look's connection closes at its end, so none outlives the launch's
        # database (dropped WITH (FORCE)) as a socket left open in the test process.
        self._engine = sa.create_engine(boot.url, poolclass=sa.pool.NullPool)
        with self._engine.connect() as conn:
            self._table = conn.execute(
                sa.text(
                    "SELECT quote_ident(table_schema) || '.query_audit_log' "
                    "FROM information_schema.tables "
                    "WHERE table_name = 'query_audit_log' AND table_schema LIKE 'org%' LIMIT 1"
                )
            ).scalar_one()
        self._seen = 0
        self.settled()

    def _new(self) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(f"SELECT * FROM {self._table} WHERE id > :seen ORDER BY id"),
                {"seen": self._seen},
            )
            return [dict(r._mapping) for r in rows]

    def take(self, count: int) -> list[dict[str, Any]]:
        """The next ``count`` rows (the writer inserts in batches), without what is a run's own."""
        deadline = time.monotonic() + 30
        while len(rows := self._new()) < count:
            assert time.monotonic() < deadline, rows
            time.sleep(0.05)
        assert len(rows) == count, rows
        self._seen = rows[-1]["id"]
        return [_read_text(self.compared(r)) for r in rows]

    @classmethod
    def compared(cls, row: dict[str, Any]) -> dict[str, Any]:
        """``row`` without what is a run's own, and whether it has the bytes of an answer
        (REQ-1174) in place of how many."""
        told = {k: v for k, v in row.items() if k not in cls._ITS_OWN}
        return {**told, "bytes_sent": told["bytes_sent"] is not None}

    def settled(self) -> None:
        """Everything written by now is seen."""
        rows = self.rest()
        self._seen = rows[-1]["id"] if rows else self._seen

    def rest(self) -> list[dict[str, Any]]:
        """The rows not yet taken, once the writer has written those of every request answered. One
        whose client left is recorded when the server sees it gone: ``take`` waits for its rows."""
        with _connect(self._boot) as sock:
            said = json.loads(_send(sock, "GET", "/test/recorded", b"", {}).body)
        assert said["written"], said
        return self._new()


def made_hot(boot: WorkerBoot, records: Records, sql: str, tables: set[str]) -> None:
    """Ask ``sql``, a join of sources the engine runs for ``/data/sql``, until it is answered from
    the rows of ``tables`` held in memory (REQ-236): they are loaded in the background."""
    body, sent = json.dumps({"sql": sql}).encode(), {"X-Provisa-Role": "analyst"}
    deadline = time.monotonic() + 30
    while True:
        records.settled()
        with _connect(boot) as sock:
            answer = _send(sock, "POST", "/data/sql", body, sent)
        assert answer.status == 200, answer
        read = records.rest()[-1]["data_age"] or {}
        named = {r["table"] for r in read.get("in_memory", [])}
        if named == tables:
            records.settled()
            return
        assert time.monotonic() < deadline, named
        time.sleep(0.2)


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


READS: dict[str, tuple[str, dict[str, Any] | None, int]] = {
    "rows": ("{ s__orders(order_by: {id: asc}) { id region } }", None, 1),
    "limited by a variable": (
        "query($n: Int!) { s__orders(order_by: {id: asc}, limit: $n) { id region } }",
        {"n": 1},
        1,
    ),
    "aliased": ("{ mine: s__orders(order_by: {id: asc}) { key: id } }", None, 1),
    "two roots": (
        "{ a: s__orders(order_by: {id: asc}) { id } b: s__orders(order_by: {id: desc}) { region } }",
        None,
        2,
    ),
    "a bound number": (
        "query($id: Int) { s__orders(where: {id: {eq: $id}}) { id region } }",
        {"id": 1},
        1,
    ),
    "bound text": (
        "query($z: String) { trips(where: {zone: {_neq: $z}}) { id zone } }",
        {"z": ""},
        1,
    ),
    "no row": ("{ s__orders(where: {id: {eq: 99}}) { id } }", None, 1),
    "every kind of value": (
        f"{{ trips(order_by: {{id: asc}}) {{ {' '.join(_TRIPS_COLUMNS)} }} }}",
        None,
        1,
    ),
    "one row by its key": (
        "query($id: Int!) { trips_by_pk(id: $id) { id fare picked_up } }",
        {"id": 1},
        1,
    ),
    "no row by its key": ("{ trips_by_pk(id: 99) { id } }", None, 1),
    "bound as Hasura names it": (
        "query($id: Int!) { trips(where: {id: {_gt: $id}}, order_by: {id: asc}) { id zone } }",
        {"id": 1},
        1,
    ),
    "an aggregate": ("{ s__ordersAggregate { aggregate { count max { id } } } }", None, 1),
}


def _kept(boot: WorkerBoot, *asked: Any, **how: Any) -> Answer:
    """The adapter's answer to a request, once Python has answered one like it."""
    before = _state(boot)["served"]
    for _ in range(3):
        _ask(boot, *asked, **how)
        answer = _ask(boot, *asked, **how)
        if _state(boot)["served"] > before:
            return answer
    raise AssertionError(f"no read was kept: {_state(boot)}, {answer}")


def _stays_kept(boot: WorkerBoot, *asked: Any, for_s: float = 2, **how: Any) -> None:
    """Ask until the adapter has answered without a break for ``for_s``, by default longer than the
    server takes to see a write: a first sign-in's own (the person's profile) ends what was kept
    before it."""
    since, deadline = None, time.monotonic() + 30 + for_s
    while since is None or time.monotonic() - since < for_s:
        served = _state(boot)["served"]
        _ask(boot, *asked, **how)
        if _state(boot)["served"] == served:
            since = None
        elif since is None:
            since = time.monotonic()
        assert time.monotonic() < deadline, _state(boot)
        time.sleep(0.05)


@pytest.mark.parametrize("headers", [{}, _PYTHONS], ids=["kept", "python"])
def test_an_answered_requests_records_are_there_without_a_fixed_wait(server, records, headers):
    """Each look at the log waits for the writer and no longer: at 1.5 s a look, the tests that look
    took over half of a unit shard's last nine minutes."""
    query, variables, fields = READS["rows"]
    _query_log(server, True)
    _kept(server, query, variables)
    records.settled()
    start, looks = time.monotonic(), 10
    for _ in range(looks):
        assert _ask(server, query, variables, **headers).status == 200
        assert len(records.rest()) == fields + 1
        records.settled()
    assert time.monotonic() - start < looks


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(server, records, name, logged, role):
    query, variables, fields = READS[name]
    _query_log(server, logged)
    pythons = _ask(server, query, variables, role=role, **_PYTHONS)
    assert pythons.status == 200, pythons
    assert "errors" not in json.loads(pythons.body), pythons
    _kept(server, query, variables, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, query, variables, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(fields + 1)
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert kept == records.take(fields + 1)
    else:
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert records.rest() == []


@pytest.mark.parametrize("name", ["rows", "two roots", "no row"])
@pytest.mark.parametrize("headers", [{}, _PYTHONS], ids=["kept", "python"])
def test_a_requests_record_has_the_bytes_of_its_answer(server, records, name, headers):
    """REQ-1174: the request's own record has the bytes of the body its caller was sent, and its
    fields' have none, so the request counts once, whichever route answered."""
    query, variables, fields = READS[name]
    _query_log(server, True)
    _kept(server, query, variables)
    records.settled()
    served = _state(server)["served"]
    answer = _ask(server, query, variables, timed=True, **headers)
    assert _state(server)["served"] == served + (not headers)
    written = records.rest()
    records.settled()
    assert len(written) == fields + 1
    assert [row["bytes_sent"] for row in written if row["bytes_sent"] is not None] == [
        len(answer.body)
    ]


def test_a_page_of_another_origin_reads_the_answer(server):
    query, *_ = READS["rows"]
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    pythons = _ask(server, query, **origin, **_PYTHONS)
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _kept(server, query, **origin) == pythons


_PHASES = ("prep_ms", "query_ms", "audit_ms", "stats_ms")


def _timings(server: WorkerBoot, *asked: Any, **how: Any) -> dict[str, float]:
    """The server's own time for a request in its four phases (REQ-2441), as its answer carries
    them: each a time, all of them within the request's round trip, its rows' read among them."""
    begun = time.perf_counter()
    answer = _ask(server, *asked, timed=True, **how)
    took_ms = (time.perf_counter() - begun) * 1000
    assert answer.status == 200, answer
    document = json.loads(answer.body)
    assert "errors" not in document, document
    timings = document["extensions"]["timings"]
    assert tuple(timings) == _PHASES, timings
    assert all(isinstance(ms, int | float) and ms >= 0 for ms in timings.values()), timings
    assert sum(timings.values()) <= took_ms, (timings, took_ms)
    assert timings["prep_ms"] > 0 and timings["query_ms"] > 0, timings
    return timings


@pytest.mark.parametrize("name", ["rows", "two roots", "one row by its key", "an aggregate"])
def test_each_phase_of_a_requests_time_is_returned_on_both_routes(server, name):
    """REQ-2441: Python's answer and the adapter's each carry the request's prep, query, audit and
    stats times, Query Stats on or off."""
    query, variables, _ = READS[name]
    _timings(server, query, variables, role="masked", **_PYTHONS)
    _kept(server, query, variables, role="masked")
    served = _state(server)["served"]
    _timings(server, query, variables, role="masked")
    assert _state(server)["served"] == served + 1
    # Query Stats on is no other path: the adapter answers it too, and times its stats.
    _timings(server, query, variables, role="masked", **_STATS)
    assert _state(server)["served"] == served + 2
    pythons = _timings(server, query, variables, role="masked", **_STATS, **_PYTHONS)
    assert pythons["stats_ms"] > 0, pythons
    assert _state(server)["served"] == served + 2


#: Asks for the query stats (Query Stats on).
_STATS = {"X-Provisa-Stats": "true"}


def _with_stats(boot: WorkerBoot, *asked: Any, **how: Any) -> tuple[Any, dict[str, Any]]:
    """The answer to a request with Query Stats on, without its stats, and those stats: each time
    in them checked, and left out as a run's own."""
    begun = time.perf_counter()
    answer = _ask(boot, *asked, **how, **_STATS)
    took_ms = (time.perf_counter() - begun) * 1000
    assert answer.status == 200, answer
    document = json.loads(answer.body)
    assert list(document["extensions"])[-2:] == ["provisa_stats", "timings"], document
    stats = document["extensions"].pop("provisa_stats")
    for held in (stats, *stats["sources"]):
        name = "total_elapsed_ms" if held is stats else "elapsed_ms"
        assert 0 <= held[name] <= took_ms + 0.1, (stats, took_ms)
        held[name] = None
    stats["sources"].sort(key=json.dumps)  # Python names a field's sources in no order
    if "mermaid" in stats:
        stats["mermaid"], times = re.subn(r"\d+ms", "0ms", stats["mermaid"])
        assert times, stats
    return (answer.headers, document), stats


#: Reads of a relationship, and of a value beside a list.
_NESTED = {
    "a nested list": (
        "{ trips(order_by: {id: asc}) { id alike(where: {id: {_gt: 1}}) { id zone } } }",
        None,
        1,
    ),
    "an aggregate beside a list": (
        "{ s__orders(order_by: {id: asc}) { id } s__ordersAggregate { aggregate { count } } }",
        None,
        2,
    ),
}


@pytest.mark.parametrize("name", [*READS, *_NESTED])
@pytest.mark.parametrize("role", ["analyst", "masked"])
@pytest.mark.parametrize("first", [{}, _STATS], ids=["kept without stats", "kept with stats"])
def test_a_kept_read_is_the_adapters_with_query_stats_on(server, name, role, first):
    """REQ-2441 (amended 2026-12-22): Query Stats takes no read off the adapter, and its stats
    are those Python gives of the same read."""
    query, variables, fields = {**READS, **_NESTED}[name]
    pythons = _with_stats(server, query, variables, role=role, **_PYTHONS)
    assert len(pythons[1]["sources"]) == fields, pythons
    assert all(source["physical_sql"] for source in pythons[1]["sources"]), pythons
    _kept(server, query, variables, role=role, **first)
    kept, served = _state(server)["kept"], _state(server)["served"]
    assert _with_stats(server, query, variables, role=role) == pythons
    # One read is kept for both: asked for without its stats it has none.
    plain = _ask(server, query, variables, role=role)
    assert b"provisa_stats" not in plain.body
    assert plain == _ask(server, query, variables, role=role, **{"X-Provisa-Stats": "false"})
    after = _state(server)
    assert (after["kept"], after["served"]) == (kept, served + 3)


def test_the_stats_of_a_bound_read_count_the_rows_it_answered(server):
    query = "query($id: Int) { s__orders(where: {id: {gte: $id}}, order_by: {id: asc}) { id } }"
    _kept(server, query, {"id": 1})
    served = _state(server)["served"]
    for value, rows in ((1, 2), (2, 1), (7, 0)):
        _, stats = _with_stats(server, query, {"id": value})
        assert [source["rows"] for source in stats["sources"]] == [rows]
        assert f"\\n{rows} rows" in stats["mermaid"]
    assert _state(server)["served"] == served + 3


def test_query_stats_are_refused_a_role_that_may_not_be_shown_statements(server):
    """REQ-2155: the kept read is the role's, its statement's text is not."""
    query = "{ s__orders(order_by: {id: asc}) { id } }"
    pythons = _ask(server, query, role="reader", **_STATS, **_PYTHONS)
    assert pythons.status == 403, pythons
    _kept(server, query, role="reader")
    served = _state(server)["served"]
    assert _ask(server, query, role="reader", **_STATS) == pythons
    assert _state(server)["served"] == served


def test_a_bound_variables_other_values_are_answered_from_the_same_read(server):
    query = "query($id: Int) { s__orders(where: {id: {gte: $id}}, order_by: {id: asc}) { id } }"
    _kept(server, query, {"id": 1})
    before = _state(server)
    for value, ids in ((1, [1, 2]), (2, [2]), (7, []), (-3, [1, 2])):
        answer = json.loads(_ask(server, query, {"id": value}).body)
        assert [r["id"] for r in answer["data"]["s__orders"]] == ids
    after = _state(server)
    assert after["kept"] == before["kept"]
    assert after["served"] == before["served"] + 4


def test_a_limits_other_value_is_another_read(server):
    query = "query($n: Int!) { s__orders(limit: $n, order_by: {id: asc}) { id } }"
    _kept(server, query, {"n": 1})
    served = _state(server)["served"]
    assert json.loads(_ask(server, query, {"n": 2}).body)["data"]["s__orders"] == [
        {"id": 1},
        {"id": 2},
    ]
    assert _state(server)["served"] == served


@pytest.mark.parametrize(
    ("form", "values"),
    [
        (
            "{ s__orders(where: {id: {gte: VALUE}}, order_by: {id: asc}) { id } }",
            ((1, [1, 2]), (2, [2]), (7, []), (-3, [1, 2])),
        ),
        (
            "{ s__orders(where: {id: {gte: 1}, region: {neq: VALUE}}, order_by: {id: asc}) { id } }",
            (("x", [1, 2]), ("y", [1, 2]), ("", [1, 2])),
        ),
        ("{ trips_by_pk(id: VALUE) { id } }", ((1, {"id": 1}), (3, {"id": 3}), (99, None))),
    ],
    ids=["an integer", "a string", "a key"],
)
def test_texts_that_differ_only_in_a_value_written_in_them_share_one_read(server, form, values):
    """REQ-1877: a value written in the text is read as its variable is: bound in the read kept
    for one text, which answers each other text of the query with its own value."""

    def text(value: Any) -> str:
        return form.replace("VALUE", json.dumps(value))

    (first, _), *_ = values
    _kept(server, text(first))
    before = _state(server)
    for value, rows in values:
        pythons = _ask(server, text(value), **_PYTHONS)
        answer = _ask(server, text(value))
        assert answer == pythons, value
        [(root, got)] = json.loads(answer.body)["data"].items()
        assert (got if root.endswith("_by_pk") else [r["id"] for r in got]) == rows, value
    after = _state(server)
    assert after["kept"] == before["kept"]
    assert after["served"] == before["served"] + len(values)


def test_a_request_served_from_a_read_kept_for_another_value_is_recorded_with_its_own_text(
    server, records
):
    """The request's own record holds the text it was sent: a read kept for ``id: 1`` that answers
    ``id: 3`` records ``id: 3``, as Python's own path does, and never the first caller's value."""
    form = "{ trips_by_pk(id: VALUE) { id } }"
    _query_log(server, True)
    _kept(server, form.replace("VALUE", "1"))
    records.settled()
    sent = form.replace("VALUE", "3")
    served = _state(server)["served"]
    assert _ask(server, sent).status == 200
    assert _state(server)["served"] == served + 1
    kept = records.take(2)
    assert _ask(server, sent, **_PYTHONS).status == 200
    pythons = records.take(2)
    assert [r["query_text"] for r in pythons].count(sent) == 1, pythons
    assert [r["query_text"] for r in kept].count(sent) == 1, kept
    assert kept == pythons


#: A date, a timestamp and a UUID compared with a column of their type, on a root field and on a
#: list nested in one: each form with the type its variable is declared as, and each value with
#: the ids of the trips (or parcels) it keeps; a nested list's are those whose list holds a row.
_DATED: dict[str, tuple[str, str, tuple[tuple[str, list[int]], ...]]] = {
    "a timestamp with a zone": (
        "trips(where: {picked_up: {_gt: VALUE}}, order_by: {id: asc}) { id }",
        "DateTime",
        (
            ("2023-12-31T22:00:00Z", [1]),
            ("2023-12-31T23:00:00Z", []),
            ("1999-12-31T23:59:59Z", [1, 3]),
            ("2000-01-01 00:00:00+05:30", [1, 3]),
        ),
    ),
    "a timestamp": (
        "trips(where: {dropped_off: {_gte: VALUE}}, order_by: {id: asc}) { id }",
        "DateTime",
        (
            ("2000-01-01T00:00:00", [1]),
            ("1999-12-31", [1, 3]),
            ("2024-01-01 01:17:43.5", [1]),
            ("2030-01-01T00:00:00.25", []),
        ),
    ),
    "a date": (
        "trips(where: {day: {_lt: VALUE}}, order_by: {id: asc}) { id }",
        "Date",
        (("2000-01-01", [3]), ("2024-01-02", [1, 3]), ("1999-12-31", [])),
    ),
    "a uuid": (
        "parcels(where: {code: {_eq: VALUE}}, order_by: {id: asc}) { id }",
        "String",
        (
            ("00000000-0000-0000-0000-000000000007", [1]),
            ("ffffffff-ffff-ffff-ffff-ffffffffffff", [2]),
            ("00000000-0000-0000-0000-000000000000", []),
        ),
    ),
    "a timestamp in a nested list": (
        "trips(order_by: {id: asc}) { id alike(where: {dropped_off: {_gte: VALUE}}) { id } }",
        "DateTime",
        (("2000-01-01T00:00:00", [1]), ("1999-12-31", [1, 3]), ("2030-01-01", [])),
    ),
}


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
@pytest.mark.parametrize("name", _DATED)
def test_requests_that_differ_only_in_a_date_share_one_read(server, name, written):
    """REQ-1877 (amended 2026-12-14, DATES, TIMESTAMPS AND UUIDS ARE VALUES TOO): an ISO date or
    timestamp, or a UUID, compared with a column is bound as that column's type: the read kept
    for one value answers every other, as Python does, whether it is written in the text or sent
    as a variable."""
    form, declared, values = _DATED[name]

    def asked(value: str) -> tuple[str, dict[str, Any] | None]:
        if written == "in a variable":
            return f"query($v: {declared}!) {{ {form.replace('VALUE', '$v')} }}", {"v": value}
        return f"{{ {form.replace('VALUE', json.dumps(value))} }}", None

    (first, _), *_ = values
    _kept(server, *asked(first))
    before = _state(server)
    for value, ids in values:
        pythons = _ask(server, *asked(value), **_PYTHONS)
        assert pythons.status == 200 and b'"errors"' not in pythons.body, pythons
        answer = _ask(server, *asked(value))
        assert answer == pythons, value
        [rows] = json.loads(answer.body)["data"].values()
        held = [r["id"] for r in rows if r.get("alike", True)]
        assert held == ids, value
    after = _state(server)
    assert after["kept"] == before["kept"]
    assert after["served"] == before["served"] + len(values)


def test_a_date_the_compiler_reads_is_another_read(server):
    """REQ-1877: a date compared with a virtual column is decided as the statement is compiled:
    the read kept for one value answers no other."""
    form = "{ trips(where: {_name_: {_neq: VALUE}}, order_by: {id: asc}) { id } }"
    _kept(server, form.replace("VALUE", '"2024-01-01"'))
    served = _state(server)["served"]
    pythons = _ask(server, form.replace("VALUE", '"2024-01-02"'), **_PYTHONS)
    assert _ask(server, form.replace("VALUE", '"2024-01-02"')) == pythons
    assert _state(server)["served"] == served


def test_a_limit_written_in_the_text_is_another_read(server):
    form = "{ s__orders(limit: VALUE, order_by: {id: asc}) { id } }"
    _kept(server, form.replace("VALUE", "1"))
    served = _state(server)["served"]
    answer = _ask(server, form.replace("VALUE", "2"))
    assert json.loads(answer.body)["data"]["s__orders"] == [{"id": 1}, {"id": 2}]
    assert _state(server)["served"] == served


_COMPARED = ("eq", "neq", "gt", "gte", "lt", "lte")
#: ``$v`` in a condition on a column, which binds it, and in one on the virtual column COLUMN,
#: which the compiler writes as TRUE or FALSE.
_TWICE = {
    **{
        f"{joined} {op}": "{ trips(where: {%s: [{zone: {%s: $v}}, {COLUMN: {_%s: $v}}]}, "
        "order_by: {id: asc}) { id distance } }" % (joined, beside, op)
        for joined, beside in (("_or", "_eq"), ("_and", "_neq"))
        for op in _COMPARED
    },
    **{
        f"orders {op}": "{ s__orders(where: {_or: [{region: {eq: $v}}, {COLUMN: {%s: $v}}]}, "
        "order_by: {id: asc}) { id region } }" % op
        for op in _COMPARED
    },
    "two roots": "{ a: trips(where: {zone: {_eq: $v}}) { id } "
    "b: trips(where: {COLUMN: {_eq: $v}}, order_by: {id: asc}) { id } }",
    "two roots, the virtual column first": "{ a: trips(where: {COLUMN: {_neq: $v}}, "
    "order_by: {id: asc}) { id } b: trips(where: {zone: {_neq: $v}}, order_by: {id: asc}) { id } }",
    "beside a nested list": "{ trips(where: {COLUMN: {_eq: $v}}, order_by: {id: asc}) "
    "{ id alike(where: {zone: {_neq: $v}}) { id distance } } }",
    "in a nested list": "{ trips(order_by: {id: asc}) { id alike(where: "
    "{_or: [{zone: {_eq: $v}}, {COLUMN: {_eq: $v}}]}, order_by: {id: asc}) { id distance } } }",
    "in a list nested in a nested list": "{ trips(order_by: {id: asc}) { id alike(order_by: "
    "{id: asc}) { id alike(where: {COLUMN: {_eq: $v}}, order_by: {id: asc}) { id } } } }",
    "in a nested list's relationship": "{ trips(order_by: {id: asc}) { id alike(where: "
    "{alike: {COLUMN: {_eq: $v}}}, order_by: {id: asc}) { id } } }",
    "in a list nested in an aggregate's rows": "{ trips_aggregate { nodes "
    "{ id alike(where: {COLUMN: {_eq: $v}}, order_by: {id: asc}) { id } } } }",
}


# The masked role reads trips through a row filter and a mask, and compares no masked column.
@pytest.mark.parametrize(
    ("form", "role"),
    [
        (form, role)
        for form in _TWICE
        for role in ("analyst", "masked")
        if role == "analyst" or "s__orders" not in _TWICE[form]
    ],
)
@pytest.mark.parametrize("column", ["_name_", "_domain_"])
def test_a_value_the_compiler_read_is_not_another_requests(server, form, role, column):
    """REQ-2404: a comparison with a virtual column is decided as the statement is compiled, so a
    read kept for one value of its variable answers no other, though it binds the variable too."""

    def rows(query: str, variables: dict[str, Any] | None = None, **how: str) -> dict[str, Any]:
        answer = _ask(server, query, variables, role=role, **how)
        assert answer.status == 200 and b'"errors"' not in answer.body, answer
        return json.loads(answer.body)["data"]

    table = "s__orders" if "s__orders" in _TWICE[form] else "trips"
    held = rows("{ %s(limit: 1) { %s } }" % (table, column), **_PYTHONS)[table][0][column]
    written = _TWICE[form].replace("COLUMN", column)
    query = "query($v: String!) " + written
    served = _state(server)["served"]
    answers = []
    for value in ("nowhere", held, "nowhere", "", "~", held):
        right = rows(written.replace("$v", json.dumps(value)), **_PYTHONS)
        answers.append(right)
        for how in (_PYTHONS, {}, {}, {}):
            assert rows(query, {"v": value}, **how) == right, (value, how)
    assert _state(server)["served"] > served, "the adapter answered none of them"
    assert any(right != answers[0] for right in answers), "no value changed the answer"


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
@pytest.mark.parametrize("column", ["_name_", "_domain_"])
def test_a_nested_list_is_filtered_by_its_tables_virtual_columns(server, column, written):
    """REQ-2174: a nested list's where compares the name and the domain of the list's own table,
    which no source has a column for, as a root field's where does."""
    [held] = json.loads(_ask(server, "{ trips(limit: 1) { %s } }" % column).body)["data"]["trips"]
    for compared, value, kept in (
        ("_eq", held[column], True),
        ("_eq", "x", False),
        ("_neq", held[column], False),
        ("_neq", "x", True),
    ):
        given = "$v" if written == "in a variable" else json.dumps(value)
        head = "query($v: String!) " if written == "in a variable" else ""
        query = head + "{ trips(order_by: {id: asc}) { id alike(where: {%s: {%s: %s}}) { id } } }"
        variables = {"v": value} if written == "in a variable" else None
        rows = _is_kept_as_pythons(server, query % (column, compared, given), variables)["trips"]
        assert rows == [{"id": n, "alike": [{"id": n}] if kept else []} for n in (1, 2, 3)]


@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_an_aggregate_is_answered_beside_rows_with_a_nested_list(server, role):
    """#422: a role's row limit numbers the rows a count or a sum is asked beside."""

    def read(aggregate: str) -> dict[str, Any]:
        answer = _ask(
            server,
            "{ trips_aggregate { %s nodes { id alike(order_by: {id: asc}) { id } } } }" % aggregate,
            role=role,
        )
        assert answer.status == 200 and b'"errors"' not in answer.body, answer
        return json.loads(answer.body)["data"]["trips_aggregate"]

    nodes = read("")["nodes"]
    assert nodes
    ids = [n["id"] for n in nodes]
    answered = read("aggregate { count sum { id } min { id } max { id } }")
    assert answered == {
        "aggregate": {
            "count": len(ids),
            "sum": {"id": sum(ids)},
            "min": {"id": min(ids)},
            "max": {"id": max(ids)},
        },
        "nodes": nodes,
    }


def test_a_kept_read_is_the_roles_own(server):
    query, *_ = READS["rows"]
    _kept(server, query, role="analyst")
    masked = json.loads(_ask(server, query, role="masked").body)
    assert masked["data"]["s__orders"] == [{"id": 1, "region": "***"}]
    refused = _ask(server, query, role="nobody")
    assert refused.status in (400, 403)


def test_turning_the_query_log_on_or_off_reaches_a_kept_read(server, records):
    """Its records hold the setting as it was when the read was governed: a change ends it."""
    query, *_ = READS["rows"]
    _query_log(server, True)
    _kept(server, query)
    records.settled()
    _ask(server, query)
    records.take(2)
    _query_log(server, False)
    for _ in range(4):  # from the very next request, kept again meanwhile
        _ask(server, query)
    served = _state(server)["served"]
    _ask(server, query)
    assert _state(server)["served"] == served + 1
    _query_log(server, True)
    for seen in range(4):
        _ask(server, query)
        assert len(records.take(2)) == 2, seen


def test_a_refusal_is_recorded_with_the_query_log_off(server, records):
    """And alone: the reads around it, kept or not, leave nothing (REQ-2403). One refusal is one
    row, the request's, naming the table it was refused (REQ-1386)."""
    query, *_ = READS["rows"]
    _query_log(server, False)
    try:
        _kept(server, query)
        records.settled()
        _ask(server, query)
        refused = _ask(server, '{ s__orders(where: {region: {eq: "west"}}) { id } }', role="masked")
        assert refused.status == 403
        _ask(server, query)
        (row,) = records.take(1)
        assert (row["status_code"], row["role_id"]) == (403, "masked"), row
        assert any("orders" in name for name in row["table_names"]), row
        assert records.rest() == []
    finally:
        _query_log(server, True)


def test_answering_requests_changes_nothing_a_read_is_kept_under(server):
    query, *_ = READS["rows"]
    _kept(server, query)
    generation = _state(server)["generation"]
    for _ in range(5):
        _ask(server, query)
        _ask(server, query, **_PYTHONS)
        _ask(server, "{ s__orders(limit: 1) { region } }")
    assert _state(server)["generation"] == generation


@pytest.mark.parametrize(
    "query",
    [
        "{ s__orders @cached { id } }",
        "query @cached(ttl: 5) { s__orders { id } }",
        "{ __typename }",
        "{ __schema { queryType { name } } }",
        "{ s__orders { nothing } }",
        "{ s__orders { id }",
    ],
)
def test_what_only_python_answers_is_never_kept(server, query):
    before = _state(server)
    answers = [_ask(server, query) for _ in range(3)]
    assert answers[0].status == answers[1].status == answers[2].status
    after = _state(server)
    assert (after["served"], after["kept"]) == (before["served"], before["kept"])


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
@pytest.mark.parametrize(
    ("column", "declared", "compared", "value", "ids"),
    [
        ("id", "Int", "_gt", 1, [2, 3]),
        ("meter", "BigInt", "_gt", 0, [1]),
        ("picked_up", "DateTime", "_gt", "2000-01-01T00:00:00Z", [1]),
        ("dropped_off", "DateTime", "_gt", "2000-01-01T00:00:00", [1]),
        ("day", "Date", "_gt", "2000-01-01", [1]),
        ("fare", "String", "_gt", "9.75", [1]),  # REQ-1961: bound as a decimal
        ("distance", "Float", "_gt", 1.5, [1]),
        ("shared", "Boolean", "_eq", True, [3]),
        ("zone", "String", "_gt", "A", [1]),
    ],
)
def test_a_comparison_with_each_kind_of_value_is_answered(
    server, column, declared, compared, value, ids, written
):
    """Whether its read can be kept or not, from the first request of it to the last."""
    ask = "{{ trips(where: {{{}: {{{}: {}}}}}, order_by: {{id: asc}}) {{ id }} }}"
    if written == "in a variable":
        query = f"query($v: {declared}!) " + ask.format(column, compared, "$v")
        variables = {"v": value}
    else:
        query, variables = ask.format(column, compared, json.dumps(value)), None
    for _ in range(3):
        answer = _ask(server, query, variables)
        assert answer.status == 200, answer
        expected = {"data": {"trips": [{"id": n} for n in ids]}, "extensions": UNTIMED}
        assert json.loads(answer.body) == expected


#: Each condition on a sized numeric, with its value and the trips whose fare (17.70, NULL and
#: -0.50) meets it.
_FARES: list[tuple[str, Any, list[int]]] = [
    ("_eq", "17.7", [1]),
    ("_eq", "17.700000000000000000000000000000000001", []),
    ("_neq", "17.70", [3]),
    ("_gt", "9.75", [1]),
    ("_gt", "-5e-1", [1]),
    ("_gte", "-0.50", [1, 3]),
    ("_lt", "1E+5", [1, 3]),
    ("_lte", "17.69999999999999999999", [3]),
    ("_in", ["17.70", "2", "-0.5"], [1, 3]),
    ("_nin", ["17.70", "2"], [3]),
    ("_in", [], []),  # #412: no value is any column's
    ("_nin", [], [1, 2, 3]),
]


def _is_kept_as_pythons(
    boot: WorkerBoot, query: str, variables: dict[str, Any] | None
) -> dict[str, Any]:
    """The data the adapter answers, its answer the one Python gives, byte for byte."""
    pythons = _ask(boot, query, variables, **_PYTHONS)
    assert pythons.status == 200 and b'"errors"' not in pythons.body, pythons
    assert _kept(boot, query, variables) == pythons
    return json.loads(pythons.body)["data"]


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
@pytest.mark.parametrize(("compared", "value", "ids"), _FARES, ids=lambda v: str(v)[:24])
def test_a_read_compared_with_a_decimal_is_kept(server, compared, value, ids, written):
    """REQ-2404, REQ-1961: the digits given for a sized numeric are the decimal they are, held
    exactly, on a root field and on a list nested in one."""
    declared = "[String!]!" if isinstance(value, list) else "String!"
    given = "$v" if written == "in a variable" else json.dumps(value)
    head = f"query($v: {declared}) " if written == "in a variable" else ""
    variables = {"v": value} if written == "in a variable" else None
    where = f"where: {{fare: {{{compared}: {given}}}}}, order_by: {{id: asc}}"

    flat = _is_kept_as_pythons(server, f"{head}{{ trips({where}) {{ id fare }} }}", variables)
    assert [r["id"] for r in flat["trips"]] == ids
    nested = f"{head}{{ trips(order_by: {{id: asc}}) {{ id alike({where}) {{ id fare }} }} }}"
    rows = _is_kept_as_pythons(server, nested, variables)["trips"]
    assert [r["id"] for r in rows if r["alike"]] == ids


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
@pytest.mark.parametrize(
    ("column", "declared", "compared", "value", "ids"),
    [
        ("code", "String", "_eq", "00000000-0000-0000-0000-000000000007", [1]),
        ("seal", "String", "_eq", "a", [2]),
        ("tags", "JSON", "_eq", {"a": [1, "x"]}, [1]),
        ("tags", "JSON", "_contains", {"b": 2}, [2]),
        ("tags", "JSON", "_contains", {"b": None}, [4]),  # #413: the JSON null
        ("tags", "JSON", "_eq", {"b": None}, [4]),
        ("tags", "JSON", "_neq", {"b": None}, [1, 2]),
        ("held", "Interval", "_gt", "P2D", [2]),
        ("due", "Time", "_lt", "12:00:00", [1]),
        ("weight", "String", "_gt", "123456789012345678.000000000001", [2]),
        ("worth", "String", "_eq", "1234567890123456789012345", [1]),
        ("worth", "String", "_in", ["9223372036854775808", "7"], [2]),
    ],
)
def test_a_read_compared_with_a_value_graphql_has_no_type_for_is_kept(
    server, column, declared, compared, value, ids, written
):
    """Such a value reaches the statement as text, as JSON written in it, or as a decimal, on a
    root field and on a list nested in one."""
    where = "where: {{{}: {{{}: {}}}}}, order_by: {{id: asc}}"
    ask = (
        f"{{{{ parcels({where}) {{{{ id }}}} "
        f"all: parcels(order_by: {{{{id: asc}}}}) {{{{ id alike({where}) {{{{ id }}}} }}}} }}}}"
    )
    compares = (column, compared)
    if written == "in a variable":
        declared = f"[{declared}!]" if isinstance(value, list) else declared
        query = f"query($v: {declared}!) " + ask.format(*compares, "$v", *compares, "$v")
        rows = _is_kept_as_pythons(server, query, {"v": value})
    else:
        literal = re.sub(r'"(\w+)": ', r"\1: ", json.dumps(value))
        rows = _is_kept_as_pythons(server, ask.format(*compares, literal, *compares, literal), None)
    assert rows["parcels"] == [{"id": n} for n in ids]
    assert [r["id"] for r in rows["all"] if r["alike"]] == ids


def test_the_sources_failure_is_answered_as_python_answers_it(server):
    """The adapter hands the request over with the failure it met, and Python raises that one."""
    query = "query($id: Int) { s__orders(where: {id: {lt: $id}}) { id } }"
    _kept(server, query, {"id": 2})
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("ALTER TABLE public.orders RENAME TO orders_away"))
        try:
            failed = _ask(server, query, {"id": 3})
            pythons = _ask(server, query, {"id": 3}, **_PYTHONS)
        finally:
            conn.execute(sa.text("ALTER TABLE public.orders_away RENAME TO orders"))
    assert failed.status == 500
    assert failed == pythons
    assert _ask(server, query, {"id": 3}).status == 200


@contextmanager
def _locked(boot: WorkerBoot, table: str) -> Iterator[Any]:
    """Every read of ``table`` waits. Gives the count of the statements that do."""
    engine = sa.create_engine(boot.url)
    with engine.connect() as holder, engine.connect() as watcher:
        # Held until the block ends: the role's sessions are else ended idle after 60 s (REQ-2006).
        holder.execute(sa.text("SET LOCAL idle_in_transaction_session_timeout = 0"))
        holder.execute(sa.text(f"LOCK TABLE public.{table} IN ACCESS EXCLUSIVE MODE"))

        def waiting() -> int:
            watcher.rollback()
            return watcher.execute(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    f"AND datname = current_database() AND query LIKE '%{table}%'"
                )
            ).scalar_one()

        yield waiting
    engine.dispose()


def _until(holds: Callable[[], bool], within_s: float = 20) -> None:
    deadline = time.monotonic() + within_s
    while not holds():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    query, *_ = READS["rows"]
    _query_log(server, True)
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, query)
        records.settled()
        with _locked(server, "orders") as waiting:
            start = time.monotonic()
            late = _ask(server, query)
            assert 1.5 < time.monotonic() - start < 10
            kept = records.take(2)
            pythons = _ask(server, query, **_PYTHONS)
            _until(lambda: waiting() == 0)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(2)]
        assert _ask(server, query).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    query, *_ = READS["rows"]
    _kept(server, query)
    with _locked(server, "orders") as waiting:
        body = json.dumps({"query": query}).encode()
        with _connect(server) as sock:
            sock.sendall(
                b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            _until(lambda: waiting() == 1)
        _until(lambda: waiting() == 0)
    assert _ask(server, query).status == 200


_TRIPS = (
    f"query($n: Int!) {{ trips(order_by: {{id: asc}}, limit: $n) {{ {' '.join(_TRIPS_COLUMNS)} }} }}",
    {"n": 1},
)


@pytest.mark.parametrize("deployment", ["server", "secured"])
def test_a_kept_read_is_answered_while_python_holds_the_gil(deployment, request, tmp_path):
    """Not one part of answering it takes the GIL: the process's only one is held throughout."""
    server = request.getfixturevalue(deployment)
    who = _signed_in(server, "patient", "analyst") if deployment == "secured" else {}
    query, variables = _TRIPS
    _stays_kept(server, query, variables, **who)
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    expected = _ask(server, query, variables, **who)
    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    start = time.monotonic()
    answers = [_ask(server, query, variables, **who) for _ in range(20)]
    took = time.monotonic() - start
    assert not ended, "the GIL was let go before the requests were answered"
    assert took < held_s / 2
    assert answers == [expected] * 20
    _ask(server, query, variables, **who, **_PYTHONS)  # and a request that is Python's waits for it
    holder.join()
    assert ended[0] - start > held_s / 2


@pytest.mark.parametrize("deployment", ["server", "secured"])
@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
def test_the_processors_time_a_kept_read_takes(deployment, request, logged, capsys):
    server = request.getfixturevalue(deployment)
    who = _signed_in(server, f"busy-{logged}", "analyst") if deployment == "secured" else {}
    query, variables = _TRIPS
    _query_log(server, logged)
    _stays_kept(server, query, variables, **who)
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 4000

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(server) as sock:
        sent = {"X-Provisa-Role": "analyst", **who}
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(server)["served"], spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/graphql", body, sent)
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    assert _state(server)["served"] == served + count
    each = cpu / count * 1000
    with capsys.disabled():
        print(
            f"\nkept trips_1, callers {'signed in' if who else 'anonymous'}, query log {'on' if logged else 'off'}: "
            f"{each:.3f} ms of CPU and {took / count * 1000:.3f} ms a request"
        )
    assert each < 1.0


# -- a deployment whose callers sign in -----------------------------------------------------------

_PASSWORD = "kept-reads-password"
_AUTH = {
    "provider": "basic",
    "jwt_secret": "kept-reads-signing-key-not-a-secret",
    "assignments_source": "provisa",
    "superuser": {"username": "operator", "password": "kept-reads-operator"},
}


@pytest.fixture(scope="module")
def secured(postgres):
    env = {"PROVISA_CONFIG_RELOAD_INTERVAL": "600"}
    with _launched(postgres, "provisa_kept_reads_secured", auth=_AUTH, env=env) as boot:
        yield boot


def _write(boot: WorkerBoot, *statements: str) -> None:
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("SET search_path TO org_default, public"))
        for statement in statements:
            assert conn.execute(sa.text(statement)).rowcount != 0, statement
    engine.dispose()


def _signed_in(boot: WorkerBoot, name: str, *roles: str) -> dict[str, str]:
    """The headers of a new member of the org holding ``roles``."""
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    _write(
        boot,
        "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
        f"VALUES ('{name}', '{name}', '{hashed}', '{name}@kept.test', '[]', '{{}}')",
        f"INSERT INTO public.user_org_memberships (user_id, org_id) VALUES ('{name}', 'default')",
        *(
            "INSERT INTO user_role_assignments (user_id, role_id, domain_id) "
            f"VALUES ('{name}', '{role}', '*')"
            for role in roles
        ),
    )
    asked = json.dumps({"username": name, "password": _PASSWORD}).encode()
    with _connect(boot) as sock:
        answer = _send(sock, "POST", "/auth/login", asked, {})
    assert answer.status == 200, answer
    return {"Authorization": f"Bearer {json.loads(answer.body)['access_token']}"}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
def test_a_signed_in_callers_kept_read_is_answered_and_recorded_as_python_does(secured, logged):
    query, *_ = READS["every kind of value"]
    _query_log(secured, logged)
    who = _signed_in(secured, f"reader-{logged}", "analyst")
    pythons = _ask(secured, query, **who, **_PYTHONS)
    assert pythons.status == 200, pythons
    _stays_kept(secured, query, **who)
    records = Records(secured)
    served = _state(secured)["served"]
    assert _ask(secured, query, **who) == pythons
    assert _state(secured)["served"] == served + 1
    if logged:
        kept = records.take(2)
        assert {row["user_id"] for row in kept} == {f"reader-{logged}"}
        _ask(secured, query, **who, **_PYTHONS)
        assert kept == records.take(2)
    else:
        assert records.rest() == []


def test_each_caller_reads_as_the_role_they_hold(secured):
    query, *_ = READS["rows"]
    analyst = _signed_in(secured, "whole", "analyst")
    masked = _signed_in(secured, "part", "masked")
    _kept(secured, query, role="analyst", **analyst)
    assert json.loads(_kept(secured, query, role="masked", **masked).body)["data"] == {
        "s__orders": [{"id": 1, "region": "***"}]
    }
    both = _ask(secured, query, role="analyst", **masked)
    assert both.status == 403
    assert both == _ask(secured, query, role="analyst", **masked, **_PYTHONS)
    nobody = _ask(secured, query)
    assert nobody.status == 401
    assert nobody == _ask(secured, query, **_PYTHONS)


def test_a_decimal_that_is_no_number_is_the_adapters_to_answer(server):
    """REQ-2404, REQ-2171: written as its text, by the statement's one run."""
    query = "{ trips(order_by: {id: asc}) { id fare } }"
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        (held,) = conn.execute(sa.text("SELECT fare FROM public.trips WHERE id = 1")).one()
        conn.execute(sa.text("UPDATE public.trips SET fare = 'NaN' WHERE id = 1"))
        try:
            _kept(server, query)
            served = _state(server)["served"]
            answer = _ask(server, query)
            assert _state(server)["served"] == served + 1
            assert json.loads(answer.body)["data"]["trips"][0] == {"id": 1, "fare": "NaN"}
            assert answer == _ask(server, query, **_PYTHONS)
        finally:
            conn.execute(sa.text("UPDATE public.trips SET fare = :f WHERE id = 1"), {"f": held})
    engine.dispose()


@pytest.mark.parametrize(
    "gone",
    [
        "DELETE FROM user_role_assignments WHERE user_id = '{0}'",
        "UPDATE public.local_users SET is_active = false WHERE id = '{0}'",
    ],
    ids=["grant", "account"],
)
@pytest.mark.parametrize("watcher_reads", [True, False], ids=["", "the watcher stalled"])
def test_a_revocation_holds_within_five_seconds(secured, gone, watcher_reads):
    """A kept read is the caller's only while the access stamps stand (REQ-2404). With the watcher
    stalled they lapse, and Python reads them."""
    query, *_ = READS["rows"]
    name = f"revoked-{gone.split()[0].lower()}-{watcher_reads}"
    who = _signed_in(secured, name, "analyst")
    _watcher(secured, reads=watcher_reads)
    try:
        _kept(secured, query, **who)
        _write(secured, gone.format(name))
        saved = time.monotonic()
        while True:
            began = time.monotonic()
            if _ask(secured, query, **who).status in (401, 403):
                break
            assert began - saved < 5
        assert _ask(secured, query, **who).status in (401, 403)
    finally:
        _watcher(secured, reads=True)


def _watcher(boot: WorkerBoot, *, reads: bool) -> None:
    with _connect(boot) as sock:
        sent = json.dumps({"reads": reads}).encode()
        assert _send(sock, "PUT", "/test/watcher", sent, {}).status == 200


def test_a_signed_in_callers_kept_reads_go_on_with_the_watcher_stalled(secured):
    """Past the 5 seconds Python answers one request and reads the stamps for it, and the adapter
    answers the next from that reading."""
    query, *_ = READS["rows"]
    who = _signed_in(secured, "stalled", "analyst")
    _stays_kept(secured, query, **who)
    _watcher(secured, reads=False)
    try:
        time.sleep(6)
        served = _state(secured)["served"]
        assert _ask(secured, query, **who).status == 200
        assert _state(secured)["served"] == served
        assert _ask(secured, query, **who).status == 200
        assert _state(secured)["served"] == served + 1
    finally:
        _watcher(secured, reads=True)


# -- a deployment that sends traces and metrics ---------------------------------------------------


@pytest.fixture(scope="module")
def traced(postgres):
    env = {"OTEL_SDK_DISABLED": "false"}
    with _launched(postgres, "provisa_kept_reads_traced", env=env) as boot:
        yield boot


def test_a_kept_reads_span_and_metrics_are_pythons(traced):
    query, _, fields = READS["two roots"]
    agent = {"User-Agent": "kept/1"}

    def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The newest request's span, without what is its own, and what its fields counted."""
        time.sleep(1.5)  # the adapter's are written by the thread that tends it
        with _connect(traced) as sock:
            seen = json.loads(_send(sock, "GET", "/test/signals", b"", {}).body)
        span = seen["spans"][0]
        assert span.pop("duration_ms") > 0
        for own in ("ts", "trace_id", "span_id"):
            del span[own]
        assert span["attrs"].pop("net.peer.port") > 0
        return span, seen["counted"][-fields:]

    _ask(traced, query, **agent, **_PYTHONS)
    pythons = signals()
    _kept(traced, query, **agent)
    served = _state(traced)["served"]
    _ask(traced, query, **agent)
    assert _state(traced)["served"] == served + 1
    (span, counted), (pythons_span, pythons_counted) = signals(), pythons
    facts, pythons_facts = span.pop("attrs"), pythons_span.pop("attrs")
    differ = {
        k for k in facts.keys() | pythons_facts.keys() if facts.get(k) != pythons_facts.get(k)
    }
    # A kept read runs none of the pipeline's stages: its span has none of their times, nor the
    # field the compile stage names.
    assert all(k.startswith("stage.") or k == "graphql.field" for k in differ), {
        k: (facts.get(k), pythons_facts.get(k)) for k in differ
    }
    assert facts["db.row_count"] == pythons_facts["db.row_count"] > 0
    assert (span, counted) == (pythons_span, pythons_counted)
