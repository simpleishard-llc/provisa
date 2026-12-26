# Copyright (c) 2026 Kenneth Stott
# Canary: 49b1c508-c259-424e-a0cb-1c0521a0bef4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SQLite source's file as the compiled adapter reads it (REQ-2444).

The adapter's SQLite is a second one in the process, beside the one Python's ``sqlite3`` links.
SQLite's file locks are the process's own, so neither sees the other's, and either one closing the
file drops both's. So the adapter's connections are a holder of the file like DuckDB's
(``federation.file_locks``): a write in this process lets the reads under way end, has every one of
the adapter's connections closed, and has them opened again once it is over."""

# Requirements: REQ-2444, REQ-1997

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from provisa._encoders import sqliteexec
from provisa.core import request_deadline
from provisa.federation import file_locks
from provisa.security.source_errors import SaidByDatabase, told

#: The most connections open on one file. As many run at once as the machine has processors; past
#: that they are held by clients that read their answers slowly.
_MOST = 64

#: How long a write waits for the reads under way before it looks at its own deadline again.
_LOOK_S = 0.25


class FileStatementFailed(SaidByDatabase, RuntimeError):
    """A statement failed in the adapter's SQLite, whose text this is."""


def failed_file_statement(said: str) -> Exception:
    """The error of a statement the adapter's SQLite failed with ``said``, told as the driver's own
    is (REQ-2087)."""
    return told(FileStatementFailed(said), of_a_role=True)


class SQLiteFile:
    """The adapter's read-only connections to the file at ``path``, from its source's opening to
    its closing."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.file = sqliteexec.File(path, _MOST)
        self._holder = file_locks.register(path, self._paused)

    @contextmanager
    def _paused(self) -> Iterator[None]:
        with request_deadline.holding(self.file.pause, self.file.resume):
            while not self.file.let_go(_LOOK_S):
                request_deadline.check()
            yield

    def close(self) -> None:
        file_locks.unregister(self.path, self._holder)
        self.file.close()
