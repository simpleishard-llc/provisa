# Copyright (c) 2026 Kenneth Stott
# Canary: a391b714-2ce5-4172-99b3-1a7abd701de7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The open MCP sessions (REQ-1900).

A client of the MCP server opens a session and names it on every later request, and each of those
requests may reach any worker of any node. What a session holds between requests is therefore one
row here: who opened it, the tool groups it added (REQ-2246), the log level its client set, and
whether it was sent the license notice (REQ-1137). A session ends when its client ends it, when a
call in it named a role its caller does not hold (REQ-2076), or when it has gone unused for
:data:`IDLE`; its row is then gone, and a request naming it is told there is no such session."""

# Requirements: REQ-1900, REQ-2076, REQ-2246

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.schema_admin import mcp_sessions

if TYPE_CHECKING:
    from provisa.core.database import Database

TABLES = ("mcp_sessions",)

#: How long a session may go unused. A row costs no worker anything, so a client left open over a
#: weekend finds its session; an abandoned one is deleted when a later session opens.
IDLE = timedelta(days=7)
#: How stale a session's last-use mark may be before a request renews it: within it, a request
#: reads the row and writes nothing.
_USE_MARKED_EVERY = timedelta(hours=1)

_t = mcp_sessions.c


@dataclass(frozen=True)
class McpSession:
    """One session, as a request found it."""

    session_id: str
    user_id: str | None
    tool_groups: frozenset[str]
    log_level: str | None


class SessionOver(LookupError):
    """The session ended while a request in it was being served."""

    def __init__(self) -> None:
        super().__init__("this MCP session has ended")


def _now() -> datetime:
    return datetime.now(UTC)


async def open_session(db: "Database", user_id: str | None) -> str:
    """Open a session for ``user_id`` (None: a local client, which presents no credential) and
    return its id. The sessions unused for :data:`IDLE` are deleted."""
    now = _now()
    session_id = uuid.uuid4().hex
    async with db.acquire() as conn:
        await conn.execute_core(delete(mcp_sessions).where(_t.last_used < now - IDLE))
        await conn.execute_core(
            mcp_sessions.insert().values(
                session_id=session_id,
                user_id=user_id,
                tool_groups=[],
                log_level=None,
                license_noticed=False,
                last_used=now,
            )
        )
    return session_id


async def find(db: "Database", session_id: str, user_id: str | None) -> McpSession | None:
    """The open session ``session_id`` of ``user_id``, its last use marked; None when there is
    none, which is also the answer about another principal's session."""
    now = _now()
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(
                    mcp_sessions, (_t.last_used < now - _USE_MARKED_EVERY).label("mark_stale")
                ).where(_t.session_id == session_id, _t.last_used >= now - IDLE)
            )
        ).first()
        if row is None or row.user_id != user_id:
            return None
        if row.mark_stale:
            await _change(conn, session_id, last_used=now)
    return McpSession(session_id, row.user_id, frozenset(row.tool_groups), row.log_level)


async def _change(conn: Any, session_id: str, **values: Any) -> None:
    await conn.execute_core(
        update(mcp_sessions).where(_t.session_id == session_id).values(**values)
    )


async def add_tool_group(db: "Database", session_id: str, group: str) -> frozenset[str]:
    """Add ``group`` to the session's tool groups and return them all. The row is locked while it
    is changed, so two calls on two workers each keep the other's group."""
    async with db.acquire() as conn:
        async with conn.transaction():
            row = (
                await conn.execute_core(
                    select(_t.tool_groups).where(_t.session_id == session_id).with_for_update()
                )
            ).first()
            if row is None:
                raise SessionOver()
            groups = frozenset((*row.tool_groups, group))
            await _change(conn, session_id, tool_groups=sorted(groups))
    return groups


async def set_log_level(db: "Database", session_id: str, level: str) -> None:
    """Keep the log level the session's client asked for."""
    async with db.acquire() as conn:
        await _change(conn, session_id, log_level=level)


async def claim_license_notice(db: "Database", session_id: str) -> bool:
    """Whether the license notice is still to be sent in this session; the first caller, on
    whichever worker, is told so and no later one is."""
    async with db.acquire() as conn:
        claimed = await conn.execute_core(
            update(mcp_sessions)
            .where(_t.session_id == session_id, _t.license_noticed.is_(False))
            .values(license_noticed=True)
        )
    return claimed.rowcount == 1


async def end(db: "Database", session_id: str) -> None:
    """End the session: every worker answers its next request that there is no such session."""
    async with db.acquire() as conn:
        await conn.execute_core(delete(mcp_sessions).where(_t.session_id == session_id))
