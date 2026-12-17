# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3e9a25-4b16-4c8f-b2d7-5e1a9c6f3b80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every act on a channel, as the MCP tools and the admin API both make it (REQ-2411): the act in
one transaction on the org's model store, then its entry in the org's administrative trail
(``admin_audit_log``). Joins, removals and posts are audited, and so are creating, inviting,
declining, leaving and archiving.

Accepting an invitation (:func:`decide`) is the person's own act: the admin API makes it for the
signed-in person, and no MCP tool calls it.
"""

# Requirements: REQ-2411

from __future__ import annotations

from typing import Any

from provisa.channels import notices, reading, store


def _model_db(state: Any) -> Any:
    return state.model_db


async def _audit(
    state: Any, org_id: str, action: str, actor: str, subject: str, detail: dict
) -> None:
    from provisa.core.org_membership import record_admin_action

    await record_admin_action(
        _model_db(state),
        org_id=org_id,
        action=action,
        actor_id=actor,
        subject_id=subject,
        detail=detail,
    )


def invitation_dict(inv: store.Invitation) -> dict[str, Any]:
    return {
        "id": inv.id,
        "channel": inv.channel,
        "invited_by": inv.invited_by,
        "invitee": inv.invitee,
        "created_at": inv.created_at.isoformat(),
    }


def channel_dict(ch: store.Channel) -> dict[str, Any]:
    return {
        "id": ch.id,
        "name": ch.name,
        "owner": ch.owner,
        "members_may_invite": ch.members_may_invite,
        "created_at": ch.created_at.isoformat(),
        "archived": ch.archived_at is not None,
        "read_only": ch.read_only,
        "members": list(ch.members),
        "invitations": [invitation_dict(i) for i in ch.invitations],
    }


async def create(
    state: Any, org_id: str, actor: str, name: str, *, members_may_invite: bool = False
) -> dict[str, Any]:
    """``actor`` creates and owns the channel ``name``."""
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            channel_id = await store.create(
                conn, name, actor, members_may_invite=members_may_invite
            )
    made = store.channel_name(name)
    await _audit(state, org_id, "channel.created", actor, made, {"channel": made})
    return {"id": channel_id, "name": made, "owner": actor}


async def invite(state: Any, org_id: str, actor: str, name: str, invitee: str) -> dict[str, Any]:
    """``actor`` invites ``invitee``, who must be in the same org, to ``name``."""
    invitee = invitee.strip()
    if not await store.same_org(state, invitee, org_id):
        raise store.ChannelRefused(
            "channel.invitee_not_in_org",
            f"{invitee!r} is not in this org: a channel invites people of its own org only",
            invitee=invitee,
        )
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            made = await store.invite(conn, name, actor, invitee)
    await _audit(
        state,
        org_id,
        "channel.invited",
        actor,
        invitee,
        {"channel": made.channel, "invitation": made.id},
    )
    return invitation_dict(made)


async def decide(
    state: Any, org_id: str, user_id: str, invitation_id: int, *, accept: bool
) -> dict[str, Any]:
    """The person ``user_id`` accepts (joins) or declines their invitation ``invitation_id``."""
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            channel = await store.decide(conn, invitation_id, user_id, accept=accept)
    action = "channel.joined" if accept else "channel.declined"
    await _audit(
        state, org_id, action, user_id, user_id, {"channel": channel, "invitation": invitation_id}
    )
    return {"channel": channel, "joined": accept}


async def leave(state: Any, org_id: str, user_id: str, name: str) -> dict[str, Any]:
    """``user_id`` leaves ``name``; an owner leaving turns it read-only."""
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            owned = await store.leave(conn, name, user_id)
    channel = store.channel_name(name)
    await _audit(
        state, org_id, "channel.left", user_id, user_id, {"channel": channel, "owner": owned}
    )
    return {"channel": channel, "left": True, "read_only": owned}


async def remove(state: Any, org_id: str, actor: str, name: str, member: str) -> dict[str, Any]:
    """The owner ``actor`` removes ``member`` from ``name``."""
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            await store.remove(conn, name, actor, member)
    channel = store.channel_name(name)
    await _audit(state, org_id, "channel.member_removed", actor, member, {"channel": channel})
    return {"channel": channel, "removed": member}


async def archive(
    state: Any, org_id: str, actor: str, name: str, *, archived: bool
) -> dict[str, Any]:
    """The owner ``actor`` archives ``name`` or restores it."""
    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            await store.archive(conn, name, actor, archived=archived)
    channel = store.channel_name(name)
    action = "channel.archived" if archived else "channel.restored"
    await _audit(state, org_id, action, actor, channel, {"channel": channel})
    return {"channel": channel, "archived": archived}


async def post(
    state: Any,
    org_id: str,
    poster: str,
    name: str,
    *,
    question: str,
    statement: str,
    parameters: list[Any] | None,
) -> dict[str, Any]:
    """``poster`` posts the request ``statement`` with ``parameters``, asked as ``question``, to
    ``name``, at the model version now. The post holds no rows."""
    from provisa.core import config_stamp

    async with _model_db(state).acquire() as conn:
        async with conn.transaction():
            version = (await config_stamp.read_on(conn))[config_stamp.MODEL]
            made = await store.post(
                conn,
                name,
                poster,
                question=question,
                statement=statement,
                parameters=parameters,
                model_version=version,
            )
            # The poster has read their own post and everything before it they had read.
            await store.mark_seen(conn, poster, [made])
    await _audit(
        state,
        org_id,
        "channel.posted",
        poster,
        made.channel,
        {"channel": made.channel, "post": made.id},
    )
    return {"id": made.id, "channel": made.channel, "model_version": version, "label": reading.LIVE}


async def read(
    state: Any,
    user_id: str,
    run: reading.Run,
    *,
    name: str | None = None,
    after: int | None = None,
) -> dict[str, Any]:
    """The posts ``user_id`` has not read (``store.posts_after``), each run by ``run`` under their
    own rights, and their last-seen marker moved past them."""
    async with _model_db(state).acquire() as conn:
        posts = await store.posts_after(conn, user_id, name=name, after=after)
    answer = await reading.answered(posts, run)
    if posts:
        async with _model_db(state).acquire() as conn:
            await store.mark_seen(conn, user_id, posts)
    return answer


async def listing(state: Any, user_id: str) -> dict[str, Any]:
    """``user_id``'s channels with their members, and their own pending invitations."""
    async with _model_db(state).acquire() as conn:
        channels = await store.mine(conn, user_id)
        invited = await store.pending_invitations(conn, user_id)
    return {
        "channels": [channel_dict(c) for c in channels],
        "invitations": [invitation_dict(i) for i in invited],
    }


async def owed_notices(state: Any, user_id: str) -> list[str]:
    """The channel notices ``user_id`` is owed now (``notices.for_person``)."""
    return await notices.for_person(_model_db(state), user_id)
