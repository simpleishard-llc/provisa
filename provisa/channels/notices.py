# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4a2d71-6c38-4f05-a8b2-1d7e5c3f9a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What every Provisa MCP result carries about channels until the person acts on it (REQ-2411).

MCP clients hear from the server only when they make a request, so the notices ride on every tool
result, beside the answer the agent asked for:

- a pending invitation: the channel, who invited them, and how to accept, which only the person
  does, in Provisa; until they accept or decline;
- unread posts: one line per channel, such as ``3 new posts in #pricing``; until they read them.

A notice carries no post content and no data.
"""

# Requirements: REQ-2411

from __future__ import annotations

from typing import TYPE_CHECKING

from provisa.channels import store

if TYPE_CHECKING:
    from provisa.core.database import Database

#: The key the notices are carried under in a tool result.
KEY = "channel_notices"

#: Where the person accepts or declines: Provisa's own page, never an MCP tool.
ACCEPT_WHERE = "the Channels page in Provisa (or POST /admin/channels/invitations/{id}/accept)"


def _invitation_line(inv: store.Invitation) -> str:
    where = ACCEPT_WHERE.format(id=inv.id)
    return (
        f"Channel invitation: {inv.invited_by} invited you to #{inv.channel}. "
        f"Only you can accept or decline it, in {where}; an agent cannot accept for you."
    )


def _unread_line(channel: str, count: int) -> str:
    posts = "post" if count == 1 else "posts"
    return f"{count} new {posts} in #{channel}: read them with read_channel."


def text(lines: list[str]) -> str:
    """The notices as the one text block an agent reads beside a tool's answer."""
    return "Provisa channels: " + " ".join(lines)


async def for_person(model_db: "Database", user_id: str) -> list[str]:
    """The notices ``user_id`` is owed now: pending invitations first, then unread posts. Empty
    when there is nothing to act on."""
    async with model_db.acquire() as conn:
        invitations = await store.pending_invitations(conn, user_id)
        unread = await store.unread(conn, user_id)
    return [_invitation_line(i) for i in invitations] + [
        _unread_line(name, count) for name, count in unread.items()
    ]
