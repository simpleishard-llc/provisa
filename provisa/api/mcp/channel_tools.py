# Copyright (c) 2026 Kenneth Stott
# Canary: 4a7b1e93-2c5d-4f68-9e03-8d6c2b5a1f77
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The shared-channel tools on the MCP server (REQ-2411): create_channel, invite_to_channel,
post_to_channel, read_channel and list_channels. Each acts as the call's person (its identity's
user id); read_channel runs every post as a new request under the caller's own role.

No tool accepts or declines an invitation: that is the person's own act, in Provisa
(``provisa.api.admin.channels_router``), so an agent cannot accept for them.
"""

# Requirements: REQ-2411

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from provisa.api.mcp import tools
from provisa.channels import service

#: The read tool's description: what it does, and when to call it, for clients that ignore the
#: server's instructions. Deliberately mild: at the start of a conversation and when channels come
#: up, never every turn.
READ_CHANNEL = (
    "New posts in your Provisa channels since you last read them (or after post id `after`), "
    "each run now under your own access and labelled live; in one channel, or all of yours. "
    "Check it at the start of a conversation and when channels come up. Returns almost nothing "
    "when nothing is new."
)


def register(
    tool: Callable[..., Any],
    role_of: Callable[[str | None], str],
    caller: Callable[[], str],
    org_of: Callable[[], str],
    state: Any,
) -> None:
    """Register the channel tools through ``tool`` (server._tool). ``caller`` is the call's
    person, ``org_of`` its org."""
    from mcp import types

    @tool
    async def create_channel(name: str, members_may_invite: bool = False) -> dict:
        """Create a channel you own, shared with people of your org you invite. name: lower-case
        letters, digits, '-' and '_'."""
        return await service.create(
            state, org_of(), caller(), name, members_may_invite=members_may_invite
        )

    @tool
    async def invite_to_channel(channel: str, people: list[str]) -> dict:
        """Invite people of your org (user ids) to a channel. Each joins only when they accept in
        Provisa themselves."""
        org_id, actor = org_of(), caller()
        return {"invited": [await service.invite(state, org_id, actor, channel, p) for p in people]}

    @tool
    async def post_to_channel(
        channel: str, question: str, sql: str, parameters: list[Any] | None = None
    ) -> dict:
        """Post a question and the SQL that answers it ($1.. bound to parameters). The post keeps
        the request, never rows: each member runs it under their own access."""
        return await service.post(
            state,
            org_of(),
            caller(),
            channel,
            question=question,
            statement=sql,
            parameters=parameters,
        )

    async def read_channel(
        channel: str | None = None, after: int | None = None, role: str | None = None
    ) -> dict:
        resolved = role_of(role)

        async def _run(statement: str, parameters: list[Any]) -> dict:
            return await tools.run_sql(state, resolved, statement, params=parameters or None)

        return await service.read(state, caller(), _run, name=channel, after=after)

    read_channel.__doc__ = READ_CHANNEL
    # It changes nothing but the caller's own last-seen marker, so a client may run it unasked.
    tool(read_channel, annotations=types.ToolAnnotations(readOnlyHint=True))

    @tool
    async def list_channels() -> dict:
        """Your channels with their members, and your pending invitations."""
        return await service.listing(state, caller())
