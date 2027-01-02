# Copyright (c) 2026 Kenneth Stott
# Canary: a94e0b17-3d6c-4f58-b2c9-5e81d07f6a24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a repeated one-row Cypher read by key costs over Bolt, signed in, on a PostgreSQL source and
on the PostgreSQL engine, beside the same read over pgwire (REQ-2404; docs/arch/bolt-adapter-design.md,
sections 1 and 11, job 7).

A measurement, not a test: it holds nothing to a figure. One worker answers clients in processes of
their own:

* ``bolt``: a raw client of prepared messages, RUN and PULL in one write as a driver sends them;
* ``bolt, not lent``: the same with no connection's socket lent to the adapter: Python reads each
  message and hands it the RUN (job 7);
* ``bolt, by Python``: the same with no read kept, the path before the adapter;
* ``driver``: the official Python driver's ``session.run``, a thread a connection;
* ``pgwire``: a raw client of a prepared statement, Bind, Execute and Sync in one write, another key
  each time;
* ``pgwire, one key``: the same key each time, for a pgwire plan is kept for its values.

Every answer is looked at for the row asked for. A cell says the reads a second, how long half and 99 of 100
took, the server's and PostgreSQL's processor time a read, the share answered from a kept plan, and
how busy the machine was. The ways take turns within a round, so that what else the machine does
falls on each alike. ``--stages`` then has the server time the parts of a Bolt read, in a run of its
own.

From the repository's root::

    .venv/bin/python -m tests.perf.bolt_kept_reads --out DIR [--rounds 3] [--window 3] [--stages]

Each cell is printed as a JSON line; all are kept in DIR/results.json.
"""

# Requirements: REQ-2404, REQ-2194

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import selectors
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
MODULE = "tests.perf.bolt_kept_reads"
PERSON, ROLE = "bolt-bench", "analyst"
ROWS = 100_000
TABLE = (
    "CREATE TABLE public.big AS SELECT n AS id, n * 1.5::float8 AS score, 'row ' || n || '.' AS label "
    f"FROM generate_series(1, {ROWS}) n; ALTER TABLE public.big ADD PRIMARY KEY (id); "
    "ANALYZE public.big"
)
CYPHER = "MATCH (b:Big {id: $id}) RETURN b.id AS id, b.score AS score, b.label AS label"
SQL = "SELECT b.id, b.score, b.label FROM sales.big b WHERE b.id = $1"
WAYS = ("bolt", "bolt, not lent", "bolt, by Python", "driver", "pgwire", "pgwire, one key")
CONNECTIONS = (1, 8, 64, 256)
#: The keys a client asks for, in turn: whole numbers of one PackStream form.
KEYS = [1000 + n * 37 % 30_000 for n in range(2000)]


# --------------------------------------------------------------------------------------------
# A client process
# --------------------------------------------------------------------------------------------


def _bolt_sent(key: int) -> bytes:
    """RUN of the key and PULL of all, in one write, as a driver packs them."""
    from provisa.bolt import messages as msg
    from provisa.bolt.packstream import pack_message

    run = pack_message(msg.RUN, CYPHER, {"id": key}, {})
    pull = pack_message(msg.PULL, {"n": 1000})
    return b"".join(struct.pack("!H", len(m)) + m + b"\0\0" for m in (run, pull))


def _bolt_connected(asked: dict[str, Any]) -> socket.socket:
    from provisa.bolt import messages as msg
    from provisa.bolt.packstream import pack_message

    sock = socket.create_connection(("127.0.0.1", asked["port"]), timeout=60)
    sock.sendall(msg.MAGIC + msg.encode_version(5, 4) + bytes(12))
    assert _exactly(sock, 4) == msg.encode_version(5, 4)
    sign_in = {"scheme": "basic", "principal": PERSON, "credentials": asked["password"]}
    for message in (
        pack_message(msg.HELLO, {"user_agent": "bench/1"}),
        pack_message(msg.LOGON, sign_in),
    ):
        sock.sendall(struct.pack("!H", len(message)) + message + b"\0\0")
        said = b""
        while size := struct.unpack("!H", _exactly(sock, 2))[0]:
            said += _exactly(sock, size)
        assert said[1] == msg.SUCCESS, said
    return sock


def _exactly(sock: socket.socket, count: int) -> bytes:
    held = b""
    while len(held) < count:
        part = sock.recv(count - len(held))
        assert part, "the server closed the connection"
        held += part
    return held


def bolt_ended(held: bytes | bytearray) -> bool:
    """Whether ``held`` has the whole answer of a RUN and a PULL: two messages that are no RECORD,
    or the FAILURE and what follows it."""
    at, ends, tag = 0, 0, None
    while at + 2 <= len(held):
        size = (held[at] << 8) | held[at + 1]
        at += 2
        if size:
            if at + size > len(held):
                return False
            if tag is None:
                tag = held[at + 1]
            at += size
        elif tag is not None:
            ends += tag != 0x71
            tag = None
    return ends == 2 and at == len(held)


def _pg_connected(asked: dict[str, Any]) -> socket.socket:
    """A connection psycopg signed in and prepared the statement on, spoken to raw from then on."""
    import psycopg

    conn = psycopg.connect(
        host="127.0.0.1",
        port=asked["port"],
        user=PERSON,
        password=asked["password"],
        dbname="provisa",
        options=f"-c provisa.role={ROLE}",
        sslmode="disable",
        autocommit=True,
    )
    prepared = conn.pgconn.prepare(b"read", SQL.encode())
    assert not prepared.error_message, prepared.error_message
    _HELD.append(conn)
    sock = socket.socket(fileno=os.dup(conn.fileno()))
    sock.setblocking(True)
    return sock


#: What owns the sockets, for as long as the process asks.
_HELD: list[Any] = []


def _pg_sent(key: int) -> bytes:
    """Bind of the key in text, Execute and Sync, in one write."""
    value = str(key).encode()
    bind = b"\0read\0" + struct.pack("!hhi", 0, 1, len(value)) + value + struct.pack("!h", 0)
    execute = b"\0" + struct.pack("!i", 0)
    return b"".join(
        kind + struct.pack("!i", len(body) + 4) + body
        for kind, body in ((b"B", bind), (b"E", execute), (b"S", b""))
    )


def pg_ended(held: bytes | bytearray) -> bool:
    """Whether ``held`` ends with a whole ReadyForQuery."""
    at = 0
    while at + 5 <= len(held):
        kind, size = held[at], struct.unpack_from("!i", held, at + 1)[0]
        at += 1 + size
        if kind == ord("Z"):
            return at == len(held)
    return False


def _raw(asked: dict[str, Any], keys: list[int], ready: Callable[[], float]) -> list[float]:
    """Each connection asks its next key as its answer ends, on one thread."""
    bolt = asked["protocol"] == "bolt"
    connected, sent_of, ended = (
        (_bolt_connected, _bolt_sent, bolt_ended) if bolt else (_pg_connected, _pg_sent, pg_ended)
    )
    asks = [(sent_of(key), f"row {key}.".encode()) for key in keys]
    socks = [connected(asked) for _ in range(asked["connections"])]
    for sock in socks:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for n in range(asked["warm"]):
            _one(sock, *asks[n % len(asks)], ended)
    picks = selectors.DefaultSelector()
    until = ready()
    took: list[float] = []
    clock = time.perf_counter
    for n, sock in enumerate(socks):
        at = n * 7 % len(asks)
        picks.register(sock, selectors.EVENT_READ, [at, clock(), bytearray()])
        sock.sendall(asks[at][0])
    open_reads = len(socks)
    while open_reads:
        for found, _ in picks.select(60):
            sock, of = found.fileobj, found.data
            assert isinstance(sock, socket.socket)
            part = sock.recv(65536)
            assert part, "the server closed the connection"
            of[2] += part
            if not ended(of[2]):
                continue
            now = clock()
            assert asks[of[0]][1] in of[2], bytes(of[2][:500])
            took.append(now - of[1])
            if time.time() >= until:
                picks.unregister(sock)
                open_reads -= 1
                continue
            of[0], of[1], of[2] = (of[0] + 1) % len(asks), clock(), bytearray()
            sock.sendall(asks[of[0]][0])
    return took


def _one(sock: socket.socket, sent: bytes, row: bytes, ended: Callable[[Any], bool]) -> None:
    sock.sendall(sent)
    held = bytearray()
    while not ended(held):
        part = sock.recv(65536)
        assert part, "the server closed the connection"
        held += part
    assert row in held, bytes(held[:500])


def _driver(asked: dict[str, Any], keys: list[int], ready: Callable[[], float]) -> list[float]:
    from neo4j import GraphDatabase

    count = asked["connections"]
    warm, go = threading.Barrier(count + 1), threading.Event()
    until = [0.0]
    took: list[list[float]] = [[] for _ in range(count)]
    failed: list[BaseException] = []

    def ask(n: int, driver: Any) -> None:
        try:
            with driver.session() as session:

                def one(key: int) -> None:
                    row = session.run(CYPHER, id=key).single(strict=True)
                    assert row["label"] == f"row {key}." and row["id"] == key

                # The connection a session takes from the pool is another's last: all are warm
                # once every thread has asked as often.
                warm.wait(120)
                for at in range(asked["warm"]):
                    one(keys[at % len(keys)])
                warm.wait(120)
                go.wait()
                at = n * 7
                while time.time() < until[0]:
                    began = time.perf_counter()
                    one(keys[at % len(keys)])
                    took[n].append(time.perf_counter() - began)
                    at += 1
        except BaseException as exc:  # noqa: BLE001 -- raised in the main thread
            failed.append(exc)
            warm.abort()

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{asked['port']}",
        auth=(PERSON, asked["password"]),
        max_connection_pool_size=count,
        connection_acquisition_timeout=120,
    ) as driver:
        threads = [threading.Thread(target=ask, args=(n, driver)) for n in range(count)]
        for thread in threads:
            thread.start()
        try:
            warm.wait(120)
            warm.wait(120)
        except threading.BrokenBarrierError:
            raise failed[0] from None
        until[0] = ready()
        go.set()
        for thread in threads:
            thread.join()
    if failed:
        raise failed[0]
    return [t for each in took for t in each]


def client(asked: dict[str, Any]) -> None:
    """Connect, warm up, say so, wait to be told until when to ask, and give each read's time."""

    def ready() -> float:
        print("ready", flush=True)
        return float(sys.stdin.readline())

    keys = KEYS[:1] if asked["one_key"] else KEYS
    took = (_driver if asked["protocol"] == "driver" else _raw)(asked, keys, ready)
    print(base64.b64encode(struct.pack(f"!{len(took)}f", *took)).decode(), flush=True)


# --------------------------------------------------------------------------------------------
# The server
# --------------------------------------------------------------------------------------------


@contextlib.contextmanager
def launched(postgres: Any, on: str, traced: bool = False) -> Iterator[Any]:
    """A server whose reads of ``big`` its ``source`` answers, or the PostgreSQL ``engine`` from its
    copy, with one person who signs in. ``traced``: each statement has a span and metrics, as in a
    deployment that leaves telemetry on."""
    from tests.integration.worker_boot_harness import _config
    from tests.unit.test_bolt_answer import _table
    from tests.unit.test_http_graphql_adapter import _AUTH, _TRIPS_TABLE, _launched, _signed_in

    database = f"provisa_bolt_bench_{on}"
    sales = _config("127.0.0.1", postgres.port, database)["sources"][0]
    big = _table("fares-pg", "big", {"id": "integer", "score": "double", "label": "varchar"})
    env = {"PROVISA_ENGINE": "duckdb"}
    if on == "engine":
        big = {**big, "replicate": 0, "cache_ttl": 36_000}
        env = {
            "PROVISA_ENGINE": "pg",
            "PROVISA_ENGINE_URL": postgres.dsn(database),
            "PROVISA_MATERIALIZE_URL": postgres.dsn(database),
        }
    if traced:
        env["OTEL_SDK_DISABLED"] = "false"
    with _launched(
        postgres,
        database,
        env=env,
        setup=f"{_TRIPS_TABLE};{TABLE}",
        tables=(big,),
        app="tests.perf.bolt_reads_main:app",
        federation_engine="pg" if on == "engine" else "duckdb",
        sources=[sales, {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}],
        auth={**_AUTH, "default_role": ROLE},
    ) as boot:
        _signed_in(boot, PERSON, ROLE)
        yield boot


def told(
    boot: Any, *, keep: bool = True, lend: bool = True, stages: bool = False
) -> dict[str, Any]:
    from tests.unit.test_http_graphql_adapter import _connect, _send

    with _connect(boot) as sock:
        body = json.dumps({"keep": keep, "lend": lend, "stages": stages}).encode()
        answer = _send(sock, "PUT", "/test/reads", body, {})
    assert answer.status == 200, answer
    return json.loads(answer.body)


# --------------------------------------------------------------------------------------------
# A cell
# --------------------------------------------------------------------------------------------


def _shares(way: str, connections: int, raw: int) -> list[int]:
    """The connections of each client process; ``raw``: the most processes of a raw client."""
    most = 6 if way == "driver" else raw
    processes = min(most, connections if connections < 8 else most)
    return [connections // processes + (n < connections % processes) for n in range(processes)]


def measured(
    boot: Any,
    postgres: Any,
    way: str,
    connections: int,
    window_s: float,
    stages: bool = False,
    clients_most: int = 4,
) -> dict[str, Any]:
    """``connections`` clients ask one after another for ``window_s`` seconds."""
    import psutil

    from tests.perf.duckdb_engine_reads import family_cpu, host_cpu, process_cpu
    from tests.unit.test_http_graphql_adapter import _PASSWORD

    protocol = "pgwire" if way.startswith("pgwire") else "driver" if way == "driver" else "bolt"
    keep, lend = way != "bolt, by Python", way != "bolt, not lent"
    pid = told(boot, keep=keep, lend=lend)["pid"]
    asked = {
        "protocol": protocol,
        "port": boot.ports["pgwire" if protocol == "pgwire" else "bolt"],
        "password": _PASSWORD,
        "one_key": way.endswith("one key"),
        # The first answers on a connection are Python's.
        "warm": 6,
    }
    clients = [
        subprocess.Popen(
            [sys.executable, "-m", MODULE, "--client", json.dumps({**asked, "connections": n})],
            cwd=REPO,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for n in _shares(way, connections, clients_most)
    ]
    try:
        for each in clients:
            assert each.stdout is not None
            assert each.stdout.readline() == "ready\n", "a client did not get to ask"
        told(boot, keep=keep, lend=lend, stages=stages)
        postmaster = int((postgres.data / "postmaster.pid").read_text().split()[0])
        spent = {"server": process_cpu(pid), "pg": family_cpu(postmaster), "host": host_cpu}
        before = {name: of() for name, of in spent.items()}
        began = time.time()
        for each in clients:
            assert each.stdin is not None
            each.stdin.write(f"{began + window_s}\n")
            each.stdin.flush()
        said = [each.communicate(timeout=window_s + 120)[0] for each in clients]
        ran_s = time.time() - began
        used = {name: of() - before[name] for name, of in spent.items()}
        assert [each.returncode for each in clients] == [0] * len(clients)
    finally:
        for each in clients:
            each.kill()
            each.wait()
    counts = told(boot)
    took = sorted(t for each in said for (t,) in struct.iter_unpack("!f", base64.b64decode(each)))
    reads = len(took)
    cell = {
        "way": way,
        "connections": connections,
        "reads": reads,
        "per_s": round(reads / window_s),
        "server_ms": round(used["server"] * 1000 / reads, 3),
        "pg_ms": round(used["pg"] * 1000 / reads, 3),
        "half_ms": round(statistics.median(took) * 1000, 3),
        "p99_ms": round(took[int(reads * 0.99)] * 1000, 3),
        "kept": round(counts["pgwire" if protocol == "pgwire" else "bolt"] / reads, 3),
        "lent": round(counts["lent"] / reads, 3),
        "busy_cpus": round(used["host"] / ran_s, 1),
        "load": round(psutil.getloadavg()[0], 1),
    }
    if stages:
        cell["stages_ms"] = {
            name: round(s * 1000 / reads, 4) for name, (s, _) in sorted(counts["stages"].items())
        }
    if keep and protocol != "pgwire" and cell["kept"] < 0.9:
        cell["why"] = counts["why"]
    return cell


def summed(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each way at each count of connections: the median of its rounds, and their range of the
    processor time."""
    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for cell in cells:
        groups.setdefault((cell["on"], cell["way"], cell["connections"]), []).append(cell)
    said = []
    for (on, way, connections), of in groups.items():
        row: dict[str, Any] = {"on": on, "way": way, "connections": connections, "rounds": len(of)}
        for name in (
            "per_s",
            "server_ms",
            "pg_ms",
            "half_ms",
            "p99_ms",
            "kept",
            "lent",
            "busy_cpus",
        ):
            row[name] = statistics.median(cell[name] for cell in of)
        each = [cell["server_ms"] for cell in of]
        row["server_ms_range"] = [min(each), max(each)]
        said.append(row)
    return said


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--client", type=json.loads)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--window", type=float, default=3.0, help="seconds a cell is timed")
    parser.add_argument("--on", nargs="*", default=["source", "engine"])
    parser.add_argument("--ways", nargs="*", default=list(WAYS))
    parser.add_argument("--connections", nargs="*", type=int, default=list(CONNECTIONS))
    parser.add_argument(
        "--clients",
        type=int,
        default=4,
        help="the most processes of a raw client: more, when they and not the server set the rate",
    )
    parser.add_argument("--traced", action="store_true", help="with a span and metrics each")
    parser.add_argument("--stages", action="store_true")
    args = parser.parse_args()
    if args.client is not None:
        client(args.client)
        return
    if args.out is None:
        parser.error("--out is required")
    args.out.mkdir(parents=True, exist_ok=True)

    import psycopg

    import tests.conftest  # noqa: F401  # the test instance's own environment
    from tests import source_login
    from tests.embedded_pg import start_local_postgres

    cells: list[dict[str, Any]] = []
    split: list[dict[str, Any]] = []

    def say(cell: dict[str, Any], among: list[dict[str, Any]]) -> None:
        among.append(cell)
        print(json.dumps(cell), flush=True)

    postgres = start_local_postgres(fdws=True)
    try:
        with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
            for statement in source_login.create_statements("provisa"):
                conn.execute(statement.encode())
        for on in args.on:
            with launched(postgres, on, args.traced) as boot:
                for turn in range(args.rounds):
                    for connections in args.connections:
                        for way in args.ways:
                            cell = measured(
                                boot,
                                postgres,
                                way,
                                connections,
                                args.window,
                                clients_most=args.clients,
                            )
                            say({"on": on, "round": turn, **cell}, cells)
                if args.stages:
                    for connections in args.connections:
                        cell = measured(boot, postgres, "bolt", connections, args.window, True)
                        say({"on": on, "part": "stages", **cell}, split)
        for row in summed(cells):
            print(json.dumps({"part": "table", **row}), flush=True)
    finally:
        said = {"cells": cells, "table": summed(cells), "stages": split}
        (args.out / "results.json").write_text(json.dumps(said, indent=1))
        postgres.stop()


if __name__ == "__main__":
    main()
