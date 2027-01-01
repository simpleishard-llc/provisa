# Copyright (c) 2026 Kenneth Stott
# Canary: e05770bf-ee83-489d-b23d-8935112c53e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The files a stop leaves: whom their denials name once an account was removed, and the locks beside
them (REQ-2410, REQ-1312)."""

# Requirements: REQ-2410, REQ-1312, REQ-1386

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import func, select

from provisa.audit import control_clock, gap_files
from provisa.audit import writer as writer_mod
from provisa.audit.gap_files import OwnFile, taken
from provisa.audit.writer import AuditWriter
from provisa.core import host_lock, request_deadline
from provisa.core.org_membership import remove_account, tombstone_id
from provisa.core.schema_org import query_audit_log
from tests.unit.test_audit_failure_level import _files, _kept, _until
from tests.unit.test_audit_kept_records import a, make  # noqa: F401 - fixtures
from tests.unit.test_audit_store_isolation import _denied
from tests.unit.test_audit_writer import _record
from tests.unit.test_remove_account_tombstones import _GONE, _async, _seed

pytestmark = pytest.mark.unit

_AWAY = ConnectionError("store unreachable")
_OTHERS_LOCK = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="the mode binds no such user"
)


# -- an account that was removed ---------------------------------------------------------------------


def _remove(plane: Any, db: Any) -> None:
    asyncio.run(
        remove_account(
            plane.platform,
            db,
            _GONE,
            model_db_of=lambda _org: _async(db),
            record_db_of=lambda _org: _async(db),
        )
    )


def _writer(plane: Any, folder: Any, served: Any, **given: Any) -> AuditWriter:
    return AuditWriter(
        interval_s=0.01,
        retry_s=0.02,
        look_s=0.02,
        gap_files=_files(folder, served),
        control_plane=lambda: plane.platform,
        served=lambda _db: True,
        **given,
    ).start()


def _of_gone(db: Any, n: int, at: datetime | None = None) -> Any:
    record = dataclasses.replace(_record(n, db=db, status_code=403, kind="denial"), user_id=_GONE)
    return record if at is None else dataclasses.replace(record, logged_at=at)


def _logged(db: Any) -> dict[int, str]:
    """Whom each denial of the log names, by its number."""
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(query_audit_log.c.duration_ms, query_audit_log.c.user_id).where(
                query_audit_log.c.status_code == 403
            )
        ).all()
    assert len({n for n, _user in rows}) == len(rows)
    return {n: user for n, user in rows}


def _named(path: Any) -> list[str]:
    return [kept["row"]["user_id"] for kept in json.loads(path.read_text())["denials"]]


@pytest.mark.parametrize("ahead", [timedelta(hours=1), timedelta(hours=-1)])
def test_a_denial_was_made_before_or_after_the_removal_by_one_clock(
    control_plane, monkeypatch, tmp_path, ahead
):
    """The server that keeps it has a clock an hour off the control database's. The second denial is
    of the person who registered again."""
    monkeypatch.setattr(control_clock, "server_now", lambda: datetime.now(timezone.utc) + ahead)
    asyncio.run(_seed(control_plane))
    db = control_plane.org()

    async def away(_db: Any, _rows: list[dict[str, Any]]) -> None:
        raise _AWAY

    def keep(n: int) -> None:
        clock = control_clock.ControlClock()
        writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=away, clock=clock)
        try:
            _until(lambda: clock.of(datetime.now(timezone.utc)) is not None)
            writer.enqueue(_of_gone(db, n, control_clock.server_now()))
        finally:
            writer.close(0.1)

    keep(1)
    time.sleep(0.2)
    _remove(control_plane, db)
    time.sleep(0.2)
    keep(2)
    assert len(list(tmp_path.glob("*.json"))) == 2
    writer = _writer(control_plane, tmp_path, lambda _schema: db)
    try:
        _until(lambda: not list(tmp_path.glob("*.json")), 10.0)
    finally:
        writer.close(1.0)
    assert _logged(db) == {1: tombstone_id(_GONE), 2: _GONE}


def test_a_denial_whose_time_by_that_clock_is_not_known_takes_the_tombstone(
    control_plane, tmp_path
):
    """A file of a version that did not say."""
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    late = datetime.now(timezone.utc) + timedelta(hours=1)
    path = _kept(tmp_path, 0, [_of_gone(db, 1, late)], db=db)
    said = json.loads(path.read_text())
    del said["denials"][0]["made_at"]
    path.write_text(json.dumps(said))
    _remove(control_plane, db)
    writer = _writer(control_plane, tmp_path, lambda _schema: db)
    try:
        _until(lambda: not list(tmp_path.glob("*.json")), 10.0)
    finally:
        writer.close(1.0)
    assert _logged(db) == {1: tombstone_id(_GONE)}


def test_a_removal_reaches_a_file_that_waits_for_its_org(control_plane, monkeypatch, tmp_path):
    """The process that kept it was killed as it committed it, and the log got it after the removal:
    the log's own entry stops naming the person too, once the file is entered."""
    monkeypatch.setattr(writer_mod, "_REMOVED_S", 0.05)
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    record = _of_gone(db, 1)
    path = _kept(tmp_path, 0, [record, _record(2, db=db, status_code=403)], db=db)
    served: dict[str, Any] = {}
    writer = _writer(control_plane, tmp_path, served.get)
    try:
        time.sleep(0.2)
        assert _GONE in _named(path)
        _remove(control_plane, db)
        _until(lambda: _GONE not in path.read_text())
        assert _named(path) == [tombstone_id(_GONE)] * 2  # both are alice's
        from provisa.audit.query_log import log_queries

        asyncio.run(log_queries(db, [record.row(None, None)]))
        assert _logged(db) == {1: _GONE}
        served[db.search_path] = db
        _until(lambda: not list(tmp_path.glob("*.json")), 10.0)
    finally:
        writer.close(1.0)
    assert _logged(db) == {1: tombstone_id(_GONE), 2: tombstone_id(_GONE)}


def _whom(db: Any) -> dict[str, int]:
    """How many entries of the log name each person."""
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(query_audit_log.c.user_id, func.count()).group_by(query_audit_log.c.user_id)
        ).all()
    return {user: n for user, n in rows}


async def _away(_db: Any, _rows: list[dict[str, Any]]) -> None:
    raise _AWAY


def _keep(plane: Any, folder: Any, records: list[Any], **given: Any) -> Any:
    """The file of a server that stopped with its store away, having taken ``records``."""
    writer = _writer(plane, folder, lambda _schema: None, insert=_away, **given)
    try:
        _until(lambda: writer._clock.of(datetime.now(timezone.utc)) is not None)  # noqa: SLF001
        for record in records:
            writer.enqueue(record)
    finally:
        writer.close(0.5)
    (path,) = folder.glob("*.json")
    return path


def _enter(plane: Any, folder: Any, db: Any) -> None:
    writer = _writer(plane, folder, lambda _schema: db)
    try:
        _until(lambda: not list(folder.glob("*.json")), 30.0)
    finally:
        writer.close(1.0)


def _land_late(db: Any, records: list[Any]) -> None:
    """The first server's own transaction, which the store ends after the removal."""
    from provisa.audit.query_log import log_queries

    asyncio.run(log_queries(db, [record.row(None, None) for record in records]))
    assert _GONE in _whom(db)


@pytest.mark.parametrize("late", [False, True])
def test_ten_thousand_denials_of_one_removed_person_are_entered(control_plane, tmp_path, late):
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    at = datetime.now(timezone.utc)
    denials = [_of_gone(db, n, at + timedelta(microseconds=n)) for n in range(10_000)]
    _kept(tmp_path, 0, denials, db=db)
    time.sleep(0.1)
    _remove(control_plane, db)
    if late:
        _land_late(db, denials)
    _enter(control_plane, tmp_path, db)
    named = _whom(db)
    assert named.pop(tombstone_id(_GONE)) == 10_001  # and the one she was seeded with
    assert _GONE not in named


def test_the_denials_of_ten_thousand_people_are_entered(control_plane, tmp_path):
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    denials = [dataclasses.replace(_of_gone(db, n), user_id=f"person-{n}") for n in range(10_000)]
    _kept(tmp_path, 0, denials, db=db)
    _enter(control_plane, tmp_path, db)
    assert len(_whom(db)) == 10_001


@pytest.mark.parametrize("denied", [1, 0])
def test_what_lands_after_the_removal_names_her_nowhere(control_plane, tmp_path, denied):
    """A denial and reads of hers, or reads alone: the file has of a read no more than the count.
    She has registered again since, and what she did then stays hers."""
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    reads = [
        dataclasses.replace(_record(n, db=db), user_id=_GONE, kind="query") for n in range(1, 50)
    ]
    records = [*reads[:20], *[_of_gone(db, 0)] * denied, *reads[20:]]
    _keep(control_plane, tmp_path, records)
    time.sleep(0.2)
    _remove(control_plane, db)
    time.sleep(0.2)
    _land_late(db, records)
    again = dataclasses.replace(_record(99, db=db), user_id=_GONE)
    _keep(control_plane, tmp_path / "again", [again])
    _land_late(db, [again])
    for folder in (tmp_path, tmp_path / "again"):
        _enter(control_plane, folder, db)
    assert _whom(db)[_GONE] == 1
    assert _whom(db)[tombstone_id(_GONE)] == 49 + denied + 1


@pytest.mark.parametrize("ahead", [timedelta(hours=1), timedelta(hours=-1)])
def test_a_clock_put_right_while_a_denial_is_held_changes_nothing(
    control_plane, monkeypatch, tmp_path, ahead
):
    off = [ahead]
    monkeypatch.setattr(control_clock, "server_now", lambda: datetime.now(timezone.utc) + off[0])
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    clock = control_clock.ControlClock()
    for n, removed in ((1, True), (2, False)):
        writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=_away, clock=clock)
        off[0] = ahead
        try:
            _until(lambda: clock.of(datetime.now(timezone.utc)) is not None)
            writer.enqueue(_of_gone(db, n, control_clock.server_now()))
            time.sleep(0.2)
            if removed:
                _remove(control_plane, db)
            time.sleep(0.2)
            off[0] = timedelta(0)
        finally:
            writer.close(0.1)
    _enter(control_plane, tmp_path, db)
    assert _logged(db) == {1: tombstone_id(_GONE), 2: _GONE}


def test_files_that_cannot_be_read_keep_no_removed_person_in_the_others(
    control_plane, monkeypatch, tmp_path
):
    """More of them than are looked at before the first is due again."""
    monkeypatch.setattr(writer_mod, "_REMOVED_S", 0.2)
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    kept = _kept(tmp_path, 0, [_of_gone(db, 1)], db=db)
    good = kept.rename(tmp_path / "org_z.0.json")
    for n in range(20):
        path = tmp_path / f"org_a.{n:02}.json"
        path.write_bytes(good.read_bytes())
    taken_ = gap_files.taken

    def taken_or_not(path: Any) -> Any:
        if path.name.startswith("org_a"):
            raise PermissionError(13, "Permission denied", str(path))
        return taken_(path)

    monkeypatch.setattr(gap_files, "taken", taken_or_not)
    _remove(control_plane, db)
    writer = _writer(control_plane, tmp_path, lambda _schema: None)
    try:
        _until(lambda: _GONE not in _named(good))
    finally:
        writer.close(1.0)


# -- an account removed while its records are in memory ----------------------------------------------


def test_a_record_held_while_its_account_is_removed_is_not_written_with_its_id(
    control_plane, tmp_path
):
    """A denial and a read; what she does once registered again is written with it."""
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    down, written = threading.Event(), []

    async def insert(record_db: Any, rows: list[dict[str, Any]]) -> None:
        from provisa.audit.query_log import log_queries

        if down.is_set():
            raise _AWAY
        written.extend(row["user_id"] for row in rows)
        await log_queries(record_db, rows)

    writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=insert)
    try:
        _until(lambda: writer._clock.of(datetime.now(timezone.utc)) is not None)  # noqa: SLF001
        down.set()
        writer.enqueue(_of_gone(db, 1))
        writer.enqueue(dataclasses.replace(_record(2, db=db), user_id=_GONE))
        time.sleep(1.1)
        _remove(control_plane, db)
        time.sleep(0.1)
        writer.enqueue(dataclasses.replace(_record(3, db=db), user_id=_GONE))
        down.clear()
        assert writer.flush(10.0)
    finally:
        writer.close(1.0)
    assert written == [tombstone_id(_GONE)] * 2 + [_GONE]


def test_a_removal_as_a_batch_is_being_written_reaches_its_rows(
    control_plane, monkeypatch, tmp_path
):
    """It looked for her rows before they were there."""
    monkeypatch.setattr(writer_mod, "_LANDED_S", 0.1)
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    under_way, removed = threading.Event(), threading.Event()

    async def insert(record_db: Any, rows: list[dict[str, Any]]) -> None:
        from provisa.audit.query_log import log_queries

        under_way.set()
        assert removed.wait(10)
        await log_queries(record_db, rows)

    writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=insert)
    try:
        writer.enqueue(dataclasses.replace(_record(2, db=db), user_id=_GONE))
        assert under_way.wait(5)
        _remove(control_plane, db)
        removed.set()
        assert writer.flush(10.0)
        _until(lambda: _GONE not in _whom(db))
    finally:
        removed.set()
        writer.close(1.0)
    assert _whom(db)[tombstone_id(_GONE)] == 2


@pytest.fixture
def clock_not_read(monkeypatch):
    """A process whose control database was away as it was to read its clock."""

    async def reads_nothing(_self: Any) -> None:
        return None

    monkeypatch.setattr(AuditWriter, "_read_clock", reads_nothing)


@pytest.mark.parametrize("held_s", [0.0, 1.1])
def test_who_registered_again_is_recorded_as_herself_before_the_clock_is_read(
    control_plane, clock_not_read, tmp_path, held_s
):
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    _remove(control_plane, db)
    time.sleep(0.1)
    ends = time.monotonic() + held_s

    async def insert(record_db: Any, rows: list[dict[str, Any]]) -> None:
        from provisa.audit.query_log import log_queries

        if time.monotonic() < ends:
            raise _AWAY
        await log_queries(record_db, rows)

    writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=insert)
    try:
        writer.enqueue(dataclasses.replace(_record(1, db=db), user_id=_GONE))
        writer.enqueue(_of_gone(db, 2))
        assert writer.flush(10.0)
    finally:
        writer.close(1.0)
    assert _whom(db)[_GONE] == 2


def test_a_file_that_does_not_say_by_which_clock_leaves_who_registered_again(
    control_plane, tmp_path
):
    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    _remove(control_plane, db)
    time.sleep(0.1)
    read = dataclasses.replace(_record(1, db=db), user_id=_GONE)
    _land_late(db, [read])
    path = _kept(tmp_path, 3, db=db)
    said = json.loads(path.read_text())
    said.pop("ahead_s", None)
    said["gaps"][0]["started_at"] = read.logged_at.isoformat()
    path.write_text(json.dumps(said))
    _enter(control_plane, tmp_path, db)
    assert _whom(db)[_GONE] == 1


def test_a_removal_is_looked_for_again_at_a_stop_that_got_no_answer(control_plane, tmp_path):
    from provisa.core.org_membership import erased_accounts

    asyncio.run(_seed(control_plane))
    db = control_plane.org()
    under_way, removed = threading.Event(), threading.Event()
    asked: list[int] = []

    async def insert(record_db: Any, rows: list[dict[str, Any]]) -> None:
        from provisa.audit.query_log import log_queries

        under_way.set()
        assert removed.wait(10)
        await log_queries(record_db, rows)

    async def erased(plane: Any, users: set[str]) -> dict[str, datetime]:
        asked.append(1)
        if len(asked) <= 2:  # as the batch lands, and at the stop's first try
            raise _AWAY
        return await erased_accounts(plane, users)

    writer = _writer(control_plane, tmp_path, lambda _schema: None, insert=insert, erased=erased)
    try:
        writer.enqueue(dataclasses.replace(_record(1, db=db), user_id=_GONE))
        assert under_way.wait(5)
        _remove(control_plane, db)
        stopping = threading.Thread(target=writer.close, args=(5.0,))
        stopping.start()
        time.sleep(0.1)
    finally:
        removed.set()
    stopping.join(15)
    assert len(asked) == 3 and _GONE not in _whom(db)


def test_a_control_plane_that_does_not_say_who_was_removed_holds_no_file_up(a, make, tmp_path):  # noqa: F811
    asked = threading.Event()

    async def erased(_plane: Any, _users: set[str]) -> dict[str, datetime]:
        asked.set()
        raise _AWAY

    async def gone(_schema: str, _left: Any) -> bool:
        return True

    _kept(tmp_path, 1, [_denied(a, 1)], db=a, tenant="a")
    make(
        gap_files=_files(tmp_path, lambda _schema: None, gone),
        erased=erased,
        control_plane=object,
    )
    _until(lambda: not list(tmp_path.iterdir()))
    assert asked.is_set()


# -- the locks ---------------------------------------------------------------------------------------


@_OTHERS_LOCK
def test_a_lock_that_cannot_be_opened_is_reported_and_keeps_no_file_out(a, make, tmp_path):  # noqa: F811
    _kept(tmp_path, 4, db=a, tenant="a")
    lock = tmp_path / "org_a.0.lock"
    lock.touch(mode=0o000)
    os.utime(lock, (0, 0))
    writer = make(gap_files=_files(tmp_path, lambda _schema: a))
    _until(lambda: a.gaps)
    assert [gap["missing"] for gap in a.gaps] == [4]
    _until(lambda: str(lock) in (writer.kept_error or ""))
    lock.chmod(0o600)
    _until(lambda: writer.kept_error is None and not list(tmp_path.iterdir()))


@_OTHERS_LOCK
def test_a_file_whose_lock_cannot_be_opened_keeps_no_other_of_its_org_waiting(a, make, tmp_path):  # noqa: F811
    async def gone(_schema: str, _left: Any) -> bool:
        return True

    good = _kept(tmp_path / "one", 4, db=a, tenant="a")
    for name in ("org_a.0.json", "org_a.1.json"):
        (tmp_path / name).write_bytes(good.read_bytes())
    lock = tmp_path / "org_a.0.lock"
    lock.touch(mode=0o000)
    writer = make(gap_files=_files(tmp_path, lambda _schema: None, gone))
    _until(lambda: not (tmp_path / "org_a.1.json").exists())
    _until(lambda: str(lock) in (writer.kept_error or ""))
    lock.chmod(0o600)
    _until(lambda: not list(tmp_path.glob("org_a*")) and writer.kept_error is None)


@_OTHERS_LOCK
def test_a_lock_that_cannot_be_removed_is_let_go_and_removed_once_it_can_be(tmp_path):
    lock = tmp_path / "org_a.0.lock"
    lock.touch()
    tmp_path.chmod(0o500)
    try:
        alone = {lock.name}
        for _look in range(2):
            (why,) = gap_files.clear_locks(tmp_path, alone)
            assert str(lock) in why
    finally:
        tmp_path.chmod(0o700)
    assert gap_files.clear_locks(tmp_path, alone) == [] and not lock.exists()


def test_an_owner_that_does_not_look_at_its_lock_again_keeps_it(tmp_path):
    """One of the version before: it opens its lock, locks it, and goes by that. Another process
    looks at the folder between the two."""
    path = tmp_path / "org_a.0.json"
    alone: set[str] = set()
    fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert gap_files.clear_locks(tmp_path, alone) == []
        assert host_lock.lock_fd(fd, wait=False)
        assert gap_files.clear_locks(tmp_path, alone) == []
        assert not host_lock.FileLock(path.with_suffix(".lock")).try_acquire()
    finally:
        os.close(fd)
    assert gap_files.clear_locks(tmp_path, alone) == [] and not list(tmp_path.iterdir())


def test_a_lock_that_cannot_be_looked_at_is_let_go(tmp_path, monkeypatch):
    lock = host_lock.FileLock(tmp_path / "org_a.0.lock")
    asked: list[int] = []

    def in_place(_lock: Any) -> bool:
        asked.append(1)
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(host_lock.FileLock, "in_place", in_place)
    with pytest.raises(OSError, match="Input/output"):
        gap_files._take(lock)  # noqa: SLF001
    assert asked and not lock.held


def test_a_control_plane_that_does_not_answer_is_asked_once_a_look(a, make, tmp_path):  # noqa: F811
    """Each question may take as long as a call is given, and the other orgs' files wait behind it."""
    asked: list[Any] = []

    async def gone(_schema: str, left: Any) -> bool:
        asked.append(left.path)
        raise TimeoutError("no answer")

    good = _kept(tmp_path / "one", 4, db=a, tenant="a")
    for name in ("org_a.0.json", "org_a.1.json"):
        (tmp_path / name).write_bytes(good.read_bytes())
    writer = make(gap_files=_files(tmp_path, lambda _schema: None, gone))
    _until(lambda: len(asked) >= 3)
    assert {path.name for path in asked} == {"org_a.0.json"}
    assert writer.kept_error is None  # nothing is wrong with the file


def test_a_lock_whose_file_is_removed_as_it_is_opened_is_taken_again(a, monkeypatch, tmp_path):  # noqa: F811
    """One process opens the lock; before it locks it another enters the file and removes both."""
    path = _kept(tmp_path, 4, db=a, tenant="a")
    lock_fd = host_lock.lock_fd
    between = [True]

    def locks(fd: int, *, wait: bool) -> bool:
        if between:
            between.clear()
            with taken(path) as left:
                assert left is not None
                left.done = True
        return lock_fd(fd, wait=wait)

    monkeypatch.setattr(host_lock, "lock_fd", locks)
    with taken(path) as left:
        assert left is None  # it is entered
        third = host_lock.FileLock(path.with_suffix(".lock"))
        assert not third.try_acquire()
    assert not list(tmp_path.iterdir())


def test_an_owner_whose_new_lock_is_looked_at_by_another_keeps_its_records(tmp_path):
    own = OwnFile(tmp_path, "org_a")
    at = datetime.now(timezone.utc)
    gap = {"tenant_id": "a", "region": "default", "started_at": at, "ended_at": at, "missing": 1}
    other = host_lock.FileLock(own._path.with_suffix(".lock"))  # noqa: SLF001
    assert other.try_acquire()
    later = threading.Timer(0.1, other.remove)
    later.start()
    try:
        own.save([gap], [])
    finally:
        later.join()
    assert len(list(tmp_path.glob("*.json"))) == 1
    with taken(own._path) as left:  # noqa: SLF001
        assert left is None  # its owner holds it
    own.release()


def test_no_two_hold_one_file_while_others_clear_the_folder(tmp_path):
    ends = time.monotonic() + 2.0
    holders: dict[Any, int] = {}
    wrong: list[Any] = []
    turn = threading.Lock()
    at = datetime.now(timezone.utc)
    gap = {"tenant_id": "a", "region": "default", "started_at": at, "ended_at": at, "missing": 1}

    def guarded(work: Any) -> None:
        try:
            while time.monotonic() < ends:
                work()
        except Exception as exc:
            wrong.append(exc)

    def owns() -> None:
        own = OwnFile(tmp_path, "org_a")
        own.save([gap], [])
        own.release()

    def takes() -> None:
        for path in sorted(tmp_path.glob("*.json")):
            with taken(path) as left:
                if left is None:
                    continue
                with turn:
                    holders[path] = holders.get(path, 0) + 1
                    if holders[path] > 1:
                        wrong.append(path)
                time.sleep(0.001)
                left.done = True

    alone: set[str] = set()
    works = [owns, owns, takes, takes, lambda: gap_files.clear_locks(tmp_path, alone)]
    threads = [threading.Thread(target=guarded, args=(work,)) for work in works]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert wrong == [] and holders


# -- an insert under way at the stop signal ----------------------------------------------------------


def test_the_stop_signal_ends_no_insert_that_is_under_way(a, make, caplog):  # noqa: F811
    under_way, answers = threading.Event(), threading.Event()

    async def insert(db: Any, rows: list[dict[str, Any]]) -> None:
        under_way.set()
        while not answers.is_set():
            time.sleep(0.005)
        db.rows += rows

    writer = make(insert=insert)
    with caplog.at_level(logging.ERROR, logger="provisa.audit"):
        writer.enqueue(a.record(1))
        assert under_way.wait(5)
        try:
            assert request_deadline.expire_all("the server is shutting down") == 0
            time.sleep(0.6)  # past the grace an ended call is given
        finally:
            answers.set()
        assert writer.flush(5.0)
    assert [row["duration_ms"] for row in a.rows] == [1]
    assert caplog.messages == []


# -- a control plane that is away while the log's own store is not -----------------------------------


def test_a_record_waits_for_its_environments_stage_metered_or_not(a, make):  # noqa: F811
    """The log is append-only: a row written without its stage could never be given it. Such a record
    is held, and counted when the queue is full, as when the log's own store is away (REQ-2261)."""
    away = [True]

    async def stage(_plane: Any, _org: str, _env: str) -> str:
        if away[0]:
            raise ConnectionError("control plane unreachable")
        return "production"

    async def commit(*_asked: Any) -> None:
        return None

    writer = make(env_stage=stage, deployed_commit=commit)
    plane = object()
    for n in range(30):
        writer.enqueue(dataclasses.replace(a.record(n), meter_pool=plane, metered=False))
    _until(lambda: "control plane unreachable" in (writer.last_error or ""))
    assert a.rows == [] and a.gaps == []
    away[0] = False
    _until(lambda: writer.pending() == 0 and writer.records_missing == 0)
    assert {row["stage"] for row in a.rows} == {"production"}
    assert len(a.rows) + sum(gap["missing"] for gap in a.gaps) == 30
