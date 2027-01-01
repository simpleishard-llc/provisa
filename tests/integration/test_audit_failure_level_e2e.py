# Copyright (c) 2026 Kenneth Stott
# Canary: 3a96e0d4-58b1-4c7f-a2e9-6d10b7f4583c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement does when its audit record cannot be saved, on a real server (REQ-2410).

One deployment at each level, over a PostgreSQL source, its audit queue cut to a few records
(small_audit_queue_app). The audit store is taken away under it two ways: ``down``, every insert
into its tables fails as a lost connection does, and ``hanging``, the tables are locked so an
insert never answers. Every protocol reads and writes meanwhile. A write is judged on the rows at
the source.

The crash tests end the server with SIGKILL while a statement runs, and between its commit at the
source and its outcome."""

# Requirements: REQ-2410

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.sse_subscription import open_subscription
from tests.integration.test_approval_hook_every_transport import _READERS, _sql
from tests.integration.test_replica_reads_audited_e2e import _grpc
from tests.integration.test_row_filter_every_transport import _http, _pgwire as _read_pgwire
from tests.integration.test_write_admission_every_surface import _ALL as _WRITERS
from tests.integration.test_write_admission_every_surface import _SURFACES, _pgwire
from tests.integration.worker_boot_harness import WorkerBoot, _config, _group_members

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "org_admin"
_SEED = [(1, "east"), (2, "west"), (3, "east"), (4, "west")]
_IDS = {1, 2, 3, 4}
_REFUSED = "the statement was not run: its audit record"
_SEVERAL = (
    "DELETE FROM sales.orders WHERE id = 61; "
    "INSERT INTO sales.orders (id, region) VALUES (60, 'north'); "
    "INSERT INTO sales.orders (id, region) VALUES (61, 'north'); "
    "DELETE FROM sales.orders WHERE id = 60"
)
_TABLES = ("query_audit_start", "query_audit_log", "query_audit_gap")
#: The readers of tests that need a view this deployment does not declare are left to them.
_READS = {name: read for name, read in _READERS.items() if name != "sql_http_view"}


class _Deployment:
    """A server at one level, and its audit store as the test reads it and takes it away."""

    def __init__(
        self, level: str, app: str = "tests.integration.small_audit_queue_app:app"
    ) -> None:
        self.level = level
        base = _config(_PG_HOST, _PG_PORT, "unused")
        orders = base["tables"][0]
        orders["columns"][0]["is_primary_key"] = True
        orders["write_grants"] = config_write_grants([_ROLE], ["id", "region"])
        self.files = Path(tempfile.mkdtemp(prefix="provisa-audit-files-"))
        # REQ-1660: a column declared INT8 is read by the engine alone.
        self.on_file("CREATE TABLE parcels (id INT8 PRIMARY KEY, region text)")
        self.on_file(f"INSERT INTO parcels VALUES {', '.join(map(str, _SEED))}")
        columns = [{k: v for k, v in c.items() if k != "write_grants"} for c in orders["columns"]]
        columns[1]["visible_to"] = [_ROLE]  # the analyst's read of it is a denial
        parcels = {
            "source_id": "files",
            "domain_id": "sales",
            "schema": "default",
            "table": "parcels",
            "columns": columns,
        }
        files = {"id": "files", "type": "sqlite", "path": str(self.files / "parcels.sqlite")}
        self.boot = WorkerBoot(
            1,
            pg_host=_PG_HOST,
            pg_port=_PG_PORT,
            app=app,
            extra_config={
                "sources": [*base["sources"], files],
                "tables": [orders, parcels],
            },
            env={
                "PROVISA_REDIRECT_ENABLED": "false",
                "PROVISA_PUBLIC_URL": "http://audit.test",
                "PROVISA_AUDIT_FAILURE_LEVEL": level,
            },
        )
        base["sources"][0]["database"] = self.boot.database  # the launch's own, named by the boot
        self.boot.create_database()
        self.engine = sa.create_engine(self.boot.url, isolation_level="AUTOCOMMIT")
        try:
            self.start()
            self.schema = self.rows(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = 'query_audit_log' AND table_schema LIKE 'org%'"
            )[0][0]
        except BaseException:
            self.close()
            raise

    def start(self) -> None:
        self.boot.start()
        self.boot.wait_all_ready(timeout=300)

    def close(self) -> None:
        self.engine.dispose()
        self.boot.cleanup()
        shutil.rmtree(self.files)

    def kill(self) -> None:
        """SIGKILL every process of the launch."""
        assert self.boot._proc is not None  # noqa: SLF001
        for pid in _group_members(self.boot._proc.pid):  # noqa: SLF001
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        self.boot.stop()

    def rows(self, sql: str, **values: Any) -> list[tuple]:
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(sa.text(sql), values)]

    def run(self, sql: str) -> None:
        with self.engine.connect() as conn:
            conn.execute(sa.text(sql))

    def on_file(self, sql: str) -> None:
        with contextlib.closing(sqlite3.connect(self.files / "parcels.sqlite")) as conn, conn:
            conn.execute(sql)

    def reset(self) -> None:
        self.run("DELETE FROM public.orders")
        self.run("INSERT INTO public.orders VALUES (1,'east'),(2,'west'),(3,'east'),(4,'west')")

    def source(self) -> list[tuple]:
        return self.rows("SELECT id, region FROM public.orders ORDER BY id")

    def logged(self) -> int:
        return self.rows(f'SELECT count(*) FROM "{self.schema}".query_audit_log')[0][0]

    def started(self) -> int:
        return self.rows(f'SELECT count(*) FROM "{self.schema}".query_audit_start')[0][0]

    def newest_route(self) -> str | None:
        """The route of the last statement in the log."""
        rows = self.rows(
            f'SELECT route FROM "{self.schema}".query_audit_log ORDER BY id DESC LIMIT 1'
        )
        return rows[0][0] if rows else None

    def missing(self) -> int:
        return self.rows(f'SELECT coalesce(sum(missing), 0) FROM "{self.schema}".query_audit_gap')[
            0
        ][0]

    def unknown(self) -> list[int]:
        """The statements whose outcome is not in the log."""
        return [
            i
            for (i,) in self.rows(
                f'SELECT s.id FROM "{self.schema}".query_audit_start s WHERE NOT EXISTS '
                f'(SELECT 1 FROM "{self.schema}".query_audit_log l WHERE l.id = s.id) ORDER BY 1'
            )
        ]

    def settled(self) -> tuple[int, int]:
        """The log's rows and the records its gap entries count, once neither grows any more."""
        last, since = (self.logged(), self.missing()), time.monotonic()
        ends = since + 60
        while time.monotonic() - since < 3 and time.monotonic() < ends:
            time.sleep(0.25)
            now = (self.logged(), self.missing())
            if now != last:
                last, since = now, time.monotonic()
        return last

    @contextlib.contextmanager
    def down(self) -> Iterator[None]:
        """Every insert into the audit store fails as one on a lost connection does."""
        self.run(
            f'CREATE OR REPLACE FUNCTION "{self.schema}".gone() RETURNS trigger LANGUAGE plpgsql '
            "AS $$ BEGIN RAISE EXCEPTION 'the audit store is gone' USING ERRCODE = '08006'; END $$"
        )
        for table in _TABLES:
            self.run(
                f'CREATE TRIGGER gone BEFORE INSERT ON "{self.schema}".{table} '
                f'EXECUTE FUNCTION "{self.schema}".gone()'
            )
        try:
            yield
        finally:
            for table in _TABLES:
                self.run(f'DROP TRIGGER gone ON "{self.schema}".{table}')

    @contextlib.contextmanager
    def locked(self, *tables: str) -> Iterator[None]:
        """No statement on ``tables`` answers until this ends."""
        engine = sa.create_engine(self.boot.url)
        try:
            with engine.connect() as conn, conn.begin():
                conn.execute(sa.text(f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE"))
                yield
        finally:
            engine.dispose()

    def hanging(self) -> contextlib.AbstractContextManager[None]:
        return self.locked(*(f'"{self.schema}".{table}' for table in _TABLES))

    def warnings(self) -> list[str]:
        health = self.boot.health()
        assert health is not None
        return [w["code"] for w in health["warnings"] or []]


def _deployed(level: str) -> Iterator[_Deployment]:
    deployment = _Deployment(level)
    try:
        yield deployment
    finally:
        deployment.close()


@pytest.fixture(scope="module")
def _best_effort() -> Iterator[_Deployment]:
    yield from _deployed("best_effort")


@pytest.fixture(scope="module")
def _guaranteed() -> Iterator[_Deployment]:
    yield from _deployed("guaranteed")


@pytest.fixture
def best_effort(_best_effort: _Deployment) -> _Deployment:
    _best_effort.reset()
    return _best_effort


@pytest.fixture
def guaranteed(_guaranteed: _Deployment) -> _Deployment:
    _guaranteed.reset()
    # A test that failed with the store away leaves the server refusing until it tries it again.
    _until(
        lambda: _told(lambda: _read_pgwire(_guaranteed.boot, _ROLE)) is None, "it serves nothing"
    )
    return _guaranteed


def _until(holds: Callable[[], bool], said: str, seconds: float = 60.0) -> None:
    ends = time.monotonic() + seconds
    while not holds():
        assert time.monotonic() < ends, said
        time.sleep(0.05)


def _told(ask: Callable[[], Any]) -> str | None:
    """What the caller is told when ``ask`` is refused; None when it is answered."""
    try:
        answer = ask()
    except Exception as exc:  # noqa: BLE001 -- each client's own error type
        told = [str(exc), repr(exc)]
        if hasattr(exc, "read"):
            told.append(exc.read().decode())  # pyright: ignore[reportAttributeAccessIssue]
        return " ".join(told)
    if isinstance(answer, tuple):  # a writer's (accepted, what it answered)
        accepted, text = answer
        return None if accepted else text
    return None


# --- Best effort ----------------------------------------------------------------------------------


@pytest.mark.parametrize("reader", list(_READS))
def test_reads_are_answered_while_the_store_is_down_and_the_log_counts_what_it_lacks(
    best_effort, reader
):
    read = _READS[reader]
    for _ in range(3):  # its plan is kept, and its answer cached where it opts in
        assert read(best_effort.boot, _ROLE) == _IDS
    before = sum(best_effort.settled())
    for _ in range(5):
        assert read(best_effort.boot, _ROLE) == _IDS
    after = sum(best_effort.settled())
    each, rest = divmod(after - before, 5)
    assert each >= 1 and rest == 0  # the records one such request leaves
    gaps = best_effort.missing()
    with best_effort.down():
        begun = time.monotonic()
        for _ in range(15):
            assert read(best_effort.boot, _ROLE) == _IDS
        assert time.monotonic() - begun < 60
        assert "audit_records_missing" in best_effort.warnings()
    logged = best_effort.settled()
    assert best_effort.missing() > gaps
    assert sum(logged) - after == 15 * each  # written, or counted by a gap entry: none unsaid
    assert "audit_records_missing" not in best_effort.warnings()


def test_what_the_compiled_adapter_answers_is_dropped_and_counted_too(best_effort):
    """A read the adapter keeps is answered without Python, and its records drop in Rust."""

    def ask() -> None:
        status, body = _http(
            best_effort.boot, _ROLE, "POST", "/data/graphql", {"query": "{ s__orders { id } }"}
        )
        assert status == 200, body

    def served() -> int:
        return json.loads(_http(best_effort.boot, _ROLE, "GET", "/test/state")[1])["served"]

    def kept() -> bool:
        before = served()
        ask()
        return served() == before + 1

    _until(kept, "the adapter never answered the read")
    first = sum(best_effort.settled())
    ask()
    before = sum(best_effort.settled())
    each = before - first  # the records one such request leaves
    assert each >= 1
    gaps = best_effort.missing()
    begun = served()
    with best_effort.down():
        for _ in range(30):
            ask()
        assert served() - begun == 30
        # Told at once, as of a read Python answers: not once the writer takes the adapter's count.
        assert "audit_records_missing" in best_effort.warnings()
    assert sum(best_effort.settled()) == before + 30 * each
    assert best_effort.missing() > gaps


@pytest.mark.parametrize("writer", _WRITERS)
def test_writes_are_made_while_the_store_hangs(best_effort, writer):
    before = best_effort.missing()
    with best_effort.hanging():
        for n in range(15):
            assert (
                _told(lambda n=n: _SURFACES[writer].insert(best_effort.boot, _ROLE, 100 + n, "n"))
                is None
            )
        assert len(best_effort.source()) == len(_SEED) + 15
    best_effort.settled()
    assert best_effort.missing() > before
    assert "ALERT" in best_effort.boot.log_text()


def test_every_statement_of_a_request_runs_while_the_store_is_down(best_effort):
    before = sum(best_effort.settled())
    with best_effort.down():
        for _ in range(10):
            with _pgwire(best_effort.boot, _ROLE) as conn:
                conn.execute(_SEVERAL)
        assert (60, "north") not in best_effort.source()
        assert (61, "north") in best_effort.source()
    assert sum(best_effort.settled()) == before + 40


def test_a_gap_entry_says_when_and_reads_through_the_ops_domain(best_effort):
    with best_effort.down():
        for _ in range(30):
            _sql(best_effort.boot, _ROLE, "SELECT id FROM sales.orders")
    best_effort.settled()
    status, body = _http(
        best_effort.boot,
        _ROLE,
        "POST",
        "/data/sql",
        {"sql": "SELECT missing, started_at, ended_at FROM ops.query_audit_gap ORDER BY id DESC"},
    )
    assert status == 200, body
    newest = json.loads(body)["data"]["sql"][0]
    assert newest["missing"] >= 1 and newest["started_at"] <= newest["ended_at"]


# --- Guaranteed -----------------------------------------------------------------------------------


@pytest.mark.parametrize("reader", list(_READS))
def test_every_read_is_recorded_before_it_is_answered_or_is_refused(guaranteed, reader):
    read = _READS[reader]
    for _ in range(3):
        started = guaranteed.started()
        assert read(guaranteed.boot, _ROLE) == _IDS
        assert guaranteed.started() > started  # the answer is out: its record is there
    with guaranteed.down():
        told = _told(lambda: read(guaranteed.boot, _ROLE))
        assert told is not None and _REFUSED in told, told
    _until(lambda: _told(lambda: read(guaranteed.boot, _ROLE)) is None, "it never ran again")
    guaranteed.settled()
    assert guaranteed.missing() == 0


@pytest.mark.parametrize("writer", _WRITERS)
def test_no_write_reaches_the_source_without_its_record(guaranteed, writer):
    write = _SURFACES[writer].insert
    started = guaranteed.started()
    assert _told(lambda: write(guaranteed.boot, _ROLE, 50, "north")) is None
    assert guaranteed.started() > started
    before = guaranteed.source()
    with guaranteed.down():
        told = _told(lambda: write(guaranteed.boot, _ROLE, 51, "north"))
        assert told is not None and _REFUSED in told, told
        assert guaranteed.source() == before
    _until(
        lambda: _told(lambda: write(guaranteed.boot, _ROLE, 51, "north")) is None,
        "it never ran again",
    )
    assert (51, "north") in guaranteed.source()


def test_each_statement_of_a_request_has_a_record_of_its_own(guaranteed):
    started = guaranteed.started()
    with _pgwire(guaranteed.boot, _ROLE) as conn:
        conn.execute(_SEVERAL)
    assert guaranteed.started() == started + 4


def test_no_statement_of_a_request_runs_while_the_store_is_down(guaranteed):
    before = guaranteed.source()
    with guaranteed.down():
        with _pgwire(guaranteed.boot, _ROLE) as conn:
            told = _told(lambda: conn.execute(_SEVERAL))
        assert told is not None and _REFUSED in told, told
        assert guaranteed.source() == before


def test_a_store_lost_inside_a_request_stops_it_at_the_next_statement(guaranteed):
    """What ran before the store went is recorded; what comes after it does not run."""
    with _pgwire(guaranteed.boot, _ROLE) as conn:
        conn.execute("INSERT INTO sales.orders (id, region) VALUES (62, 'north')")
        with guaranteed.down():
            told = _told(
                lambda: conn.execute("INSERT INTO sales.orders (id, region) VALUES (63, 'north')")
            )
            assert told is not None and _REFUSED in told, told
    ids = {order_id for order_id, _ in guaranteed.source()}
    assert 62 in ids and 63 not in ids


def test_requests_do_not_pile_up_behind_a_store_that_hangs(guaranteed):
    """The first wait out one commit's time together; from then on each is refused at once."""
    waited: list[float] = []

    def ask() -> None:
        begun = time.monotonic()
        told = _told(lambda: _sql(guaranteed.boot, _ROLE, "SELECT id FROM sales.orders"))
        assert told is not None and _REFUSED in told, told
        waited.append(time.monotonic() - begun)

    with guaranteed.hanging():
        first = [threading.Thread(target=ask) for _ in range(20)]
        for thread in first:
            thread.start()
        for thread in first:
            thread.join(60)
        assert len(waited) == 20 and max(waited) < 15, waited
        assert "audit_store_down" in guaranteed.warnings()
        waited.clear()
        for _ in range(20):
            ask()
        assert sorted(waited)[len(waited) // 2] < 1, waited
    _until(
        lambda: _told(lambda: _read_pgwire(guaranteed.boot, _ROLE)) is None, "it never ran again"
    )


class _Watched:
    """What the log says of the statements started since it was made."""

    def __init__(self, deployment: _Deployment) -> None:
        self.deployment = deployment
        self.unknown = set(deployment.unknown())
        self.last = self._newest()

    def _newest(self) -> int:
        return self.deployment.rows(
            f'SELECT coalesce(max(id), 0) FROM "{self.deployment.schema}".query_audit_start'
        )[0][0]

    def statuses(self) -> list[int]:
        """The outcome of every statement started since, once each has one."""
        _until(
            lambda: set(self.deployment.unknown()) <= self.unknown,
            "a statement that ended has no outcome in the log",
            30,
        )
        said = self.deployment.rows(
            f'SELECT l.status_code FROM "{self.deployment.schema}".query_audit_start s '
            f'JOIN "{self.deployment.schema}".query_audit_log l USING (id) WHERE s.id > :last',
            last=self.last,
        )
        return [status for (status,) in said]


@pytest.mark.parametrize("reader", list(_READS))
def test_every_read_that_is_served_gets_its_outcome(guaranteed, reader):
    for _ in range(2):  # the second from its kept plan, or the cache
        watched = _Watched(guaranteed)
        assert _READS[reader](guaranteed.boot, _ROLE) == _IDS
        assert set(watched.statuses()) == {200}


@pytest.mark.parametrize("writer", _WRITERS)
def test_every_write_gets_its_outcome_made_or_refused_by_the_source(guaranteed, writer):
    write = _SURFACES[writer].insert
    watched = _Watched(guaranteed)
    assert _told(lambda: write(guaranteed.boot, _ROLE, 80, "north")) is None
    assert set(watched.statuses()) == {200}
    before = guaranteed.source()
    watched = _Watched(guaranteed)
    assert _told(lambda: write(guaranteed.boot, _ROLE, 80, "south")) is not None  # its key is taken
    statuses = watched.statuses()
    assert statuses and 200 not in statuses
    assert guaranteed.source() == before


_FAILS = "SELECT CAST(region AS integer) AS n FROM sales.orders"


@pytest.mark.parametrize("surface", ["sql_http", "mcp", "pgwire", "pgwire_copy", "flight"])
def test_a_read_that_fails_gets_its_outcome(guaranteed, surface):
    def flight() -> None:
        import pyarrow.flight as fl

        client = fl.connect(f"grpc://127.0.0.1:{guaranteed.boot.ports['flight']}")
        try:
            ticket = fl.Ticket(json.dumps({"query": _FAILS, "role": _ROLE}).encode())
            client.do_get(ticket).read_all()
        finally:
            client.close()

    def copy() -> None:
        with _pgwire(guaranteed.boot, _ROLE) as conn, conn.cursor() as cur:
            with cur.copy(f"COPY ({_FAILS}) TO STDOUT") as out:
                list(out)

    ask: Callable[[], Any] = {
        "sql_http": lambda: _SURFACES["sql_http"]._send(guaranteed.boot, _ROLE, _FAILS),  # noqa: SLF001
        "mcp": lambda: _SURFACES["mcp"]._send(guaranteed.boot, _ROLE, _FAILS),  # noqa: SLF001
        "pgwire": lambda: _SURFACES["pgwire"]._send(guaranteed.boot, _ROLE, _FAILS),  # noqa: SLF001
        "pgwire_copy": copy,
        "flight": flight,
    }[surface]
    watched = _Watched(guaranteed)
    assert _told(ask) is not None
    statuses = watched.statuses()
    assert statuses and 200 not in statuses


@pytest.mark.parametrize("route", ["direct", "engine"])
def test_a_grpc_read_that_fails_before_its_first_row_gets_its_outcome(guaranteed, route):
    """What it reads is taken away under a statement both governance and the route accept: the
    table at its PostgreSQL source, which is read there, and at the file only the engine reads."""
    table = {"direct": "orders", "engine": "parcels"}[route]
    alter = {"direct": guaranteed.run, "engine": guaranteed.on_file}[route]
    assert _grpc(guaranteed.boot, table, False, _ROLE) == _IDS
    _until(lambda: guaranteed.newest_route() == route, f"the read did not go {route}")
    watched = _Watched(guaranteed)
    alter(f"ALTER TABLE {table} RENAME TO away")
    try:
        assert _told(lambda: _grpc(guaranteed.boot, table, False, _ROLE)) is not None
        statuses = watched.statuses()
    finally:
        alter(f"ALTER TABLE away RENAME TO {table}")
    assert statuses and 200 not in statuses


# --- the server is stopped in order ----------------------------------------------------------------


@pytest.fixture
def restarted() -> Iterator[_Deployment]:
    """A deployment of the test's own, which it stops and starts again."""
    yield from _deployed("best_effort")


@pytest.mark.parametrize("away", ["down", "hanging"])
def test_a_gap_open_at_a_stop_is_in_the_log_after_the_restart(restarted, away):
    def denials() -> int:
        return restarted.rows(
            f'SELECT count(*) FROM "{restarted.schema}".query_audit_log WHERE status_code = 403'
        )[0][0]

    def denied() -> None:
        hidden = "SELECT region FROM sales.parcels"
        told = _told(lambda: _sql(restarted.boot, "analyst", hidden))
        assert told is not None and told.startswith("403"), told

    denied()
    _until(lambda: denials() == 1, "a denial has no row in the log")
    before = sum(restarted.settled())
    assert restarted.missing() == 0
    with getattr(restarted, away)():
        # First, while the queue has room: a denial is never dropped, so it waits for some.
        denied()
        for _ in range(30):
            _sql(restarted.boot, _ROLE, "SELECT id FROM sales.orders")
        begun = time.monotonic()
        restarted.boot.stop()
        assert time.monotonic() - begun < 19  # ended by itself, not killed
        kept = list((Path(restarted.boot.data_dir) / "audit-gaps").glob("*.json"))
        assert kept, restarted.boot.log_text()[-4000:]
    logged = restarted.logged()
    assert restarted.missing() == 0
    restarted.start()
    _sql(restarted.boot, _ROLE, "SELECT id FROM sales.orders")  # its org is served
    _until(lambda: restarted.missing() > 0, "the gap was never entered")
    rows, missing = restarted.settled()
    # The denial is there itself, once, and the gap does not count it.
    _until(lambda: denials() > 1, "the denial was never written")
    assert denials() == 2
    assert missing == before + 30 - logged
    assert rows > logged and not any(path.exists() for path in kept)


@pytest.mark.parametrize("away", ["down", "hanging"])
def test_a_server_killed_as_it_waits_for_an_open_stream_has_kept_its_records(restarted, away):
    """A stop waits for every open connection, and a subscription ends only with its client."""
    hidden = "SELECT region FROM sales.parcels"
    folder = Path(restarted.boot.data_dir) / "audit-gaps"

    def denials() -> int:
        return restarted.rows(
            f'SELECT count(*) FROM "{restarted.schema}".query_audit_log WHERE status_code = 403'
        )[0][0]

    def kept() -> tuple[int, int]:
        said = [json.loads(path.read_text()) for path in folder.glob("*.json")]
        return (
            sum(gap["missing"] for one in said for gap in one["gaps"]),
            sum(len(one["denials"]) for one in said),
        )

    url = f"http://127.0.0.1:{restarted.boot.ports['http']}/data/subscribe/orders"
    headers = {"X-Provisa-Role": _ROLE, "Accept": "text/event-stream"}
    with httpx.Client(timeout=120) as client, open_subscription(client, url, headers) as stream:
        assert stream.status_code == 200, stream.text
        before = sum(restarted.settled())
        assert restarted.missing() == 0 and denials() == 0
        with getattr(restarted, away)():
            told = _told(lambda: _sql(restarted.boot, "analyst", hidden))
            assert told is not None and told.startswith("403"), told
            for _ in range(30):
                _sql(restarted.boot, _ROLE, "SELECT id FROM sales.orders")
            server = restarted.boot._proc  # noqa: SLF001
            assert server is not None
            server.send_signal(signal.SIGTERM)
            _until(lambda: kept() == (30, 1), "the records were not kept", 10)
            time.sleep(3)
            assert server.poll() is None, "the server did not wait for the stream"
            assert kept() == (30, 1)
            restarted.kill()
    logged = restarted.logged()
    assert logged == before
    restarted.start()
    _sql(restarted.boot, _ROLE, "SELECT id FROM sales.orders")  # its org is served
    _until(lambda: denials() == 1 and restarted.missing() == 30, "they were never entered")
    restarted.settled()
    assert denials() == 1 and restarted.missing() == 30
    assert not list(folder.glob("*.json"))


# --- the process is killed --------------------------------------------------------------------------


@pytest.fixture
def crashed() -> Iterator[_Deployment]:
    """A deployment of the test's own, which it kills."""
    yield from _deployed("guaranteed")


def _insert_in_background(deployment: _Deployment, order_id: int) -> threading.Thread:
    def send() -> None:
        # The server is killed under it: whatever the client is told is not the test's.
        with contextlib.suppress(Exception):
            _http(
                deployment.boot,
                _ROLE,
                "POST",
                "/data/sql",
                {"sql": f"INSERT INTO sales.orders (id, region) VALUES ({order_id}, 'crash')"},
            )

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    return thread


def _reads_unknown(deployment: _Deployment, audit_ids: list[int]) -> None:
    """The log and its reports show the statements as started, outcome unknown."""
    for table in ("query_audit_log", "queries"):
        status, body = _http(
            deployment.boot,
            _ROLE,
            "POST",
            "/data/sql",
            {
                "sql": f"SELECT id, outcome, status_code, user_id FROM ops.{table} "
                "WHERE outcome = 'unknown' ORDER BY id"
            },
        )
        assert status == 200, body
        said = {row["id"]: row for row in json.loads(body)["data"]["sql"]}
        for audit_id in audit_ids:
            assert said[audit_id]["status_code"] is None and said[audit_id]["user_id"]


def test_a_process_killed_while_a_statement_runs_leaves_its_record(crashed):
    crashed.settled()
    before = crashed.started()
    with crashed.locked("public.orders"):
        sent = _insert_in_background(crashed, 70)
        _until(lambda: crashed.started() > before, "the start was not saved before the statement")
        time.sleep(0.5)  # it is at the source now, waiting for the lock
        crashed.kill()
        sent.join(30)
    unknown = crashed.unknown()
    assert len(unknown) == 1
    crashed.start()
    _reads_unknown(crashed, unknown)


def test_a_process_killed_after_the_sources_commit_leaves_its_record(crashed):
    crashed.settled()
    with crashed.locked(f'"{crashed.schema}".query_audit_log'):  # no outcome can be saved
        sent = _insert_in_background(crashed, 71)
        _until(lambda: (71, "crash") in crashed.source(), "the write never reached the source")
        crashed.kill()
        sent.join(30)
    assert (71, "crash") in crashed.source()
    unknown = crashed.unknown()
    assert len(unknown) == 1
    crashed.start()
    _reads_unknown(crashed, unknown)


# --- what each level costs ------------------------------------------------------------------------


def _measure(deployment: _Deployment, callers: int, each: int) -> dict[str, float]:
    """``callers`` pgwire connections, each running ``each`` reads by primary key."""
    took: list[float] = []

    def call() -> None:
        with _pgwire(deployment.boot, _ROLE) as conn:
            for n in range(each + 20):
                begun = time.perf_counter()
                conn.execute(
                    "SELECT region FROM sales.orders WHERE id = %s", (1 + n % 4,)
                ).fetchall()
                if n >= 20:  # its plan is kept by then
                    took.append(time.perf_counter() - begun)

    threads = [threading.Thread(target=call) for _ in range(callers)]
    begun = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - begun
    assert len(took) == callers * each
    took.sort()
    return {
        "callers": callers,
        "p50_ms": round(took[len(took) // 2] * 1000, 2),
        "p99_ms": round(took[int(len(took) * 0.99)] * 1000, 2),
        "statements_per_s": round(callers * (each + 20) / elapsed),
    }


def test_what_each_level_costs(capsys):
    """Measured and reported, not judged, on the audit queue as shipped: every statement is served
    at both levels."""
    figures: dict[str, Any] = {}
    deployments: list[_Deployment] = []
    try:
        for level in ("best_effort", "guaranteed"):
            deployments.append(_Deployment(level, "tests.integration.both_listeners_main:app"))
            deployments[-1].reset()
        for deployment in (*deployments, *deployments):
            for callers in (1, 8, 32):
                figures.setdefault(f"{deployment.level} x{callers}", []).append(
                    _measure(deployment, callers, 200)
                )
    finally:
        for deployment in deployments:
            deployment.close()
    report = json.dumps(figures, indent=1)
    with capsys.disabled():
        print(f"\nAUDIT LEVEL COST {report}")
    kept = os.environ.get("PROVISA_TEST_SERVER_LOG_DIR")
    if kept:
        Path(kept).mkdir(parents=True, exist_ok=True)
        (Path(kept) / "audit-level-cost.json").write_text(report)
