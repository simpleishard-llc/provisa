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

The file is written before a stopping process tries the store a last time, so one that is killed
while it waits has kept it. It is removed once what it holds is committed. A process killed between
the two leaves a file whose entries are in the log already: they are not entered again
(``query_log.log_gaps``, ``query_log.log_kept``). One killed after its last rows were committed and
before it replaced its file leaves a gap that counts those rows too.
"""

# Requirements: REQ-2410, REQ-689

from __future__ import annotations

import contextlib
import json
import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_FOLDER = "audit-gaps"
_GAP_KEYS = {"tenant_id": (str, type(None)), "region": str, "missing": int}
_GAP_TIMES = ("started_at", "ended_at")


def folder() -> Path:
    from provisa.core.org_files import data_dir

    return data_dir() / _FOLDER


def _lock_of(path: Path) -> Any:
    from provisa.core.host_lock import FileLock

    return FileLock(path.with_suffix(".lock"))


class OwnFile:
    """The file of one log's writer, which only it writes."""

    def __init__(self, at: Path, schema: str) -> None:
        self._path = at / f"{schema}.{uuid.uuid4().hex}.json"
        self._lock = _lock_of(self._path)

    def save(self, gaps: list[dict[str, Any]], denials: list[dict[str, Any]]) -> None:
        """Keep these, in place of what was kept before. ``denials``: :func:`denial`'s."""
        if not gaps and not denials:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self._lock.held and not self._lock.try_acquire():
            raise OSError(f"{self._lock.path} is held by another process")
        said = {
            "gaps": [{**gap, **{at: gap[at].isoformat() for at in _GAP_TIMES}} for gap in gaps],
            "denials": denials,
        }
        part = self._path.with_suffix(".part")
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(said, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, self._path)

    def release(self) -> None:
        """The writer has written all it could: another may take the file up."""
        if self._lock.held:
            _let_go(self._path, self._lock)


def _let_go(path: Path, lock: Any) -> None:
    """Release ``lock``, and remove its file with ``path`` gone. Another that opens it meanwhile
    holds a lock on a file nobody reads: there is nothing left to take up."""
    done = not path.exists()
    lock.release()
    if done:
        lock.path.unlink(missing_ok=True)


def denial(row: dict[str, Any], env: str | None) -> dict[str, Any]:
    """``row`` of the query audit log as a file holds it. ``env``: the environment whose stage and
    commit it is still to name; None: a deployment without a control plane."""
    said = {
        "row": {
            **row,
            "query_text_enc": row["query_text_enc"].hex(),
            "logged_at": row["logged_at"].isoformat(),
        },
        "env": env,
    }
    json.dumps(said)  # a value with no JSON form is this record's own fault, not the file's
    return said


@dataclass
class Left:
    """What one file holds, for the process that has taken it up."""

    path: Path
    gaps: list[dict[str, Any]]
    #: Rows of the query audit log, and the environment each is to name (:func:`denial`).
    denials: list[tuple[dict[str, Any], str | None]]
    done: bool = field(default=False, init=False)

    @property
    def missing(self) -> int:
        return sum(gap["missing"] for gap in self.gaps) + len(self.denials)

    @property
    def org_id(self) -> str | None:
        rows = [*self.gaps, *(row for row, _env in self.denials)]
        return rows[0]["tenant_id"] if rows else None

    @property
    def region(self) -> str | None:
        rows = [*self.gaps, *(row for row, _env in self.denials)]
        return rows[0]["region"] if rows else None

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


def _denial(said: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    from provisa.audit.query_log import ROW_KEYS

    row = said["row"]
    if row.keys() != ROW_KEYS:
        raise ValueError(f"a row's columns are not the log's: {sorted(row.keys() ^ ROW_KEYS)}")
    return {
        **row,
        "query_text_enc": bytes.fromhex(row["query_text_enc"]),
        "logged_at": _time(row["logged_at"]),
    }, said["env"]


def _read(path: Path) -> Left | None:
    try:
        said = json.loads(path.read_text())
        return Left(path, [_gap(g) for g in said["gaps"]], [_denial(d) for d in said["denials"]])
    except FileNotFoundError:
        return None  # its entries are written
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        _set_aside(path, f"it is damaged: {exc!r}")
        return None


@contextlib.contextmanager
def taken(path: Path) -> Iterator[Left | None]:
    """What ``path`` holds, for the block to enter in the log: once it is ``done`` the file is
    removed. None: its owner still runs, another process is entering it, or it is gone."""
    lock = _lock_of(path)
    if not lock.try_acquire():
        yield None
        return
    try:
        left = _read(path)
        yield left
        if left is not None and left.done:
            path.unlink(missing_ok=True)
    finally:
        _let_go(path, lock)


def left_in(at: Path) -> dict[str, list[Path]]:
    """The files in ``at`` by the schema of the log they are of."""
    found: dict[str, list[Path]] = {}
    for path in sorted(at.glob("*.json")):
        found.setdefault(path.name.split(".", 1)[0], []).append(path)
    return found


def served_record_db(schema: str) -> Any | None:
    """The record store of the org environment whose log is in ``schema``, once this process serves
    it; None until then. An org nobody has asked for yet has its entries when it is first served."""
    from provisa.api.app import state

    for runtime in state.org_registry.every_runtime():
        if runtime.record_db is not None and runtime.record_db.search_path == schema:
            return runtime.record_db
    return None


async def org_is_gone(schema: str, left: Left) -> bool | None:
    """Whether the org or environment whose log was in ``schema`` has been deleted. None: that cannot
    be told yet, for the application is still starting."""
    from provisa.api.app import state
    from provisa.audit.query_log import log_schema_exists
    from provisa.core import process_region
    from provisa.core.database import Database
    from provisa.core.env_store import list_envs
    from provisa.core.environments import org_schema
    from provisa.core.regions import DEFAULT_REGION

    region = process_region.region()
    if left.region != region or left.org_id is None:
        return False  # another region's log: that region's servers say
    if region == DEFAULT_REGION:
        # The log is in the control plane's tenant database, and its schema goes with its org.
        if state.tenant_engine is None:
            return None
        log_db = Database(state.tenant_engine, name="org-record", search_path=schema)
        return not await log_schema_exists(log_db)
    # The store a region's log was in is named by the org's model, which went with the org: the
    # control plane says which environments there are.
    if state.admin_db is None:
        return None
    envs = await list_envs(state.admin_db, left.org_id)
    return schema not in {org_schema(left.org_id, env["name"], region=region) for env in envs}


@dataclass(frozen=True)
class GapFiles:
    """The folder one process's audit writer keeps its files in and looks for others' in."""

    at: Path
    record_db_of: Any = served_record_db  # Callable[[str], Any | None]
    gone: Any = org_is_gone  # Callable[[str, Left], Awaitable[bool | None]]
