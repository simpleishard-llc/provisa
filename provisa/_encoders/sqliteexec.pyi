# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2444: provisa._encoders.sqliteexec (rust/ops/sqliteexec), the SQLite files the compiled
# adapter reads.

from typing import final

class SQLiteRefused(Exception):
    """SQLite does not take a statement, or does not open the file: ``args`` are its result code
    and its message."""

@final
class File:
    """One file's read-only connections, at most ``most`` of them, opened as they are needed."""

    def __new__(cls, path: str, most: int) -> File:
        """``path`` is absolute. SQLiteRefused for any other."""

    def check(self, sql: str, count: int) -> int | None:
        """How many columns ``sql`` gives, a read written with ``$1`` to ``$count``. None when no
        connection is lent: a writer holds the file, or as many as may be are reading it.
        SQLiteRefused for a statement this SQLite does not take, and for a file in WAL mode."""

    @property
    def away(self) -> bool:
        """Whether nothing is read of it now: it is closed, or a writer holds it."""

    def pause(self) -> None:
        """Begins no read of the file until ``resume``, for a writer."""

    def let_go(self, wait_s: float) -> bool:
        """Whether every connection of a paused file is closed, waiting at most ``wait_s`` for the
        reads under way."""

    def resume(self) -> None:
        """The writer that paused it has ended: once for each ``pause``."""

    def close(self) -> None:
        """Reads nothing more of the file, ever."""

    def counts(self) -> tuple[int, int]:
        """The connections lent, and those open and idle."""
