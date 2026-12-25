# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c9e27-7b60-4d38-8a15-e3d20b96c7f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the audit log lacks is kept from the stop signal on (REQ-2410): a stop waits for every open
connection, and the process may be killed while it does."""

# Requirements: REQ-2410, REQ-1386

from __future__ import annotations

import dataclasses
import json
import os
import signal
import threading
import time
from typing import Any

import pytest

from provisa.audit import writer as writer_mod
from provisa.audit.query_log import Written, committing
from provisa.audit.writer import AuditQueueFull
from provisa.core import request_deadline
from provisa.core.host_lock import FileLock
from provisa.core.schema_org import query_audit_log
from tests.unit.test_audit_failure_level import _files, _kept, _until
from tests.unit.test_audit_kept_records import _said, a, make  # noqa: F401 - fixtures
from tests.unit.test_audit_store_isolation import _denied, _insert, _insert_kept, _Org

pytestmark = pytest.mark.unit

_AWAY = ConnectionError("store unreachable")


def _file(folder: Any) -> dict[str, Any]:
    (path,) = folder.glob("*.json")
    return json.loads(path.read_text())


def _counted(folder: Any) -> int:
    """The records the one file of ``folder`` speaks of; 0 before there is one."""
    return sum(_said(folder)) if list(folder.glob("*.json")) else 0


def _asks_commit(transaction: int) -> None:
    """What a write does when its rows are sent and its commit is asked for next."""
    tell = committing.get()
    assert tell is not None
    tell(Written(transaction, query_audit_log, 1))


# -- the signal --------------------------------------------------------------------------------------


@pytest.fixture
def signalled(monkeypatch):
    """The handlers a block installs, called as the signal does."""
    installed: dict[int, Any] = {}
    monkeypatch.setattr(signal, "getsignal", lambda _sig: signal.SIG_DFL)
    monkeypatch.setattr(signal, "signal", lambda sig, handler: installed.__setitem__(sig, handler))
    return lambda: installed[signal.SIGTERM](signal.SIGTERM, None)


def test_the_stop_signal_keeps_the_records_while_the_application_still_waits(
    a,  # noqa: F811
    make,  # noqa: F811
    monkeypatch,
    signalled,
    tmp_path,
):
    a.fails = _AWAY
    writer = make(gap_files=_files(tmp_path, lambda _schema: None))
    monkeypatch.setattr(writer_mod, "_writer", writer)
    with request_deadline.expire_on_stop_signals(writer_mod.keep_audit_records):
        writer.enqueue(_denied(a, 0))
        for n in range(1, 4):
            writer.enqueue(a.record(n))
        assert not list(tmp_path.glob("*.json"))
        signalled()
        _until(lambda: _counted(tmp_path) == 4 and _said(tmp_path) == (3, 1))


@pytest.mark.parametrize("fails", [False, True])
def test_what_a_stop_begins_with_comes_before_the_requests_are_ended(monkeypatch, signalled, fails):
    order: list[str] = []
    ended = threading.Event()

    def begin() -> None:
        order.append("begin")
        if fails:
            raise RuntimeError("it could not begin")

    def expire_all(_reason: str) -> int:
        order.append("expire")
        ended.set()
        return 0

    monkeypatch.setattr(request_deadline, "expire_all", expire_all)
    with request_deadline.expire_on_stop_signals(begin):
        signalled()
        assert ended.wait(5)
    assert order == ["begin", "expire"]


# -- what is held while the application stops --------------------------------------------------------


def test_no_more_is_held_than_the_queue_has_room_for_and_the_rest_is_counted(
    a,  # noqa: F811
    make,  # noqa: F811
    tmp_path,
):
    a.fails = _AWAY
    writer = make(
        gap_files=_files(tmp_path, lambda _schema: None), capacity=50, batch_size=10, retry_s=0.05
    )
    writer.keep_from_now()
    store = writer.store(a)
    most = 0
    for n in range(2000):
        writer.enqueue(_denied(a, n) if n in (3, 900, 1999) else a.record(n))
        most = max(most, len(store._held_rows))  # noqa: SLF001
        if n % 100 == 0:
            time.sleep(0.06)
    _until(lambda: _counted(tmp_path) == 2000 and _said(tmp_path) == (1997, 3))
    most = max(most, len(store._held_rows))  # noqa: SLF001
    assert most <= 50 + 10 + 3
    a.fails = None
    _until(lambda: writer.pending() == 0 and writer.records_missing == 0)
    assert len(a.rows) + sum(gap["missing"] for gap in a.gaps) == 2000
    assert len([row for row in a.rows if row["status_code"] == 403]) == 3


def test_denials_that_find_no_room_wait_and_every_one_is_accounted_for(
    a,  # noqa: F811
    make,  # noqa: F811
    tmp_path,
):
    a.fails = _AWAY
    writer = make(gap_files=_files(tmp_path, lambda _schema: None), batch_size=1)
    writer.keep_from_now()
    sent = 0
    with pytest.raises(AuditQueueFull):
        while sent < 50:
            with request_deadline.within(1.0):
                writer.enqueue(_denied(a, sent))
            sent += 1
    assert 10 <= sent <= 12  # as many held as the queue has room for, and the queue full
    _until(lambda: _counted(tmp_path) == sent + 1)
    a.fails = None
    _until(lambda: len(a.rows) == sent and a.gaps)
    assert [gap["missing"] for gap in a.gaps] == [1]


# -- a process killed as its commit is not answered --------------------------------------------------


def test_a_commit_under_way_as_the_stop_begins_is_named_in_the_file(a, make, tmp_path):  # noqa: F811
    asked, answers = threading.Event(), threading.Event()

    async def insert(_db: Any, _rows: list[dict[str, Any]]) -> None:
        _asks_commit(7)
        asked.set()
        answers.wait(30)

    writer = make(gap_files=_files(tmp_path, lambda _schema: None), insert=insert)
    writer.enqueue(_denied(a, 1))
    assert asked.wait(5)
    writer.keep_from_now()
    try:
        _until(lambda: _counted(tmp_path) == 1)
        assert _file(tmp_path)["running"] == [7]
    finally:
        answers.set()
    _until(lambda: not list(tmp_path.iterdir()))


def test_a_commit_asked_for_during_the_stop_is_named_before_it_is(a, make, tmp_path):  # noqa: F811
    named: list[list[int]] = []

    async def insert(db: Any, rows: list[dict[str, Any]]) -> None:
        await _insert(db, rows)
        _asks_commit(8)
        named.append(_file(tmp_path)["running"])

    a.fails = _AWAY
    writer = make(gap_files=_files(tmp_path, lambda _schema: None), insert=insert)
    writer.enqueue(_denied(a, 1))
    writer.keep_from_now()
    _until(lambda: _counted(tmp_path) == 1)
    assert _file(tmp_path)["running"] == []
    a.fails = None
    _until(lambda: named)
    assert named == [[8]]


def test_whoever_enters_a_file_names_its_commit_there_first(a, make, tmp_path):  # noqa: F811
    named: list[list[int]] = []

    async def insert_kept(db: Any, rows: list[dict[str, Any]]) -> None:
        _asks_commit(9)
        named.append(_file(tmp_path)["running"])
        await _insert_kept(db, rows)

    path = _kept(tmp_path, 0, [_denied(a, 1)], db=a, tenant="a")
    make(
        gap_files=_files(tmp_path, lambda _schema: a),
        insert_kept=insert_kept,
        control_plane=lambda: None,
    )
    _until(lambda: not path.exists())
    assert named == [[9]] and len(a.kept) == 1


def test_a_file_that_cannot_name_a_commit_is_not_entered(a, make, monkeypatch, tmp_path):  # noqa: F811
    from provisa.audit import gap_files

    committed: list[int] = []

    async def insert_kept(_db: Any, rows: list[dict[str, Any]]) -> None:
        _asks_commit(9)
        committed.append(len(rows))

    def full(*_given: Any) -> None:
        raise OSError(28, "No space left on device")

    path = _kept(tmp_path, 0, [_denied(a, 1)], db=a, tenant="a")
    monkeypatch.setattr(gap_files, "_put", full)
    writer = make(
        gap_files=_files(tmp_path, lambda _schema: a),
        insert_kept=insert_kept,
        control_plane=lambda: None,
    )
    _until(lambda: "No space left" in (writer.kept_error or ""))
    assert committed == [] and path.exists()


# -- a key service that never answers ----------------------------------------------------------------


def test_a_key_service_that_never_answers_holds_up_neither_the_other_orgs_nor_the_stop(
    a,  # noqa: F811
    make,  # noqa: F811
    tmp_path,
):
    let_go = threading.Event()

    class Hangs:
        def encrypt(self, _data: bytes) -> bytes:
            let_go.wait(60)
            raise ConnectionError("no key")

    b = _Org("b")
    b.fails = _AWAY
    writer = make(gap_files=_files(tmp_path, lambda _schema: None))
    writer.enqueue(dataclasses.replace(_denied(a, 0), encryption=Hangs()))
    writer.enqueue(_denied(b, 0))
    for n in range(1, 4):
        writer.enqueue(b.record(n))
    try:
        writer.keep_from_now()

        def said() -> dict[str, tuple[int, int]]:
            return {
                path.name.split(".")[0]: (
                    sum(gap["missing"] for gap in kept["gaps"]),
                    len(kept["denials"]),
                )
                for path in tmp_path.glob("*.json")
                for kept in [json.loads(path.read_text())]
            }

        _until(lambda: said() == {"org_a": (1, 0), "org_b": (3, 1)})
        begun = time.monotonic()
        writer.close(0.1)
        assert time.monotonic() - begun < 10.0
        assert said() == {"org_a": (1, 0), "org_b": (3, 1)}
    finally:
        let_go.set()


# -- the lock beside a file --------------------------------------------------------------------------


def test_a_file_that_has_nothing_to_keep_any_more_leaves_no_lock(a, make, tmp_path):  # noqa: F811
    a.fails = _AWAY
    writer = make(gap_files=_files(tmp_path, lambda _schema: None))
    writer.enqueue(_denied(a, 1))
    writer.keep_from_now()
    _until(lambda: _counted(tmp_path) == 1)
    a.fails = None
    _until(lambda: not list(tmp_path.iterdir()))
    a.fails = _AWAY
    writer.enqueue(_denied(a, 2))  # and what comes later is kept again
    _until(lambda: _counted(tmp_path) == 1)


def test_a_lock_a_killed_process_left_alone_is_removed(make, tmp_path):  # noqa: F811
    """Whatever its age: the clock of the folder's server is not this one's."""
    old, new, held = (tmp_path / f"org_a.{n}.lock" for n in range(3))
    old.touch()
    new.touch()
    owner = FileLock(held)
    assert owner.try_acquire()
    for path, age in ((old, 3600), (new, -3600), (held, 3600)):
        os.utime(path, (time.time() - age, time.time() - age))
    make(gap_files=_files(tmp_path, lambda _schema: None))
    try:
        _until(lambda: not old.exists() and not new.exists())
        time.sleep(0.1)
        assert held.exists() and owner.in_place()
    finally:
        owner.release()
