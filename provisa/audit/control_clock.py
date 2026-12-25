# Copyright (c) 2026 Kenneth Stott
# Canary: 166dc743-4a4c-401b-9ae0-f2ce501909a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A time of this server's clock, by the control database's.

When an account was removed is a time of the control database's clock (``erased_accounts``), and when
a statement finished one of its server's. A record kept at a stop is entered under the name it
should have by which came first (REQ-1312, REQ-2410), so it is kept with its time by the control
database's clock too. That database may be away as the process stops: its clock is read while the
process runs, and carried on by the time that passes here since, which a change of this server's
clock does not touch.
"""

# Requirements: REQ-1312, REQ-2410

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, func, select

if TYPE_CHECKING:
    from provisa.core.database import Database


def server_now() -> datetime:
    return datetime.now(timezone.utc)


async def control_now(control_plane: "Database") -> datetime:
    async with control_plane.acquire() as conn:
        result = await conn.execute_core(
            select(func.clock_timestamp(type_=DateTime(timezone=True)))
        )
        return result.scalar_one()


class ControlClock:
    """The control database's clock, as last read."""

    def __init__(self) -> None:
        # What it said, and when its answer was here (monotonic).
        self._read: tuple[datetime, float] | None = None

    async def read(self, control_plane: "Database") -> None:
        said = await control_now(control_plane)
        self._read = said, time.monotonic()

    def of(self, at: datetime) -> datetime | None:
        """``at``, a time of this server's clock, by the control database's: early by no more than
        its answer took to come. None: it has not been read."""
        read = self._read
        if read is None:
            return None
        said, answered = read
        now = said + timedelta(seconds=time.monotonic() - answered)
        return now - (server_now() - at)
