# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0f4f0e-93c5-4c1c-8a57-d2b8e17f3a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a stopping process could not write to the audit log (REQ-2410), kept in this node's data
folder until a later process writes it: the gaps of one org's log, and the denials themselves.

One file a log, ``<schema>.<owner>.json``, written by the writer of that log as its process stops and
replaced whole. A gap is the org, its region, when it began and ended and how many records are
missing. A denial is its row of the log as the log would hold it: redacted, and its text encrypted
with the key the log's is (REQ-689).

Beside it is the owner's lock, held from before the file exists until the owner has written all it
could. Whoever takes a file up holds that lock too, so a file is never taken from a process that is
still running, nor by two at once.

The file is written before a stopping process does anything that can fail or wait on a store, by a
thread that waits on none, and written again as what the log lacks changes. It is removed once what
it holds is committed. A process killed between the two leaves a file whose entries are in the log
already: they are not entered again (``query_log.log_gaps``, ``query_log.log_kept``). One killed
after its last rows were committed and before it replaced its file leaves a gap that counts those
rows too. A transaction that writes some of a file to the log is named in the file before its commit
is asked for, by the process that kept it and by one that enters it, and nothing of the file is
entered until the store has ended that transaction.

A file is written beside its place (``.part``) and then moved there. One cut off before the move is
entered if it is whole, and otherwise set aside (``.damaged``) and reported.

A denial names its user, and an account may be removed while the file waits: every process that looks
at the folder gives such denials their tombstones (``AuditWriter._name_removed``).

A folder that cannot be read or written, a lock that cannot be opened, a file that cannot be entered
and one whose org this process does not serve are reported in the health report for as long as they
last
(:func:`provisa.audit.alerts.audit_warnings`).
"""

# Requirements: REQ-2410, REQ-689, REQ-1312

from __future__ import annotations

import contextlib
import errno
import functools
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from provisa.core import request_deadline

log = logging.getLogger(__name__)

_FOLDER = "audit-gaps"
_KEPT = {".json", ".part"}
# How long the owner of a new file waits for its lock: a process that clears the folder may have
# taken it for one left alone (:func:`clear_locks`), and gives it back at once.
_OWN_LOCK_S = 1.0
_GAP_KEYS = {"tenant_id": (str, type(None)), "region": str, "missing": int}
_GAP_TIMES = ("started_at", "ended_at")


def folder() -> Path:
    from provisa.core.org_files import data_dir

    return data_dir() / _FOLDER


def try_folder(at: Path) -> None:
    """Raise OSError unless a file can be saved in ``at`` now: it is needed at the stop, when a
    folder that is read-only or full can no longer be put right."""
    at.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryFile(dir=at) as f:
            f.write(bytes(4096))
            f.flush()
            os.fsync(f.fileno())
    except OSError as exc:  # named for the folder: the file has another name at each try
        raise OSError(exc.errno, exc.strerror, str(at)) from exc


def _lock_of(path: Path) -> Any:
    from provisa.core.host_lock import FileLock

    return FileLock(path.with_suffix(".lock"))


def _take(lock: Any) -> bool:
    """Take ``lock`` if nobody holds it. Its file may have been removed between its opening and its
    locking, by the holder before (:func:`_let_go`): then it is another file that is to be locked."""
    while True:
        good = False
        try:
            if not lock.try_acquire():
                return False
            good = lock.in_place()
        except OSError as exc:
            if exc.errno != errno.ESTALE:  # how NFS says that the file was removed
                raise
        finally:
            if not good:
                lock.release()
        if good:
            return True


def _take_own(lock: Any) -> bool:
    """:func:`_take`, for the owner of a file nobody else can hold for long."""
    ends = time.monotonic() + _OWN_LOCK_S
    while not _take(lock):
        if time.monotonic() >= ends:
            return False
        time.sleep(0.01)
    return True


class OwnFile:
    """The file of one log's writer, which only it writes."""

    def __init__(self, at: Path, schema: str) -> None:
        self._path = at / f"{schema}.{uuid.uuid4().hex}.json"
        self._lock = _lock_of(self._path)

    def save(
        self,
        gaps: list[dict[str, Any]],
        denials: list[dict[str, Any]],
        running: "list[int] | None" = None,
        ahead: timedelta | None = None,
    ) -> None:
        """Keep these, in place of what was kept before. ``denials``: :func:`denial`'s. ``running``:
        the transactions (``query_log.Written``) that may still commit some of them. ``ahead``:
        :attr:`Left.ahead`."""
        if not gaps and not denials:
            self._path.with_suffix(".part").unlink(missing_ok=True)
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shield = request_deadline.shielded()
        with shield.lock:  # held past this call: release() gives it back
            shield.settle()
            mine = self._lock.held or _take_own(self._lock)
        if not mine:
            raise OSError(f"{self._lock.path} is held by another process")
        said = {
            "gaps": [{**gap, **{at: gap[at].isoformat() for at in _GAP_TIMES}} for gap in gaps],
            "denials": denials,
            "running": running or [],
            "ahead_s": None if ahead is None else ahead.total_seconds(),
        }
        _put(self._path, said)

    def release(self) -> None:
        """The writer has written all it could: another may take the file up."""
        if self._lock.held:
            _let_go(self._path, self._lock)


def _put(path: Path, said: dict[str, Any]) -> None:
    """Write ``said`` beside ``path``, and move it there whole."""
    part = path.with_suffix(".part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(said, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def _let_go(path: Path, lock: Any) -> None:
    """Release ``lock``, and remove its file with ``path`` gone."""
    if any(path.with_suffix(kept).exists() for kept in _KEPT):
        lock.release()
    else:
        lock.remove()


class Denial(NamedTuple):
    """A denial a file holds."""

    row: dict[str, Any]
    #: The environment whose stage and commit the row is still to name; None: a deployment without a
    #: control plane.
    env: str | None
    #: When it was made by the control database's clock (:mod:`provisa.audit.control_clock`); None:
    #: the process that kept it could not tell, or was of a version that did not say.
    made_at: datetime | None


def denial(row: dict[str, Any], env: str | None, made_at: datetime | None) -> dict[str, Any]:
    """The :class:`Denial` of these as a file holds it."""
    said = {
        "row": {
            **row,
            "query_text_enc": row["query_text_enc"].hex(),
            "logged_at": row["logged_at"].isoformat(),
        },
        "env": env,
        "made_at": None if made_at is None else made_at.isoformat(),
    }
    json.dumps(said)  # a value with no JSON form is this record's own fault, not the file's
    return said


@dataclass
class Left:
    """What one file holds, for the process that has taken it up."""

    path: Path
    gaps: list[dict[str, Any]]
    denials: list[Denial]
    #: The transactions that may still commit some of these.
    running: list[int] = field(default_factory=list)
    #: How far the control database's clock was ahead of the one these were timed by; None: the
    #: process that kept them could not tell, or was of a version that did not say.
    ahead: timedelta | None = None
    done: bool = field(default=False, init=False)

    @property
    def missing(self) -> int:
        return sum(gap["missing"] for gap in self.gaps) + len(self.denials)

    @property
    def org_id(self) -> str | None:
        rows = [*self.gaps, *(denied.row for denied in self.denials)]
        return rows[0]["tenant_id"] if rows else None

    @property
    def region(self) -> str | None:
        rows = [*self.gaps, *(denied.row for denied in self.denials)]
        return rows[0]["region"] if rows else None

    @property
    def period(self) -> tuple[datetime, datetime]:
        """When the first and the last of these were made, by the clock of the server that kept
        them."""
        at = [denied.row["logged_at"] for denied in self.denials]
        at += [gap[end] for gap in self.gaps for end in _GAP_TIMES]
        return min(at), max(at)

    @property
    def ahead_as_made(self) -> timedelta | None:
        """:attr:`ahead` as the denials were made, the least of them: that server's clock may have
        been put right before it stopped. Without a denial that says, as it stopped."""
        made = [d.made_at - d.row["logged_at"] for d in self.denials if d.made_at is not None]
        return min(made, default=self.ahead)

    def commits(self, transaction: int) -> None:
        """``transaction`` is about to commit some of these: name it in the file, for whoever takes
        the file up if this process is killed before the store has answered."""
        self.running.append(transaction)
        _put(self.path, {**json.loads(self.path.read_text()), "running": self.running})

    def name(self, user_ids: list[str]) -> None:
        """Give each denial its user's id of ``user_ids``, here and in the file."""
        if user_ids == [denied.row["user_id"] for denied in self.denials]:
            return
        said = json.loads(self.path.read_text())
        for denied, kept, user_id in zip(self.denials, said["denials"], user_ids, strict=True):
            denied.row["user_id"] = kept["row"]["user_id"] = user_id
        _put(self.path, said)

    def set_aside(self, why: str) -> None:
        """Nothing will ever be entered from this file as it is: keep it under another name, for
        an operator to read, and say so once."""
        _set_aside(self.path, why)


def _set_aside(path: Path, why: str) -> None:
    aside = path.with_suffix(".damaged")
    os.replace(path, aside)
    log.error("audit records kept at a stop cannot be entered: %s. The file is now %s", why, aside)


def _time(said: Any) -> datetime:
    at = datetime.fromisoformat(said)
    if at.tzinfo is None:
        raise ValueError(f"{said!r} names no time zone")
    return at


def _gap(said: dict[str, Any]) -> dict[str, Any]:
    for key, kind in _GAP_KEYS.items():
        if not isinstance(said[key], kind):
            raise TypeError(f"{key} is {type(said[key]).__name__}")
    return {**{key: said[key] for key in _GAP_KEYS}, **{at: _time(said[at]) for at in _GAP_TIMES}}


class NewerFile(Exception):
    """The file names a column of the log this version does not have: a newer one wrote it, and
    enters it."""


def _denial(said: dict[str, Any]) -> Denial:
    from provisa.core.schema_org import query_audit_log

    row = said["row"]
    columns = {c.name: c for c in query_audit_log.columns}
    if further := row.keys() - columns.keys():
        raise NewerFile(f"a newer version kept it: its rows have {sorted(further)}")
    # A column the log was given after the file was kept: its rows say nothing of it, as the log's
    # own rows of that time do not.
    lacks = columns.keys() - row.keys()
    if required := sorted(name for name in lacks if not columns[name].nullable):
        raise ValueError(f"a row does not give the log's {required}")
    whole = {
        **dict.fromkeys(lacks),
        **row,
        "query_text_enc": bytes.fromhex(row["query_text_enc"]),
        "logged_at": _time(row["logged_at"]),
    }
    made_at = said.get("made_at")
    return Denial(whole, said["env"], None if made_at is None else _time(made_at))


def _read(path: Path) -> Left | None:
    try:
        said = json.loads(path.read_text())
        # A file of a version that did not say so names no transaction.
        running = [int(transaction) for transaction in said.get("running", [])]
        gaps = [_gap(gap) for gap in said["gaps"]]
        ahead_s = said.get("ahead_s")
        ahead = None if ahead_s is None else timedelta(seconds=ahead_s)
        denials = [_denial(denied) for denied in said["denials"]]
        return Left(path, gaps, denials, running, ahead)
    except FileNotFoundError:
        return None  # its entries are written
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        _set_aside(path, f"it is damaged: {exc!r}")
        return None


def _finish_save(path: Path) -> None:
    """Settle a save of ``path`` that was cut off, its owner gone: one that is whole takes its
    place; one that is not is left out for the file it was to replace, or set aside."""
    part = path.with_suffix(".part")
    try:
        json.loads(part.read_text())
    except FileNotFoundError:
        return
    except ValueError as exc:
        if path.exists():
            part.unlink()
        else:
            _set_aside(part, f"it was cut off as it was written: {exc}")
        return
    os.replace(part, path)


def _held(path: Path, lock: Any) -> "contextlib.AbstractContextManager[bool]":
    """``lock``, ``path``'s, held for the block when nobody else holds it: whether it is."""
    return request_deadline.holding(
        functools.partial(_take, lock), functools.partial(_let_go, path, lock)
    )


@contextlib.contextmanager
def taken(path: Path) -> Iterator[Left | None]:
    """What ``path`` holds, for the block to enter in the log: once it is ``done`` the file is
    removed. None: its owner still runs, another process is entering it, or it is gone."""
    lock = _lock_of(path)
    with _held(path, lock) as mine:
        if not mine:
            yield None
            return
        _finish_save(path)
        left = _read(path)
        yield left
        if left is not None and left.done:
            path.unlink(missing_ok=True)


def clear_locks(at: Path, alone: set[str]) -> list[str]:
    """Remove the locks in ``at`` that a process killed before it wrote its file, or after it removed
    it, left alone. Answers why each that cannot be used cannot; raises OSError when the folder
    cannot be read.

    ``alone``: the names of those found alone, kept by the caller from one look to the next. One is
    removed at the second look that finds it: an owner of an earlier version opens its lock and then
    locks it without a look at whether it is still in place, and must not lose it in between."""
    try:
        names = set(os.listdir(at))
    except FileNotFoundError:
        alone.clear()
        return []  # nothing was ever kept here
    refused: list[str] = []
    before = set(alone)
    alone.clear()
    for name in sorted(names):
        lock_path = at / name
        beside = {lock_path.with_suffix(kept).name for kept in _KEPT}
        if lock_path.suffix != ".lock" or names & beside:
            continue
        alone.add(name)
        if name not in before:
            continue
        path = lock_path.with_suffix(".json")
        try:
            with _held(path, _lock_of(path)):
                pass  # letting it go removes its file
        except OSError as exc:  # it keeps no file out of the log
            refused.append(f"the lock {lock_path} cannot be used: {exc}")
    return refused


def left_in(at: Path) -> "tuple[dict[str, list[Path]], int]":
    """The files in ``at`` by the schema of the log they are of, one whose save was cut off
    included; and how many are set aside. Raises OSError when the folder cannot be read."""
    try:
        with os.scandir(at) as entries:
            names = [Path(entry.name) for entry in entries]
    except FileNotFoundError:
        return {}, 0  # nothing was ever kept here
    found: dict[str, list[Path]] = {}
    for path in sorted({at / n.with_suffix(".json") for n in names if n.suffix in _KEPT}):
        found.setdefault(path.name.split(".", 1)[0], []).append(path)
    return found, sum(name.suffix == ".damaged" for name in names)


def application_state() -> Any | None:
    """The state of the application this process loaded; None in a process that never loaded it (a
    tool with a writer of its own), which serves no org and has no control plane. The writer's own
    threads ask, and they never load it: an import begun on one of them would run beside whatever
    the process does meanwhile, which would find the module half made."""
    if "provisa.api.app" not in sys.modules:
        return None
    from provisa.api.app import state

    return state


def served_record_db(schema: str) -> Any | None:
    """The record store of the org environment whose log is in ``schema``, once this process serves
    it; None until then. An org nobody has asked for yet has its entries when it is first served."""
    state = application_state()
    if state is None:
        return None
    for runtime in state.org_registry.every_runtime():
        if runtime.record_db is not None and runtime.record_db.search_path == schema:
            return runtime.record_db
    return None


async def org_is_gone(schema: str, left: Left) -> bool | None:
    """Whether the org or environment whose log was in ``schema`` has been deleted. None: that cannot
    be told yet, for the application is still starting, or is not loaded in this process."""
    from provisa.audit.query_log import log_schema_exists
    from provisa.audit.store_call import CALL_S, store_call
    from provisa.core import process_region
    from provisa.core.database import Database
    from provisa.core.env_store import list_envs
    from provisa.core.environments import org_schema
    from provisa.core.regions import DEFAULT_REGION

    region = process_region.region()
    if left.region != region or left.org_id is None:
        return False  # another region's log: that region's servers say
    state = application_state()
    if state is None:
        return None
    if region == DEFAULT_REGION:
        # The log is in the control plane's tenant database, and its schema goes with its org.
        if state.tenant_engine is None:
            return None
        log_db = Database(state.tenant_engine, name="org-record", search_path=schema)
        with store_call(CALL_S, log_db):
            return not await log_schema_exists(log_db)
    # The store a region's log was in is named by the org's model, which went with the org: the
    # control plane says which environments there are.
    if state.admin_db is None:
        return None
    with store_call(CALL_S, state.admin_db):
        envs = await list_envs(state.admin_db, left.org_id)
    return schema not in {org_schema(left.org_id, env["name"], region=region) for env in envs}


@dataclass(frozen=True)
class GapFiles:
    """The folder one process's audit writer keeps its files in and looks for others' in."""

    at: Path
    record_db_of: Any = served_record_db  # Callable[[str], Any | None]
    gone: Any = org_is_gone  # Callable[[str, Left], Awaitable[bool | None]]
