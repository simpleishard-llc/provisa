# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0f4f0e-93c5-4c1c-8a57-d2b8e17f3a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The gaps a process had not written when it stopped (REQ-2410), kept in this node's data folder
until a later process writes their entries.

A file holds one gap: the org, its region, the schema of its log, when the gap began and ended and
how many records are missing. No record, no text and no address of a store is in it.

A file is removed once its entry is committed, so a process that ends between the two leaves a gap
that is entered twice, never one that is not entered.
"""

# Requirements: REQ-2410

from __future__ import annotations

import json
import logging
import os
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.audit.gaps import Gap

log = logging.getLogger(__name__)

_FOLDER = "audit-gaps"


def folder() -> Path:
    from provisa.core.org_files import data_dir

    return data_dir() / _FOLDER


def served_record_db(schema: str) -> Any | None:
    """The record store of the org environment whose log is in ``schema``, once this process serves
    it; None until then. An org nobody has asked for yet has its entries when it is first served."""
    from provisa.api.app import state

    for runtime in state.org_registry.every_runtime():
        if runtime.record_db is not None and runtime.record_db.search_path == schema:
            return runtime.record_db
    return None


class GapFiles:
    """The gap files of one folder, as one process's writer uses them."""

    def __init__(
        self, at: Path, record_db_of: Callable[[str], Any | None] = served_record_db
    ) -> None:
        self._at = at
        self._record_db_of = record_db_of
        self._found: list[Path] = []
        #: The records missing by the files whose entry this process has tried to write.
        self.records_missing = 0

    def save(self, gaps: "Iterable[Gap]") -> int:
        """Keep ``gaps``; how many records they are of."""
        self._at.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept = 0
        for gap in gaps:
            row = gap.row()
            said = {
                **row,
                "schema": gap.record_db.search_path,
                "started_at": row["started_at"].isoformat(),
                "ended_at": row["ended_at"].isoformat(),
            }
            path = self._at / f"{uuid.uuid4().hex}.json"
            part = path.with_suffix(".part")
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                json.dump(said, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(part, path)
            kept += gap.missing
        return kept

    def look(self) -> None:
        """Find what earlier processes left."""
        self._found = sorted(self._at.glob("*.json"))

    @property
    def waiting(self) -> bool:
        return bool(self._found)

    async def write(
        self, insert: Callable[[Any, list[dict[str, Any]]], Awaitable[None]]
    ) -> Exception | None:
        """Write the entries of the files found, and remove each. One whose org is not served yet
        or whose store fails stays; the last failure is answered. One process of a node writes at
        a time."""
        from provisa.core.host_lock import FileLock

        lock = FileLock(self._at / ".lock")
        if not lock.try_acquire():
            return None
        failed: Exception | None = None
        left: list[Path] = []
        missing = 0
        try:
            for path in self._found:
                try:
                    said = json.loads(path.read_text())
                    row = {
                        "tenant_id": said["tenant_id"],
                        "region": said["region"],
                        "started_at": datetime.fromisoformat(said["started_at"]),
                        "ended_at": datetime.fromisoformat(said["ended_at"]),
                        "missing": said["missing"],
                    }
                    schema = said["schema"]
                except FileNotFoundError:
                    continue  # another process has written its entry
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log.error("audit gap file %s cannot be read: %r", path, exc)
                    continue
                record_db = self._record_db_of(schema)
                if record_db is None:
                    left.append(path)
                    continue
                try:
                    await insert(record_db, [row])
                except Exception as exc:
                    failed = exc
                    left.append(path)
                    missing += row["missing"]
                    continue
                path.unlink()
                log.warning(
                    "audit log for org %s has a gap: %d record(s) dropped between %s and %s, "
                    "before this process started",
                    row["tenant_id"],
                    row["missing"],
                    said["started_at"],
                    said["ended_at"],
                )
        finally:
            lock.release()
        self._found, self.records_missing = left, missing
        return failed
