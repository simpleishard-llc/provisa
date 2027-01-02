# Copyright (c) 2026 Kenneth Stott
# Canary: 82a4883d-0ea0-406a-914d-c74dfdb26bd5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One org's audit store never touches another's records, and what a stop leaves unwritten is
written by a later process (REQ-2410, REQ-1386)."""

# Requirements: REQ-2410, REQ-1386, REQ-689

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from provisa.audit import start as start_mod
from provisa.audit import writer as writer_mod
from provisa.audit.start import AuditUnavailable, Start, StartLane
from provisa.audit.writer import AuditWriter
from provisa.core import request_deadline
from tests.unit.test_audit_failure_level import _files, _kept, _missing, _until
from tests.unit.test_audit_writer import _record


class _Org:
    """An org's record store: what it was given, and how it is taken away."""

    def __init__(self, name: str) -> None:
        self.search_path = f"org_{name}"
        self.name = name
        self.rows: list[dict[str, Any]] = []
        self.gaps: list[dict[str, Any]] = []
        self.kept: list[dict[str, Any]] = []
        self.tried = 0
        self.fails: BaseException | None = None
        self.hangs = threading.Event()
        self.exists = True

    def record(self, n: int, **given: Any) -> Any:
        return dataclasses.replace(_record(n, db=self, **given), tenant_id=self.name)

    async def _answer(self) -> None:
        self.tried += 1
        while self.hangs.is_set():
            time.sleep(0.005)  # a driver's call blocks its thread
        if self.fails is not None:
            raise self.fails


async def _insert(db: _Org, rows: list[dict[str, Any]]) -> None:
    await db._answer()  # noqa: SLF001
    db.rows += rows


async def _insert_gaps(db: _Org, rows: list[dict[str, Any]]) -> None:
    await db._answer()  # noqa: SLF001
    db.gaps += rows


async def _insert_kept(db: _Org, rows: list[dict[str, Any]]) -> None:
    await db._answer()  # noqa: SLF001
    db.kept += rows


async def _exists(db: _Org) -> bool:
    return db.exists


@pytest.fixture
def a():
    org = _Org("a")
    yield org
    org.hangs.clear()


@pytest.fixture
def b():
    return _Org("b")


@pytest.fixture
def make():
    made: list[AuditWriter] = []

    def writer(**given: Any) -> AuditWriter:
        options: dict[str, Any] = {
            "capacity": 20,
            "batch_size": 10,
            "interval_s": 0.01,
            "retry_s": 0.02,
            "insert": _insert,
            "insert_gaps": _insert_gaps,
            "insert_kept": _insert_kept,
            "exists": _exists,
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


def _gone() -> Exception:
    """What PostgreSQL says of an insert into a schema that was dropped."""
    from sqlalchemy.exc import ProgrammingError

    class Undefined(Exception):
        sqlstate = "42P01"

    return ProgrammingError("INSERT", {}, Undefined("relation does not exist"))


# -- one org's store away, another's healthy --------------------------------------------------------


@pytest.mark.parametrize("away", ["hangs", "fails"])
@pytest.mark.parametrize("start_id", [None, 1000])
def test_a_store_that_is_away_costs_another_org_nothing(a, b, make, away, start_id):
    """Its outcomes, its denials and its gap entries land as if the other were not there."""
    writer = make()
    if away == "hangs":
        a.hangs.set()
    else:
        a.fails = ConnectionError("store unreachable")
    for n in range(12):  # more than a batch: the writer of a holds as many as it takes
        writer.enqueue(dataclasses.replace(a.record(n), start_id=start_id and start_id + n))
    _until(lambda: a.tried)
    for n in range(60):
        writer.enqueue(dataclasses.replace(b.record(n), start_id=start_id and start_id + n))
        if n % 10 == 9:
            _until(lambda: writer.store(b).pending() == 0, 2.0)
    with request_deadline.within(1.0):
        writer.enqueue(b.record(900, status_code=403, kind="denial"))
    _until(lambda: len(b.rows) == 61, 2.0)
    assert b.gaps == [] and writer.store(b).records_missing == 0
    assert a.rows == []
    a.hangs.clear()
    a.fails = None
    _until(lambda: len(a.rows) == 12)


def test_another_orgs_gap_entry_does_not_wait_for_a_store_that_hangs(a, b, make):
    writer = make(capacity=2, batch_size=1)
    a.hangs.set()
    writer.enqueue(a.record(0))
    _until(lambda: a.tried)
    b.hangs.set()
    writer.enqueue(b.record(0))
    _until(lambda: b.tried)
    for n in range(1, 8):
        writer.enqueue(b.record(n))
    b.hangs.clear()
    _until(lambda: b.gaps, 2.0)
    assert sum(gap["missing"] for gap in b.gaps) == 5 and len(b.rows) == 3


def test_a_call_that_never_answers_is_ended_and_tried_again(a, make, monkeypatch):
    monkeypatch.setattr(writer_mod, "_CALL_S", 0.2)
    writer = make()
    a.hangs.set()
    writer.enqueue(a.record(1))
    _until(lambda: a.tried >= 2, 5.0)
    a.hangs.clear()
    assert writer.flush(2.0)
    assert [row["duration_ms"] for row in a.rows] == [1]


def test_several_stores_that_hang_hold_a_stop_no_longer_than_one(make, monkeypatch):
    monkeypatch.setattr(writer_mod, "_CALL_AT_STOP_S", 0.3)
    writer = make()
    orgs = [_Org(f"n{n}") for n in range(5)]
    try:
        for org in orgs:
            org.hangs.set()
            writer.enqueue(org.record(0))
        _until(lambda: all(org.tried for org in orgs))
        begun = time.monotonic()
        assert writer.close(1.0) == 5
        assert time.monotonic() - begun < 5.0
    finally:
        for org in orgs:
            org.hangs.clear()


def test_a_writer_whose_org_is_served_no_more_is_let_go_and_a_later_record_is_written(a, make):
    writer = make(served=lambda _db: False, stay_s=0.05)
    writer.enqueue(a.record(0))
    first = writer.store(a)
    _until(lambda: first.join(0) and writer.store(a) is not first)
    writer.enqueue(a.record(1))
    assert writer.flush(2.0)
    assert [row["duration_ms"] for row in a.rows] == [0, 1]


def test_a_record_of_a_store_whose_writer_runs_starts_no_thread(a, make, monkeypatch):
    """REQ-1882: once the build of an org's runtime has asked for its writer, a request for that org
    hands its record over and starts no thread."""
    writer = make()
    writer.store(a)
    request = threading.current_thread()
    started: list[str] = []
    start = threading.Thread.start

    def _noted(thread: threading.Thread) -> None:
        if threading.current_thread() is request:  # the writer's thread may start its own
            started.append(thread.name)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", _noted)
    writer.enqueue(a.record(0))
    assert writer.flush(2.0)
    assert [row["duration_ms"] for row in a.rows] == [0]
    assert started == []


@pytest.mark.parametrize(
    ("build", "asks", "paths"),
    [
        (
            "_load_and_build",
            "audit_writer().store(state.record_db)",
            [
                # a sandbox child's boot, which returns without the deployment org's model (REQ-2006)
                (
                    "await _bind_region_stores(state.org_id, PROD, initialise=False)",
                    "        return\n",
                ),
                # its runtime is registered before the boot, and serves once the boot is done
                ("await _bind_region_stores(state.org_id, PROD, initialise=apply)", None),
            ],
        ),
        (
            "_build_org_runtime",
            "audit_writer().store(rt.record_db)",
            [
                (
                    "await _bind_region_stores(org_id, env, initialise=True)",
                    "state.org_registry.end_build(build, built=True)",
                ),
            ],
        ),
    ],
)
def test_the_build_of_a_runtime_starts_the_writer_of_its_audit_log(build, asks, paths):
    """REQ-1882: started by the build, on the store the runtime ends up with, and not by the first
    request with a record, on every path through the build.
    tests/integration/test_request_thread_exclusivity_e2e.py proves it on a running server."""
    import inspect

    from provisa.api import app as app_module

    source = inspect.getsource(getattr(app_module, build))
    # Each place the build binds the stores is a path named here, and each path asks once.
    assert source.count("await _bind_region_stores(") == len(paths)
    assert source.count(asks) == len(paths)
    for final, serves in paths:
        bound = source.index(final)
        asked = source.index(asks, bound)
        next_bind = source.find("await _bind_region_stores(", bound + 1)
        assert next_bind == -1 or asked < next_bind
        assert serves is None or asked < source.index(serves, bound)


def test_records_handed_over_while_writers_are_let_go_are_all_written(a, make):
    writer = make(served=lambda _db: False, stay_s=0.0, capacity=1000)
    for n in range(400):
        writer.enqueue(a.record(n))
        if n % 20 == 0:
            time.sleep(0.02)
    assert writer.flush(5.0)
    assert sorted(row["duration_ms"] for row in a.rows) == list(range(400))


# -- what a stop leaves -----------------------------------------------------------------------------


class _Backwards:
    """Encryption a test can read: what the log would hold is not the statement's text."""

    def encrypt(self, data: bytes) -> bytes:
        return data[::-1]


def _denied(org: _Org, n: int) -> Any:
    record = org.record(n, status_code=403, kind="denial")
    return dataclasses.replace(record, encryption=_Backwards(), query_text=f"SELECT secret_{n}")


def test_a_denial_a_stop_could_not_write_is_written_at_the_next_start(a, make, tmp_path):
    files = _files(tmp_path, lambda schema: a if schema == a.search_path else None)
    first = make(gap_files=files)
    a.fails = ConnectionError("store unreachable")
    records = [_denied(a, n) for n in range(3)]
    for record in records:
        first.enqueue(record)
    first.enqueue(a.record(9))
    first.close(0.1)
    (kept,) = tmp_path.glob("*.json")
    assert "secret" not in kept.read_text() and kept.stat().st_mode & 0o777 == 0o600
    assert _missing(kept) == 1  # the denials are kept whole, and counted in no gap
    a.fails = None
    make(gap_files=files)
    _until(lambda: a.kept and a.gaps)
    assert a.kept == [record.row(None, None) for record in records]
    assert [gap["missing"] for gap in a.gaps] == [1]
    _until(lambda: not list(tmp_path.iterdir()))


def test_a_kept_denial_names_the_stage_and_commit_its_environment_has(a, make, tmp_path):
    async def stage(_pool: Any, _org: str, _env: str) -> str:
        return "production"

    async def commit(_pool: Any, _org: str, _env: str, _stamp: int) -> str:
        return "c" * 40

    async def erased(_plane: Any, _users: set[str]) -> dict[str, Any]:
        return {}

    files = _files(tmp_path, lambda _schema: a)
    plane = object()
    given = {
        "env_stage": stage,
        "deployed_commit": commit,
        "erased": erased,
        "control_plane": lambda: plane,
    }
    first = make(gap_files=files, **given)
    a.fails = ConnectionError("store unreachable")
    first.enqueue(dataclasses.replace(_denied(a, 1), meter_pool=plane))
    first.close(0.1)
    a.fails = None
    make(gap_files=files, **given)
    _until(lambda: a.kept)
    (row,) = a.kept
    assert (row["stage"], row["model_commit"]) == ("production", "c" * 40)


def test_a_file_of_a_process_that_still_runs_is_left_to_it(a, make, tmp_path):
    """The store is healthy and slow: the new process starts while the old one writes its last
    batch. Nothing is missing, and nothing says so."""
    files = _files(tmp_path, lambda _schema: a)
    old = make(gap_files=files)
    a.hangs.set()
    old.enqueue(a.record(0))
    _until(lambda: a.tried)
    for n in range(1, 6):
        old.enqueue(a.record(n))
    stopping = threading.Thread(target=old.close, args=(10,))
    stopping.start()
    a.hangs.clear()
    seen = threading.Event()

    async def slow(db: _Org, rows: list[dict[str, Any]]) -> None:
        if list(tmp_path.glob("*.json")):
            seen.set()
            time.sleep(0.5)
        db.rows.extend(rows)

    old.store(a)._insert = slow  # noqa: SLF001
    make(gap_files=files)
    stopping.join(10)
    time.sleep(0.2)
    assert len(a.rows) == 6 and a.gaps == []
    _until(lambda: not list(tmp_path.iterdir()))


def test_what_a_process_leaves_after_its_successor_started_is_taken_up_without_a_restart(
    a, make, tmp_path
):
    files = _files(tmp_path, lambda _schema: a)
    old = make(gap_files=files, capacity=2, batch_size=1)
    a.fails = ConnectionError("store unreachable")
    for n in range(10):
        old.enqueue(a.record(n))
    new = make(gap_files=files)
    old.close(0.2)
    _until(lambda: new.records_missing == 10)
    a.fails = None
    _until(lambda: a.gaps)
    assert [gap["missing"] for gap in a.gaps] == [10]
    _until(lambda: new.records_missing == 0)


def test_of_several_processes_one_takes_a_file_up(a, make, tmp_path):
    _kept(tmp_path, 7, db=a, tenant="a")
    files = _files(tmp_path, lambda _schema: a)
    for _ in range(4):
        make(gap_files=files)
    _until(lambda: not list(tmp_path.glob("*.json")))
    time.sleep(0.2)
    assert [gap["missing"] for gap in a.gaps] == [7]


@pytest.mark.parametrize(
    "said",
    [
        b'{"gaps": [{"tenant_id": "a", "mis',
        b"\xff\xfe\x00 not text",
        json.dumps(
            {
                "gaps": [
                    {
                        "tenant_id": "a",
                        "region": "default",
                        "started_at": "2026-12-23T00:00:00+00:00",
                        "ended_at": "2026-12-23T00:00:00+00:00",
                        "missing": "5",
                    }
                ],
                "denials": [],
            }
        ).encode(),
        json.dumps({"gaps": [], "denials": [{"row": {"id": None}, "env": None}]}).encode(),
        b"[]",
    ],
)
def test_a_damaged_file_is_set_aside_and_said_once_and_ends_no_writer(
    a, make, tmp_path, caplog, said
):
    _kept(tmp_path, 3, db=a, tenant="a")
    (tmp_path / f"{a.search_path}.0.json").write_bytes(said)
    with caplog.at_level(logging.ERROR):
        writer = make(gap_files=_files(tmp_path, lambda _schema: a))
        _until(lambda: not list(tmp_path.glob("*.json")))
        writer.enqueue(a.record(1))
        assert writer.flush(2.0) and writer.running()
        time.sleep(0.1)
    assert [gap["missing"] for gap in a.gaps] == [3]
    assert [p.suffix for p in tmp_path.iterdir()] == [".damaged"]
    assert sum("damaged" in r.getMessage() for r in caplog.records) == 1


def test_what_stops_one_logs_files_from_being_read_stops_no_others(a, b, make, tmp_path):
    async def gone(schema: str, _left: Any) -> bool:
        raise ConnectionError(f"{schema} cannot be asked about")

    _kept(tmp_path, 1, db=a, tenant="a")
    kept = tmp_path / "org_a.1.json"
    kept.write_bytes(b"\xff")
    _kept_b = tmp_path / "b"
    (_kept(_kept_b, 2, db=b, tenant="b")).rename(tmp_path / "org_b.0.json")
    make(gap_files=_files(tmp_path, lambda schema: b if schema == "org_b" else None, gone))
    _until(lambda: b.gaps)
    assert [gap["missing"] for gap in b.gaps] == [2]


def test_one_kept_denial_the_store_refuses_keeps_no_other_out(a, make, tmp_path):
    from tests.unit.test_audit_writer import _not_null

    async def insert(db: _Org, rows: list[dict[str, Any]]) -> None:
        if any(row["duration_ms"] == 1 for row in rows):
            raise _not_null()
        db.kept += [row for row in rows if row not in db.kept]

    _kept(tmp_path, 3, [_denied(a, n) for n in range(3)], db=a, tenant="a")
    make(gap_files=_files(tmp_path, lambda _schema: a), insert_kept=insert)
    _until(lambda: list(tmp_path.glob("*.damaged")))
    assert [row["duration_ms"] for row in a.kept] == [0, 2]
    assert not list(tmp_path.glob("*.json"))


def test_a_file_is_asked_about_until_the_control_plane_can_answer(a, make, tmp_path):
    """The writer starts before the control plane is connected."""
    answers: list[bool | None] = [None, None, True]

    async def gone(_schema: str, _left: Any) -> bool | None:
        return answers.pop(0)

    _kept(tmp_path, 4, db=a, tenant="a")
    make(gap_files=_files(tmp_path, lambda _schema: None, gone))
    _until(lambda: not list(tmp_path.iterdir()))
    assert answers == []


# -- an org that was deleted ------------------------------------------------------------------------


def test_the_records_of_a_deleted_org_are_dropped_and_said_once(a, b, make, caplog):
    writer = make()
    a.fails, a.exists = _gone(), False
    with caplog.at_level(logging.ERROR):
        for n in range(5):
            writer.enqueue(a.record(n))
        assert writer.flush(2.0)
        writer.enqueue(a.record(6))
        writer.enqueue(b.record(0))
        assert writer.flush(2.0)
    assert writer.records_missing == 0 and len(b.rows) == 1
    said = [r.getMessage() for r in caplog.records if r.name == "provisa.audit.writer"]
    assert len(said) == 1 and "org_a is gone" in said[0], said


def test_a_table_that_is_missing_from_an_org_that_exists_loses_no_record(a, make):
    writer = make()
    a.fails = _gone()
    writer.enqueue(a.record(1))
    _until(lambda: a.tried >= 2)
    assert writer.pending() == 1
    a.fails = None
    assert writer.flush(2.0)
    assert len(a.rows) == 1


def test_the_gap_of_a_deleted_org_is_dropped(a, make):
    writer = make(capacity=2, batch_size=1)
    a.hangs.set()
    writer.enqueue(a.record(0))
    _until(lambda: a.tried)
    for n in range(1, 6):
        writer.enqueue(a.record(n))
    assert writer.records_missing == 3
    a.fails, a.exists = _gone(), False
    a.hangs.clear()
    _until(lambda: writer.records_missing == 0 and writer.pending() == 0)
    assert a.gaps == []


def test_what_was_kept_for_a_deleted_org_is_dropped_and_said_once(a, make, tmp_path, caplog):
    async def gone(schema: str, left: Any) -> bool:
        return (schema, left.org_id, left.region) == ("org_a", "a", "default")

    _kept(tmp_path, 4, [_denied(a, 1)], db=a, tenant="a")
    with caplog.at_level(logging.ERROR):
        make(gap_files=_files(tmp_path, lambda _schema: None, gone))
        _until(lambda: not list(tmp_path.iterdir()))
        time.sleep(0.1)
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and "5 record(s)" in said[0]


def test_a_deleted_orgs_starts_are_refused_and_its_store_is_not_reported_as_down(
    a, monkeypatch, caplog
):
    async def insert(db: _Org, rows: list[dict[str, Any]]) -> list[int]:
        await db._answer()  # noqa: SLF001
        return list(range(len(rows)))

    lane = StartLane(insert=insert, exists=_exists, commit_s=0.3, probe_s=0.05).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    a.fails = ConnectionError("store unreachable")
    try:
        with caplog.at_level(logging.WARNING, logger="provisa.audit.start"):
            with pytest.raises(AuditUnavailable):
                Start(a, dict, lambda: a.record(0)).commit()
            assert lane.down()
            time.sleep(0.5)
            still = [r for r in caplog.records if "still takes no record" in r.getMessage()]
            assert len(still) == 1  # not one a probe
            a.fails, a.exists = _gone(), False
            _until(lambda: not lane.down())
            for _ in range(2):
                with pytest.raises(AuditUnavailable):
                    Start(a, dict, lambda: a.record(0)).commit()
            assert not lane.down()
        assert sum("is gone" in r.getMessage() for r in caplog.records) == 1
    finally:
        lane.close(5.0)


# -- on the control plane itself --------------------------------------------------------------------


def _count(db: Any, held: Any) -> int:
    from sqlalchemy import func, select

    with db.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(held)).scalar_one()


def test_a_gap_and_a_denial_entered_twice_are_in_the_log_once(control_plane):
    """A process may be ended between the commit of what it entered and the file's removal."""
    from provisa.audit.query_log import log_gaps, log_kept
    from provisa.core.schema_org import query_audit_gap, query_audit_log

    db = control_plane.org()
    at = _record(0).logged_at
    gap = {"region": "default", "started_at": at, "ended_at": at, "missing": 4}
    rows = [_record(n, status_code=403, kind="denial").row(None, None) for n in range(3)]
    started = {**rows[0], "id": 50, "query_hash": "other"}

    async def enter() -> None:
        await log_gaps(db, [{**gap, "tenant_id": "default"}, {**gap, "tenant_id": None}])
        await log_kept(db, [*rows, started])

    asyncio.run(enter())
    asyncio.run(enter())
    assert (_count(db, query_audit_gap), _count(db, query_audit_log)) == (2, 4)


def test_a_dropped_org_schema_is_told_from_a_store_that_fails(control_plane):
    """The real error of a dropped schema, through the writer: dropped, and nothing is held."""
    import sqlalchemy as sa

    from provisa.audit.query_log import log_schema_exists

    db = control_plane.org()
    assert asyncio.run(log_schema_exists(db))
    with db.engine.begin() as conn:
        conn.execute(sa.text(f'DROP SCHEMA "{db.search_path}" CASCADE'))
    assert not asyncio.run(log_schema_exists(db))
    writer = AuditWriter(interval_s=0.01, retry_s=0.02).start()
    try:
        writer.enqueue(_record(1, db=db))
        assert writer.flush(5.0), writer.status()
    finally:
        assert writer.close(1.0) == 0


def test_whether_a_kept_files_org_was_deleted(control_plane, monkeypatch):
    from pathlib import Path

    from provisa.audit.gap_files import Left, org_is_gone
    from provisa.core import process_region

    def left(org: str, region: str = "default") -> Left:
        return Left(Path("x"), [{"tenant_id": org, "region": region, "missing": 1}], [])

    def ask(schema: str, org: str, region: str = "default") -> bool | None:
        return asyncio.run(org_is_gone(schema, left(org, region)))

    state = SimpleNamespace(admin_db=None, tenant_engine=None)
    monkeypatch.setattr("provisa.api.app.state", state)
    assert ask("org_other", "other") is None  # still starting
    state.admin_db, state.tenant_engine = control_plane.platform, control_plane.org().engine
    assert ask("org_default", "default") is False
    assert ask("org_default", "the id it had before") is False  # its log is there
    assert ask("org_other", "other") is True
    assert ask("org_other_rg_eu", "other", "eu") is False  # that region's to say
    monkeypatch.setattr(process_region, "region", lambda: "eu")
    assert ask("org_default_rg_eu", "default", "eu") is False
    assert ask("org_other_rg_eu", "other", "eu") is True


# -- a process that never loaded the application ----------------------------------------------------


_NO_APPLICATION = """
import sys, time
from pathlib import Path

from provisa.audit.gap_files import GapFiles, org_is_gone
from provisa.audit.writer import AuditWriter
from provisa.core import process_region
from tests.unit.test_audit_store_isolation import _Org, _denied, _exists, _insert, _insert_gaps

APP = "provisa.api.app"
assert APP not in sys.modules
process_region.bind_launch({}, requested=None)
org, folder = _Org("a"), Path(sys.argv[2])
options = dict(
    interval_s=0.01, retry_s=0.02, look_s=0.02, insert=_insert, insert_gaps=_insert_gaps, exists=_exists
)

def until(holds):
    ends = time.monotonic() + 60
    while not holds():
        assert time.monotonic() < ends, "it never came to it"
        time.sleep(0.01)

if sys.argv[1] == "idle":
    writer = AuditWriter(stay_s=0.05, **options).start()
    writer.enqueue(org.record(0))
    first = writer.store(org)
    until(lambda: first.join(0))
    assert len(org.rows) == 1
else:
    org.fails = ConnectionError("store unreachable")
    first = AuditWriter(gap_files=GapFiles(folder), **options).start()
    first.enqueue(_denied(org, 0))
    first.close(0.1)
    assert list(folder.glob("*.json"))
    answers = []

    async def gone(schema, left):
        answers.append(await org_is_gone(schema, left))
        return answers[-1]

    writer = AuditWriter(gap_files=GapFiles(folder, gone=gone), **options).start()
    until(lambda: answers)
    assert answers[0] is None and list(folder.glob("*.json"))
loaded = APP in sys.modules
writer.close(1.0)
sys.exit("a thread of the audit writer loaded the application" if loaded else 0)
"""


@pytest.mark.parametrize("asks", ["idle", "kept"])
def test_the_writers_threads_load_no_application(asks, tmp_path):
    """Whether a log is still served here, and whose a kept file is, is asked on the writer's own
    threads: in a process without the application they answer without importing it beside whatever
    that process does meanwhile."""
    repo = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-c", _NO_APPLICATION, asks, str(tmp_path)],
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(repo)},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stderr


# -- the level --------------------------------------------------------------------------------------


def test_high_security_in_force_is_guaranteed_whatever_was_saved_since(monkeypatch):
    """The mode takes a restart and the level does not: with the mode saved as standard and Best
    effort after it, a server that has not restarted yet still runs in High."""
    from provisa.audit import level
    from provisa.core import settings_registry

    said = {"security.mode": "high", level.LEVEL_SETTING: "best_effort", "audit.query_log": False}
    monkeypatch.setattr(settings_registry, "value", said.__getitem__)
    assert level.guaranteed() and level.query_log_on()
    said["security.mode"] = "standard"
    assert not level.guaranteed() and not level.query_log_on()


# -- a stand-in application ------------------------------------------------------------------------


def _session_writer_looks(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The session's writer reads the clock of the application's control plane, as its thread does
    every minute. What that time is of a time of this server's."""
    writer = writer_mod.audit_writer()
    monkeypatch.setattr(writer, "_clock", type(writer._clock)())
    monkeypatch.setattr(writer, "_clock_at", 0.0)
    asyncio.run(writer._read_clock())
    return writer._clock.of(datetime.now(timezone.utc))


def test_the_sessions_writer_takes_no_time_from_a_stand_in(monkeypatch):
    """Its thread may look while a test has a mock for the application's state. A mock's answer,
    kept as the time, failed every denial recorded in the tests that followed."""
    with patch("provisa.api.app.state", MagicMock()):
        assert _session_writer_looks(monkeypatch) is None


def test_the_sessions_writer_takes_the_time_of_a_real_control_plane(monkeypatch, control_plane):
    with patch("provisa.api.app.state", SimpleNamespace(admin_db=control_plane.platform)):
        assert isinstance(_session_writer_looks(monkeypatch), datetime)
