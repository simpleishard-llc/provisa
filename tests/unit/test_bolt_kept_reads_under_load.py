# Copyright (c) 2026 Kenneth Stott
# Canary: d5b7e2c4-8f16-4a39-9c0d-73a1f64be852
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What holds of a kept Bolt read when many people who signed in read at once, by the messages of a
raw client and by the official Python driver, on a PostgreSQL source and on the PostgreSQL engine
(REQ-2404; docs/arch/bolt-adapter-design.md, section 11, job 7): access withdrawn ends every open
connection of who lost it within five seconds and no one else's, a request ends at its deadline
whatever its client does, and connections closed with rows left give everything back."""

# Requirements: REQ-2404, REQ-2194, REQ-1905, REQ-074

from __future__ import annotations

import collections
import contextlib
import json
import re
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from neo4j import GraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from provisa.bolt import messages as msg
from provisa.bolt.packstream import pack_message, unpack
from tests.embedded_pg import start_local_postgres
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_bolt_answer import _table
from tests.unit.test_bolt_answer import postgres as postgres  # noqa: PLC0414 -- its fixture
from tests.unit.test_bolt_kept_reads import (
    _MANY,
    _ONE,
    _counts,
    _keep,
    _made_kept,
    _reads_wait,
    _serving,
    _SignedIn,
    _whole,
)
from tests.unit.test_bolt_kept_reads import on as on  # noqa: PLC0414 -- its fixture
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PASSWORD,
    Records,
    _connect,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
)

#: The source's connections, as many as the engine's read pool has.
_POOL = 10
#: Rows a client that stops reading cannot be sent whole, nor PostgreSQL send whole to a server that
#: stops: far more bytes than the sockets between hold.
_WIDE_ROWS = 24_000
_WIDE_SETUP = (
    "CREATE TABLE public.wide AS SELECT n AS id, repeat(md5(n::text), 128) AS label "
    f"FROM generate_series(1, {_WIDE_ROWS}) n",
    "ALTER TABLE public.wide ADD PRIMARY KEY (id)",
)
_WIDE = "MATCH (w:Wide) RETURN w.id AS id, w.label AS label ORDER BY id"


@pytest.fixture(scope="module")
def database(on) -> str:
    return f"provisa_bolt_load_{on}"


@pytest.fixture(scope="module")
def loaded(postgres, on, database) -> Iterator[WorkerBoot]:
    with _serving(
        postgres,
        on,
        database,
        pool_max=_POOL,
        setup=_WIDE_SETUP,
        also=[_table("fares-pg", "wide", {"id": "integer", "label": "varchar"})],
        auth={**_AUTH, "default_role": "analyst"},
    ) as boot:
        _signed_in(boot, "load-admin", "org_admin")  # held to no row limit
        yield boot


#: Of the pool's connections, how many large answers may keep one while their clients take the rows.
_HALF = _POOL // 2


def _comes(boot: WorkerBoot, holds: Callable[[], bool], within: float = 60) -> None:
    """Wait until ``holds``; or say where the server's connections are."""
    deadline = time.monotonic() + within
    while not holds():
        if time.monotonic() > deadline:
            with _connect(boot) as sock:
                where = json.loads(_send(sock, "GET", "/test/where", b"", {}).body)
            told = "\n\n".join(f"{count} connections:\n{at}" for at, count in where)
            raise AssertionError(f"not within {within:g} s; the server's are at\n{told}")
        time.sleep(0.05)


def _all_kept(boot: WorkerBoot, more_than: int, within: float = 60) -> None:
    """Wait until more than ``more_than`` RUNs in a row were answered from a kept read and none by
    Python, however few a second the machine answers. A write of anyone's access has every open
    session sign in again, and Python answers each one's next RUN (REQ-2404): the people a test
    makes are such writes, and a worker reads of them up to a second later."""
    in_a_row, seen = 0, []
    deadline = time.monotonic() + within
    while in_a_row <= more_than:
        assert time.monotonic() < deadline, (more_than, seen[-20:], _state(boot)["why"])
        time.sleep(0.1)
        seen.append(_counts(boot, True))
        in_a_row = 0 if "pythons" in seen[-1] else in_a_row + seen[-1].get("kept", 0)


def _faults(boot: WorkerBoot) -> str:
    """The last faults the server logged, each with its traceback."""
    return "\n".join(at[-2500:] for at in boot.log_text().split("Traceback (most")[1:][-3:])


def _driver(boot: WorkerBoot, name: str) -> Any:
    return GraphDatabase.driver(
        f"bolt://127.0.0.1:{boot.ports['bolt']}",
        auth=(name, _PASSWORD),
        max_connection_pool_size=1,
        connection_acquisition_timeout=30,
        max_transaction_retry_time=0,
    )


# -- access withdrawn -----------------------------------------------------------------------------


class _Reader:
    """One connection that reads a row by key again and again, until it is refused or told to stop.
    What it was given, and when its last answered read was asked."""

    def __init__(self, ask: Callable[[int], Any]) -> None:
        self._ask = ask
        self.answered = 0
        self.last_asked = 0.0
        self.wrong: list[Any] = []
        self.refused: BaseException | None = None

    def read(self, stop: threading.Event) -> None:
        while not stop.is_set():
            key = 1 + self.answered % 2500
            asked = time.monotonic()
            try:
                row = self._ask(key)
            except (_Refused, ConnectionError, Neo4jError, DriverError) as refused:
                self.refused = refused
                return
            if row != [key, f"row {key}"]:
                self.wrong.append((key, row))
            self.last_asked = asked
            self.answered += 1


class _Refused(Exception):
    pass


def _raw_ask(client: _SignedIn) -> Callable[[int], Any]:
    def ask(key: int) -> Any:
        try:
            (ran,) = client.said(msg.RUN, _ONE, {"id": key}, {})
            if ran[1] != msg.SUCCESS:
                raise _Refused(ran)
            *records, end = client.said(msg.PULL, {"n": 1000})
        except AssertionError as closed:
            if "the server closed the connection" not in str(closed):
                raise
            raise _Refused("closed") from closed
        if end[1] != msg.SUCCESS:
            raise _Refused(end)
        return [value for record in records for value in unpack(record[2:])]

    return ask


def _driver_ask(session: Any) -> Callable[[int], Any]:
    return lambda key: list(session.run(_ONE, id=key).single(strict=True))


@pytest.mark.parametrize(
    "gone",
    [
        "DELETE FROM user_role_assignments WHERE user_id = '{0}'",
        "UPDATE public.local_users SET is_active = false WHERE id = '{0}'",
    ],
    ids=["grant", "account"],
)
def test_access_withdrawn_under_load_ends_every_connection_of_who_lost_it(loaded, gone):
    """No read asked five seconds after the change is answered, on any of their connections, nor is
    the rest of an answer they had begun to take; those of a colleague go on, each answer right."""
    kind = gone.split()[0].lower()
    leaver, stayer = f"load-leaver-{kind}", f"load-stayer-{kind}"
    for name in (leaver, stayer):
        _signed_in(loaded, name, "analyst")
        # Their graph session is begun by one statement, before the load.
        with _SignedIn(loaded, name, (5, 4)) as first:
            assert _raw_ask(first)(1) == [1, "row 1"]
    _keep(loaded, True)
    stop = threading.Event()
    with contextlib.ExitStack() as stack:
        stack.callback(stop.set)
        half_read = stack.enter_context(_SignedIn(loaded, leaver, (5, 4)))
        _made_kept(loaded, half_read, _MANY)
        readers: dict[str, list[_Reader]] = {leaver: [], stayer: []}
        for name, those in readers.items():
            for _ in range(24):
                client = stack.enter_context(_SignedIn(loaded, name, (5, 4)))
                those.append(_Reader(_raw_ask(client)))
            for _ in range(8):
                session = stack.enter_context(stack.enter_context(_driver(loaded, name)).session())
                those.append(_Reader(_driver_ask(session)))
        everyone = [reader for those in readers.values() for reader in those]
        threads = [threading.Thread(target=reader.read, args=(stop,)) for reader in everyone]
        stack.callback(lambda: [thread.join(60) for thread in threads])
        stack.callback(stop.set)
        for thread in threads:
            thread.start()
        _comes(loaded, lambda: all(r.answered >= 10 or r.refused for r in everyone))
        assert [reader.refused for reader in everyone] == [None] * len(everyone), _faults(loaded)
        assert half_read.said(msg.RUN, _MANY, {}, {})[-1][1] == msg.SUCCESS
        assert len(half_read.said(msg.PULL, {"n": 10})) == 11
        _keep(loaded, True)
        # The load is on the kept read when the access goes.
        _all_kept(loaded, len(everyone))

        _write(loaded, gone.format(leaver))
        saved = time.monotonic()
        _comes(loaded, lambda: all(reader.refused for reader in readers[leaver]))
        time.sleep(max(0.0, saved + 5 - time.monotonic()))
        try:
            (rest, *_) = half_read.said(msg.PULL, {"n": -1})
            assert rest[1] == msg.FAILURE, rest
        except (AssertionError, ConnectionError) as closed:
            if isinstance(closed, AssertionError):
                assert "the server closed the connection" in str(closed)  # noqa: PT017
        then = [reader.answered for reader in readers[stayer]]
        _keep(loaded, True)
        _all_kept(loaded, len(then))  # a colleague's reads are the kept one's still
        _comes(
            loaded,
            lambda: all(
                reader.answered > before or reader.refused
                for reader, before in zip(readers[stayer], then, strict=True)
            ),
        )
        _keep(loaded, False)
    late = [reader.last_asked - saved for reader in readers[leaver]]
    assert max(late) < 5, sorted(late)
    assert [reader.refused for reader in readers[stayer]] == [None] * len(then)
    assert all(
        reader.answered > before for reader, before in zip(readers[stayer], then, strict=True)
    )
    assert [reader.wrong for reader in everyone] == [[]] * len(everyone)


# -- a connection closed with rows left -----------------------------------------------------------


def _begun(postgres: Any, database: str) -> list[tuple[str, str, str]]:
    """The statements of clients that read ``wide`` and have not ended: whose each is, its state and
    its text. The server's own vacuum of the table names it too and is no client's."""
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        return conn.execute(
            "SELECT backend_type, state, query FROM pg_stat_activity "
            "WHERE datname = current_database() AND backend_type = 'client backend' "
            "AND state <> 'idle' AND query LIKE '%wide%' AND pid <> pg_backend_pid()"
        ).fetchall()


def _all_end(postgres: Any, database: str, within: float = 20) -> None:
    """Wait until no client's statement reads ``wide``; or say which do."""
    deadline = time.monotonic() + within
    while begun := _begun(postgres, database):
        assert time.monotonic() < deadline, begun
        time.sleep(0.05)


def test_only_a_clients_statement_is_taken_for_a_read_that_has_not_ended():
    """The server vacuums a table that was just filled, and lists the worker that does as active on
    a statement that names the table. Here one is kept at it while a client's read is not over."""
    with contextlib.ExitStack() as stack:
        pg = start_local_postgres(settings={"autovacuum_naptime": "1s"})
        stack.callback(pg.stop)
        watch = stack.enter_context(psycopg.connect(pg.dsn(), autocommit=True))
        database = watch.info.dbname
        # It sleeps after each page it reads, and starts for any row inserted.
        watch.execute(
            "CREATE TABLE wide (id integer, label text) WITH (autovacuum_vacuum_cost_limit = 1, "
            "autovacuum_vacuum_cost_delay = 100, autovacuum_vacuum_insert_threshold = 0, "
            "autovacuum_vacuum_insert_scale_factor = 0)"
        )
        watch.execute("INSERT INTO wide SELECT n, repeat('x', 500) FROM generate_series(1, 5000) n")

        def vacuumed() -> bool:
            return bool(
                watch.execute(
                    "SELECT FROM pg_stat_activity WHERE backend_type = 'autovacuum worker' "
                    "AND state = 'active' AND query LIKE '%wide%'"
                ).fetchall()
            )

        _until(vacuumed)
        assert _begun(pg, database) == []
        reader = stack.enter_context(psycopg.connect(pg.dsn()))
        read = "SELECT id FROM wide LIMIT 1"
        reader.execute(read)  # its transaction is open still
        begun = [("client backend", "idle in transaction", read)]
        assert _begun(pg, database) == begun
        with pytest.raises(AssertionError, match=re.escape(read)):
            _all_end(pg, database, within=0)
        assert vacuumed(), "the vacuum ended before the client's read was looked for"


def _framed(tag: int, *fields: Any) -> bytes:
    packed = pack_message(tag, *fields)
    return struct.pack("!H", len(packed)) + packed + b"\0\0"


def _abandoned(client: _SignedIn, how: str) -> None:
    """Begin to read ``wide`` and leave with rows left."""
    assert client.said(msg.RUN, _WIDE, {}, {})[-1][1] == msg.SUCCESS
    if how == "ten taken":
        assert len(client.said(msg.PULL, {"n": 10})) == 11
    elif how == "while they are sent":
        client._sock.sendall(_framed(msg.PULL, {"n": -1}))
        assert client._file.read(2)
    if how != "none taken":
        # A process that dies: the connection is reset, with no FIN and no GOODBYE.
        client._sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


_LEFT = ("none taken", "ten taken", "while they are sent")


def test_connections_closed_with_rows_left_give_everything_back(loaded, postgres, database):
    """More of them than may keep a connection, three times over. Each one's audit record says
    how many rows it was given (REQ-074); as many large answers can be begun after as before."""

    def held_by_large_answers() -> list[tuple[str, str, str]]:
        with contextlib.ExitStack() as stack:
            for _ in range(_HALF + 1):
                client = stack.enter_context(_SignedIn(loaded, "load-admin", (5, 4)))
                _made_kept(loaded, client, _ONE, id=1)
                assert client.said(msg.RUN, _WIDE, {}, {})[-1][1] == msg.SUCCESS
                assert len(client.said(msg.PULL, {"n": 10})) == 11
            return _begun(postgres, database)

    with _SignedIn(loaded, "load-admin", (5, 4)) as client:
        _made_kept(loaded, client, _WIDE)
    before = held_by_large_answers()
    _all_end(postgres, database)
    assert len(before) == _HALF, before  # half of the pool waits for clients, and no more
    for _ in range(3):
        records = Records(loaded)
        with contextlib.ExitStack() as stack:
            clients = []
            for _ in range(_HALF + 1):
                clients.append(stack.enter_context(_SignedIn(loaded, "load-admin", (5, 4))))
                # The first answer to a connection is Python's: it is asked another read.
                _made_kept(loaded, clients[-1], _ONE, id=1)
            _until(lambda: len(records.rest()) >= len(clients))  # noqa: B023 -- called here
            records.settled()
            _keep(loaded, True)
            for n, client in enumerate(clients):
                _abandoned(client, _LEFT[n % 3])
            assert _keep(loaded, True) == len(clients), _state(loaded)["why"]
        _all_end(postgres, database)
        given = [record["row_count"] for record in records.take(len(clients))]
        counted = collections.Counter(given)
        assert counted[0] >= len(clients) // 3
        assert counted[10] == len(clients) // 3
        assert max(given) < _WIDE_ROWS
    after = held_by_large_answers()
    assert len(after) == _HALF, after
    _all_end(postgres, database)
    with _SignedIn(loaded, "load-admin", (5, 4)) as client:
        _made_kept(loaded, client, _WIDE)
        _, rows, _ = _whole(client, _WIDE, {})
        assert _keep(loaded, False) == 1
        assert [unpack(row[2:])[0] for row in rows] == list(range(1, _WIDE_ROWS + 1))


def test_the_driver_leaves_an_answer_half_read(loaded, postgres, database):
    """By ``consume``, by the end of its session, and by closing the driver."""
    _keep(loaded, True)
    with _SignedIn(loaded, "load-admin", (5, 4)) as client:
        _made_kept(loaded, client, _WIDE)
    for how in ("consumed", "session closed", "driver closed"):
        with _driver(loaded, "load-admin") as driver:
            session = driver.session(fetch_size=10)
            for _ in range(3):
                session.run(_ONE, id=1).consume()
            _keep(loaded, True)
            result = session.run(_WIDE)
            assert [next(result)["id"] for _ in range(5)] == [1, 2, 3, 4, 5]
            assert _keep(loaded, True) == 1, _state(loaded)["why"]
            if how == "consumed":
                result.consume()
            elif how == "session closed":
                session.close()
            if how != "driver closed":
                _all_end(postgres, database)
                with driver.session() as again:
                    assert again.run(_ONE, id=7).single(strict=True)["label"] == "row 7"
            session.close()
        _all_end(postgres, database)
    _keep(loaded, False)


# -- the deadline ---------------------------------------------------------------------------------


@contextlib.contextmanager
def _timeout(boot: WorkerBoot, seconds: int) -> Iterator[None]:
    _set(boot, limits__request_timeout=seconds)
    try:
        yield
    finally:
        _set(boot, limits__request_timeout=None)


def test_each_of_many_reads_ends_at_its_deadline(loaded, on):
    """Twice as many as the pool has connections: half wait for the table, half for a connection.
    Each is told so, no statement runs on, and the next read of each is right."""
    told: list[tuple[float, bytes]] = []
    with contextlib.ExitStack() as stack:
        clients = [
            stack.enter_context(_SignedIn(loaded, "load-admin", (5, 4))) for _ in range(2 * _POOL)
        ]
        with _timeout(loaded, 2):
            for client in clients:
                _made_kept(loaded, client, _ONE, id=1)

            def ask(client: _SignedIn) -> None:
                began = time.monotonic()
                answer = client.said(msg.RUN, _ONE, {"id": 3}, {})[-1]
                told.append((time.monotonic() - began, answer))

            with _reads_wait(loaded, on) as waiting:
                threads = [threading.Thread(target=ask, args=(client,)) for client in clients]
                for thread in threads:
                    thread.start()
                _until(lambda: waiting() > 0)
                for thread in threads:
                    thread.join(60)
                _until(lambda: waiting() == 0)
        assert len(told) == len(clients)
        for took, answer in told:
            assert answer[1] == msg.FAILURE and b"TransactionTimedOut" in answer, answer
            assert 1.5 < took < 10
        for client in clients:
            assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
            _, (row,), _ = _whole(client, _ONE, {"id": 3})
            assert unpack(row[2:]) == [3, "row 3"]
    _keep(loaded, False)


@pytest.mark.parametrize("how", ["stops reading", "asks for no more"])
def test_an_answer_its_client_leaves_waiting_ends_at_its_deadline(loaded, postgres, database, how):
    """The client says nothing and does not close: its connection to the source is given back all
    the same, and it is told of the deadline once it goes on."""
    with _timeout(loaded, 3), _SignedIn(loaded, "load-admin", (5, 4)) as client:
        _made_kept(loaded, client, _WIDE)
        assert client.said(msg.RUN, _WIDE, {}, {})[-1][1] == msg.SUCCESS
        if how == "stops reading":
            client._sock.sendall(_framed(msg.PULL, {"n": -1}))
        else:
            assert len(client.said(msg.PULL, {"n": 10})) == 11
        assert _keep(loaded, True) == 1, _state(loaded)["why"]
        begun = _begun(postgres, database)
        assert len(begun) == 1, begun
        _all_end(postgres, database)
        if how == "stops reading":
            while size := struct.unpack("!H", client._head())[0]:
                said = client._file.read(size)
                while more := struct.unpack("!H", client._head())[0]:
                    said += client._file.read(more)
                if said[1] != msg.RECORD:
                    break
        else:
            said = client.said(msg.PULL, {"n": -1})[-1]
        assert said[1] == msg.FAILURE and b"TransactionTimedOut" in said, said[:300]
        assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
        assert _whole(client, _ONE, {"id": 5})[1]
    _keep(loaded, False)
