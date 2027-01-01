# Copyright (c) 2026 Kenneth Stott
# Canary: 8e52b7c4-1d3a-4f60-b9a7-40c6d1e2f593
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the audit log lacks is kept whatever becomes of a stop, each record lands once, and a folder
or a file that cannot be used is reported while it can still be put right (REQ-2410)."""

# Requirements: REQ-2410, REQ-1386, REQ-1312

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import select as sockets
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from provisa.audit import writer as writer_mod
from provisa.audit.writer import AuditQueueFull, AuditWriter
from provisa.core import request_deadline
from tests.unit.test_audit_failure_level import _files, _kept, _missing, _until
from tests.unit.test_audit_store_isolation import _denied, _insert, _insert_gaps, _insert_kept, _Org
from tests.unit.test_audit_writer import _record

pytestmark = pytest.mark.unit


@pytest.fixture
def a():
    return _Org("a")


@pytest.fixture
def make():
    made: list[AuditWriter] = []

    def writer(**given: Any) -> AuditWriter:
        options: dict[str, Any] = {
            "capacity": 5,
            "batch_size": 5,
            "interval_s": 0.01,
            "retry_s": 0.02,
            "insert": _insert,
            "insert_gaps": _insert_gaps,
            "insert_kept": _insert_kept,
            "gap_quiet_s": 0.05,
            "look_s": 0.02,
            "served": lambda _db: True,
            "control_plane": lambda: None,
            **given,
        }
        made.append(AuditWriter(**options).start())
        return made[-1]

    yield writer
    for one in made:
        one.close(0.1)


def _said(folder: Any) -> tuple[int, int]:
    """What the one file of ``folder`` holds: records missing, and denials."""
    (path,) = folder.glob("*.json")
    return _missing(path), len(json.loads(path.read_text())["denials"])


# -- a stop -----------------------------------------------------------------------------------------


@pytest.fixture
def deaf():
    """A store whose call nothing ends: neither its time nor the stop."""
    let_go, called = threading.Event(), threading.Event()

    async def insert(_db: Any, _rows: list[dict[str, Any]]) -> None:
        called.set()
        with request_deadline.shielded().lock:
            let_go.wait(60)
        raise ConnectionError("store unreachable")

    yield insert, called
    let_go.set()


def test_a_stop_keeps_what_the_log_lacks_while_a_call_to_its_store_does_not_end(
    a, make, deaf, tmp_path
):
    insert, called = deaf
    writer = make(gap_files=_files(tmp_path, lambda _schema: None), insert=insert)
    writer.enqueue(_denied(a, 0))
    assert called.wait(2)
    for n in range(1, 13):
        writer.enqueue(a.record(n))
    writer.close(0.1)
    assert _said(tmp_path) == (12, 1)


@pytest.mark.parametrize("step", ["fails", "waits"])
def test_what_the_log_lacks_is_kept_whatever_an_earlier_step_of_the_shutdown_does(
    a, make, monkeypatch, tmp_path, step
):
    """Records that come in after the shutdown began are kept too."""
    writer = make(gap_files=_files(tmp_path, lambda _schema: None))
    monkeypatch.setattr(writer_mod, "_writer", writer)
    a.fails = ConnectionError("store unreachable")
    go_on = asyncio.Event()

    @writer_mod.audit_records_kept
    @contextlib.asynccontextmanager
    async def lifespan():
        yield
        writer.enqueue(a.record(8))
        if step == "waits":
            await go_on.wait()
        raise ConnectionError("the control database is away")

    async def serve() -> None:
        async with lifespan():
            writer.enqueue(_denied(a, 0))
            for n in range(1, 4):
                writer.enqueue(a.record(n))

    async def run() -> None:
        serving = asyncio.create_task(serve())
        if step == "waits":
            for _ in range(200):
                await asyncio.sleep(0.02)
                if list(tmp_path.glob("*.json")) and _said(tmp_path) == (4, 1):
                    break
            assert not serving.done() and _said(tmp_path) == (4, 1)
            go_on.set()
        with pytest.raises(ConnectionError, match="control database"):
            await serving

    asyncio.run(run())
    assert _said(tmp_path) == (4, 1)


def test_a_key_service_that_does_not_answer_leaves_the_count(a, make, tmp_path):
    asked, answers = threading.Event(), threading.Event()

    class Waits:
        def encrypt(self, data: bytes) -> bytes:
            asked.set()
            answers.wait(30)
            return data

    writer = make(gap_files=_files(tmp_path, lambda _schema: None), batch_size=1)
    a.fails = ConnectionError("store unreachable")
    writer.enqueue(a.record(1))
    _until(lambda: a.tried)
    writer.enqueue(dataclasses.replace(_denied(a, 2), encryption=Waits()))
    stopping = threading.Thread(target=writer.close, args=(0.1,))
    stopping.start()
    try:
        assert asked.wait(5)
        assert _said(tmp_path) == (2, 0)
    finally:
        answers.set()
        stopping.join(10)
    assert _said(tmp_path) == (1, 1)


# -- a denial a full queue fails --------------------------------------------------------------------


@pytest.mark.parametrize("start_id", [None, 41])
def test_a_denial_whose_request_fails_for_a_full_queue_is_counted(a, make, start_id):
    writer = make(capacity=1, batch_size=1)
    a.hangs.set()
    writer.enqueue(a.record(0))
    _until(lambda: a.tried)
    writer.enqueue(a.record(1))
    with request_deadline.within(0.2), pytest.raises(AuditQueueFull):
        writer.enqueue(dataclasses.replace(_denied(a, 2), start_id=start_id))
    assert writer.records_missing == 1
    a.hangs.clear()
    _until(lambda: a.gaps)
    assert [gap["missing"] for gap in a.gaps] == [1]


# -- files of other versions, and files and folders that cannot be used ------------------------------


def _edit(path: Any, change: Any) -> None:
    said = json.loads(path.read_text())
    change(said)
    path.write_text(json.dumps(said))


def test_a_file_kept_before_the_log_got_a_column_is_entered(a, make, tmp_path):
    def older(said: Any) -> None:
        del said["denials"][0]["row"]["stage"], said["denials"][0]["row"]["as_of"]
        said.pop("running", None)

    _edit(_kept(tmp_path, 3, [_denied(a, 1)], db=a, tenant="a"), older)
    make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: a.kept and a.gaps)
    (row,) = a.kept
    assert row["stage"] is None and row["as_of"] is None and row["duration_ms"] == 1
    _until(lambda: not list(tmp_path.iterdir()))


def test_a_file_of_a_newer_version_is_left_for_it_and_reported(a, make, tmp_path):
    def newer(said: Any) -> None:
        said["denials"][0]["row"]["a_column_to_come"] = 1

    path = _kept(tmp_path, 3, [_denied(a, 1)], db=a, tenant="a")
    _edit(path, newer)
    writer = make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: writer.kept_error is not None)
    assert path.exists() and a.gaps == [] and "a_column_to_come" in writer.kept_error


def _warned(monkeypatch: Any, writer: AuditWriter) -> list[str]:
    from provisa.audit.alerts import audit_warnings

    monkeypatch.setattr(writer_mod, "_writer", writer)
    return [warning["code"] for warning in audit_warnings()]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="the mode binds no such user")
@pytest.mark.parametrize("mode", [0o000, 0o500])
def test_a_folder_that_cannot_be_used_is_reported_at_once_and_until_it_can(
    a, make, monkeypatch, caplog, tmp_path, mode
):
    folder = tmp_path / "gaps"
    _kept(folder, 4, db=a, tenant="a")
    folder.chmod(mode)
    try:
        writer = make(gap_files=_files(folder, lambda _schema: a))
        _until(lambda: writer.kept_error is not None)
        assert _warned(monkeypatch, writer) == ["audit_kept_records"]
        time.sleep(0.2)  # some looks later it is still the one alert
        assert len([m for m in caplog.messages if "are at risk" in m]) == 1
    finally:
        folder.chmod(0o700)
    _until(lambda: a.gaps and writer.kept_error is None)
    assert _warned(monkeypatch, writer) == []


def test_a_folder_that_is_full_is_reported(a, make, monkeypatch, tmp_path):
    from provisa.audit import gap_files

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(gap_files.os, "fsync", full)
    writer = make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: "No space left" in (writer.kept_error or ""))


def test_a_file_left_half_written_is_set_aside_and_reported(a, make, tmp_path):
    path = _kept(tmp_path, 4, db=a, tenant="a")
    half = path.with_suffix(".part")
    half.write_text(path.read_text()[:40])
    path.unlink()
    writer = make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: writer.kept_error is not None)
    assert [p.suffix for p in tmp_path.iterdir()] == [".damaged"]


@pytest.mark.parametrize("earlier", [False, True])
def test_a_file_written_whole_and_not_yet_in_its_place_is_entered(a, make, tmp_path, earlier):
    path = _kept(tmp_path, 4, db=a, tenant="a")
    part = path.with_suffix(".part")
    part.write_text(path.read_text().replace('"missing": 4', '"missing": 6'))
    if not earlier:
        path.unlink()
    make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: a.gaps)
    assert [gap["missing"] for gap in a.gaps] == [6]
    _until(lambda: not list(tmp_path.iterdir()))


def test_a_file_whose_org_no_server_serves_is_reported_until_it_is_served(
    a, make, monkeypatch, tmp_path
):
    _kept(tmp_path, 4, db=a, tenant="a")
    served: dict[str, Any] = {}
    writer = make(gap_files=_files(tmp_path, served.get))
    _until(lambda: writer.kept_error is not None)
    assert _warned(monkeypatch, writer) == ["audit_kept_records"]
    served[a.search_path] = a
    _until(lambda: a.gaps and writer.kept_error is None)


# -- a commit whose answer is lost -------------------------------------------------------------------


@pytest.mark.parametrize("made", [True, False])
def test_a_write_in_doubt_is_done_again_only_once_it_is_known_not_to_have_been_made(a, make, made):
    from provisa.audit.query_log import Written, committing
    from provisa.core.schema_org import query_audit_log

    answers: list[bool | None] = [None, None, made]
    batches: list[int] = []

    async def insert(_db: Any, rows: list[dict[str, Any]]) -> None:
        batches.append(len(rows))
        if len(batches) == 1:
            asked = committing.get()
            assert asked is not None
            asked(Written(7, query_audit_log, 1))
            raise ConnectionError("no answer to the commit")

    async def landed(_db: Any, _written: Any) -> bool | None:
        return answers.pop(0)

    writer = make(insert=insert, landed=landed)
    writer.enqueue(a.record(1))
    assert writer.flush(5.0) and answers == []
    assert batches == ([1] if made else [1, 1])


class _Wire:
    """A connection to PostgreSQL through this process, which can stop passing anything on, or pass
    on what is asked and none of the answers from the next ``word`` asked."""

    def __init__(self, host: str, port: int) -> None:
        self._to = (host, port)
        self._listens = socket.create_server(("127.0.0.1", 0))
        self.port = self._listens.getsockname()[1]
        self.frozen = False
        self.word: bytes | None = None
        self.heard = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):  # the test closed it
            while True:
                client, _ = self._listens.accept()
                threading.Thread(target=self._pass_on, args=(client,), daemon=True).start()

    def _pass_on(self, client: socket.socket) -> None:
        server = socket.create_connection(self._to)
        mute = False
        with client, server, contextlib.suppress(OSError):
            while True:
                if self.frozen:
                    time.sleep(0.02)
                    continue
                ready, _, _ = sockets.select([client, server], [], [], 0.02)
                for one in ready:
                    data = one.recv(65536)
                    if not data:
                        return
                    if one is client:
                        if self.word is not None and self.word in data:
                            self.word, mute = None, True
                            self.heard.set()
                        server.sendall(data)
                    elif not mute:
                        client.sendall(data)

    def close(self) -> None:
        self.frozen = False
        self._listens.close()


@pytest.fixture
def wired(control_plane) -> Iterator[tuple[_Wire, Any, Any]]:
    """The wire, the org's log over it, and the log itself."""
    from sqlalchemy.engine import make_url

    from provisa.core.database import Database

    log = control_plane.org()
    url = make_url(control_plane.url)
    assert url.host is not None and url.port is not None
    wire = _Wire(url.host, url.port)
    engine = control_plane.engine(
        url.set(host="127.0.0.1", port=wire.port)
        .update_query_dict({"options": f"-csearch_path={log.search_path}"})
        .render_as_string(hide_password=False)
    )
    yield wire, Database(engine, name="org", search_path=log.search_path), log
    wire.close()


def _rows(db: Any, table: Any, column: str) -> list[Any]:
    from sqlalchemy import select

    with db.engine.connect() as conn:
        return sorted(conn.execute(select(table.c[column])).scalars())


def test_a_call_to_a_server_that_stopped_answering_ends_when_its_time_is_up(wired):
    from provisa.audit.query_log import log_schema_exists
    from provisa.audit.store_call import store_call

    wire, db, _log = wired
    assert asyncio.run(log_schema_exists(db))  # its connection is in the pool, and is tried first
    wire.frozen = True
    begun = time.monotonic()
    with pytest.raises(Exception), store_call(0.5, db):  # noqa: B017, PT011 - the driver's own or the deadline's
        asyncio.run(log_schema_exists(db))
    assert time.monotonic() - begun < 6.0
    wire.frozen = False
    with store_call(5.0, db):
        assert asyncio.run(log_schema_exists(db))


def test_a_call_begun_while_another_thread_connects_leaves_that_connection_whole(control_plane):
    """The first call to a store, on one thread, while another opens a connection to it: what the
    engine runs on a new connection is not changed under the one opening it."""
    import sqlalchemy as sa
    from sqlalchemy import event

    from provisa.audit.store_call import store_call
    from provisa.core.database import Database

    engine = control_plane.engine()
    db = Database(engine, name="admin")

    def one_call() -> None:
        with store_call(5.0, db):
            pass

    def a_call_meanwhile(*_connected: Any) -> None:
        caller = threading.Thread(target=one_call)
        caller.start()
        caller.join()

    event.listen(engine, "connect", a_call_meanwhile)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT 1")).scalar_one() == 1


def test_a_call_to_a_store_whose_engine_provisa_did_not_build_is_refused(control_plane):
    """Only an engine built by Provisa tells a call the connections it uses, so only such a store's
    call can be ended."""
    import sqlalchemy as sa

    from provisa.audit.store_call import store_call
    from provisa.core.database import Database

    engine = sa.create_engine(control_plane.url)
    db = Database(engine, name="admin")
    try:
        with pytest.raises(ValueError, match="not built by Provisa"), store_call(5.0, db):
            pass
    finally:
        engine.dispose()


def _listeners(engine: Any) -> dict[str, int]:
    pool = engine.pool.dispatch
    return {
        "do_connect": len(engine.dialect.dispatch.do_connect),
        "connect": len(pool.connect),
        "checkout": len(pool.checkout),
        "checkin": len(pool.checkin),
    }


def test_a_call_adds_no_listener_to_an_engine_other_threads_connect_through(control_plane):
    """SQLAlchemy's listener lists are not safe to change while another thread runs them: an
    engine is watched as it is built, and a call to it changes none of them."""
    from provisa.audit.query_log import log_schema_exists
    from provisa.audit.store_call import store_call
    from provisa.core.database import Database

    db = Database(control_plane.engine(), name="org", search_path=control_plane.org().search_path)
    built = _listeners(db.engine)
    with store_call(5.0, db):
        assert asyncio.run(log_schema_exists(db))
    assert _listeners(db.engine) == built


def test_a_batch_cut_off_as_it_commits_is_in_the_log_once(wired, make, monkeypatch):
    from provisa.core.schema_org import query_audit_log

    monkeypatch.setattr(writer_mod, "_CALL_S", 0.5)
    wire, db, log = wired
    writer = AuditWriter(interval_s=0.05, retry_s=0.05).start()
    try:
        writer.enqueue(_record(0, db=db))
        assert writer.flush(5.0), writer.status()
        wire.word = b"COMMIT"
        for n in range(1, 6):
            writer.enqueue(_record(n, db=db, status_code=403 if n == 3 else 200))
        assert wire.heard.wait(5)
        assert writer.flush(20.0), writer.status()
    finally:
        writer.close(1.0)
    assert _rows(log, query_audit_log, "duration_ms") == [0, 1, 2, 3, 4, 5]


def test_a_gap_entry_cut_off_as_it_commits_is_in_the_log_once(wired, monkeypatch):
    from provisa.core.schema_org import query_audit_gap

    monkeypatch.setattr(writer_mod, "_CALL_S", 0.5)
    wire, db, log = wired
    writer = AuditWriter(interval_s=0.01, retry_s=0.05, gap_quiet_s=0.05).start()
    try:
        drops = writer.store(db)._drops  # noqa: SLF001
        wire.word = b"COMMIT"
        drops.add(_record(1, db=db), 7)
        assert wire.heard.wait(5)
        drops.add(_record(2, db=db), 3)  # dropped while it is not known
        _until(lambda: writer.records_missing == 0, 20.0)
    finally:
        writer.close(1.0)
    assert _rows(log, query_audit_gap, "missing") == [3, 7]


def test_what_an_open_transaction_may_still_write_is_not_entered(control_plane, make, tmp_path):
    """A stop left a commit the store had not ended: the denial is in the file, and may be in the
    log at any moment."""
    import sqlalchemy as sa

    from provisa.core.schema_org import query_audit_log

    db = control_plane.org()
    denied = _record(1, db=db, status_code=403, kind="denial")
    path = _kept(tmp_path, 0, [denied], db=db)
    from provisa.audit.query_log import _APPEND, _log_batch, _sending

    with db.engine.connect() as conn:
        with conn.begin():
            row = {**denied.row(None, None)}
            with _sending(_log_batch([row])):
                _last, transaction = conn.execute(_APPEND).one()
            _edit(path, lambda said: said.update(running=[int(transaction)]))
            writer = AuditWriter(
                interval_s=0.01,
                look_s=0.02,
                gap_files=_files(tmp_path, lambda _schema: db),
                control_plane=lambda: None,
            ).start()
            try:
                _until(lambda: writer.records_missing == 1)
                assert path.exists()
            except BaseException:
                writer.close(1.0)
                raise
    try:
        _until(lambda: not path.exists())
    finally:
        writer.close(1.0)
    with db.engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(query_audit_log)).scalar() == 1


# -- an account that was removed ---------------------------------------------------------------------


async def test_a_kept_denial_of_a_removed_account_is_entered_under_its_tombstone(
    control_plane, tmp_path
):
    """One the same person makes after registering again is theirs."""
    from provisa.core.org_membership import remove_account, tombstone_id
    from provisa.core.schema_org import query_audit_log
    from tests.unit.test_remove_account_tombstones import _GONE, _async, _seed

    await _seed(control_plane)
    db = control_plane.org()
    before = dataclasses.replace(_record(1, db=db, status_code=403), user_id=_GONE)
    _kept(tmp_path, 0, [before], db=db)
    await remove_account(
        control_plane.platform,
        db,
        _GONE,
        model_db_of=lambda _org: _async(db),
        record_db_of=lambda _org: _async(db),
    )
    after = dataclasses.replace(
        before, duration_ms=2, logged_at=before.logged_at + timedelta(days=1)
    )
    # A folder of its own: one file is made at a time.
    _kept(tmp_path / "later", 0, [after], db=db).rename(tmp_path / "org_default.1.json")
    shutil.rmtree(tmp_path / "later")

    async def named(*_asked: Any) -> str:
        return "production"

    writer = AuditWriter(
        interval_s=0.01,
        look_s=0.02,
        gap_files=_files(tmp_path, lambda _schema: db),
        control_plane=lambda: control_plane.platform,
        env_stage=named,
        deployed_commit=named,
    ).start()
    try:
        await asyncio.to_thread(_until, lambda: not list(tmp_path.glob("*.json")))
    finally:
        await asyncio.to_thread(writer.close, 1.0)
    from sqlalchemy import select

    with db.engine.connect() as conn:
        kept = conn.execute(
            select(query_audit_log.c.duration_ms, query_audit_log.c.user_id).where(
                query_audit_log.c.status_code == 403
            )
        )
        assert dict(tuple(row) for row in kept) == {1: tombstone_id(_GONE), 2: _GONE}
