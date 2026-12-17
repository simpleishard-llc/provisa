# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f7c2e-8d43-4a96-b0e1-3c9a6d2f7e18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Channels, members, invitations and posts in the org's model store (REQ-2411).

- Anyone creates a channel (:func:`create`) and owns it; the owner is its first member.
- The owner invites people of the same org (:func:`invite`; the org check is the caller's, with
  :func:`same_org`), and members may too when the owner allows it. An invitee is a member only
  after their own accept (:func:`decide`), which no MCP tool makes.
- The owner removes members and archives the channel; anyone leaves (:func:`leave`). When the
  owner leaves, the channel turns read-only until a new owner is assigned.
- A post (:func:`post`) is an immutable request: the statement and its resolved parameters, the
  poster (a label, never used for access), the time and the model version then. It holds no rows.
- A member's ``last_seen_post`` is the newest post they have read: :func:`posts_after` reads the
  posts after it (or after a marker the reader names) and :func:`mark_seen` moves it forward.

A channel is seen only by its members: to anyone else it does not exist (``channel.not_found``),
so no one browses other people's channels.
"""

# Requirements: REQ-2411

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, func, insert, select, update

from provisa.core.schema_org import channel_invitations, channel_members, channel_posts, channels

if TYPE_CHECKING:
    from provisa.core.database import Connection

_c = channels
_m = channel_members
_i = channel_invitations
_p = channel_posts

ACCEPTED = "accepted"
DECLINED = "declined"

#: A channel's name: lower-case letters, digits, '-' and '_', as people write it after '#'.
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")


class ChannelRefused(ValueError):
    """An act on a channel that is refused: ``code`` names why."""

    def __init__(self, code: str, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class Invitation:
    id: int
    channel: str
    invited_by: str
    invitee: str
    created_at: datetime


@dataclass(frozen=True)
class Channel:
    id: int
    name: str
    owner: str
    members_may_invite: bool
    created_at: datetime
    archived_at: datetime | None
    owner_left_at: datetime | None
    members: tuple[str, ...]
    invitations: tuple[Invitation, ...]

    @property
    def read_only(self) -> bool:
        return self.archived_at is not None or self.owner_left_at is not None


@dataclass(frozen=True)
class Post:
    id: int
    channel: str
    poster: str
    question: str
    statement: str
    parameters: tuple[Any, ...]
    model_version: int
    posted_at: datetime


def channel_name(raw: str) -> str:
    """The channel ``raw`` names, written with or without its leading '#'; refused by name when it
    is no channel name."""
    name = raw.strip().removeprefix("#")
    if NAME.match(name) is None:
        raise ChannelRefused(
            "channel.name_invalid",
            f"{raw!r} is no channel name: use lower-case letters, digits, '-' and '_', "
            "starting with a letter or digit, at most 80 characters",
            name=raw,
        )
    return name


async def same_org(state: Any, user_id: str, org_id: str) -> bool:
    """Whether ``user_id`` is in ``org_id``, by the membership rule every session binds an org by
    (``provisa.api.mcp.local_principal.in_org``)."""
    from provisa.api.mcp.local_principal import in_org

    return await in_org(state, user_id, org_id)


async def _row(conn: "Connection", name: str) -> Any:
    found = (await conn.execute_core(select(_c).where(_c.c.name == name))).first()
    if found is None:
        raise ChannelRefused("channel.not_found", f"there is no channel #{name}", channel=name)
    return found


async def _is_member(conn: "Connection", channel_id: int, user_id: str) -> bool:
    held = await conn.execute_core(
        select(_m.c.user_id).where(_m.c.channel_id == channel_id, _m.c.user_id == user_id)
    )
    return held.first() is not None


async def _member_row(conn: "Connection", name: str, user_id: str) -> Any:
    """The channel ``name`` when ``user_id`` is a member; to anyone else it does not exist."""
    row = await _row(conn, name)
    if not await _is_member(conn, row.id, user_id):
        raise ChannelRefused("channel.not_found", f"there is no channel #{name}", channel=name)
    return row


def _writable(row: Any) -> None:
    if row.archived_at is not None:
        raise ChannelRefused(
            "channel.archived", f"#{row.name} is archived: it is read-only", channel=row.name
        )
    if row.owner_left_at is not None:
        raise ChannelRefused(
            "channel.read_only",
            f"#{row.name} is read-only: its owner left, and an admin has to assign a new owner",
            channel=row.name,
        )


def _owner_only(row: Any, actor: str, act: str) -> None:
    if row.owner_id != actor:
        raise ChannelRefused(
            "channel.owner_only",
            f"only the owner of #{row.name} may {act}",
            channel=row.name,
            act=act,
        )


async def create(
    conn: "Connection", name: str, owner: str, *, members_may_invite: bool = False
) -> int:
    """Create the channel ``name`` owned by ``owner``, its first member; returns its id."""
    name = channel_name(name)
    taken = await conn.execute_core(select(_c.c.id).where(_c.c.name == name))
    if taken.first() is not None:
        raise ChannelRefused("channel.name_taken", f"#{name} already exists", channel=name)
    made = await conn.execute_core(
        insert(_c)
        .values(name=name, owner_id=owner, members_may_invite=members_may_invite)
        .returning(_c.c.id)
    )
    channel_id = int(made.scalar_one())
    await conn.execute_core(insert(_m).values(channel_id=channel_id, user_id=owner))
    return channel_id


async def invite(conn: "Connection", name: str, inviter: str, invitee: str) -> Invitation:
    """Invite ``invitee`` to ``name``. The inviter is its owner, or a member when the owner lets
    members invite. ``invitee``'s org is checked by the caller (:func:`same_org`)."""
    row = await _member_row(conn, channel_name(name), inviter)
    _writable(row)
    if row.owner_id != inviter and not row.members_may_invite:
        _owner_only(row, inviter, "invite people")
    if await _is_member(conn, row.id, invitee):
        raise ChannelRefused(
            "channel.already_member",
            f"{invitee} is already a member of #{row.name}",
            channel=row.name,
            invitee=invitee,
        )
    pending = await conn.execute_core(
        select(_i.c.id).where(
            _i.c.channel_id == row.id, _i.c.invitee_id == invitee, _i.c.decision.is_(None)
        )
    )
    if pending.first() is not None:
        raise ChannelRefused(
            "channel.already_invited",
            f"{invitee} already has an invitation to #{row.name}",
            channel=row.name,
            invitee=invitee,
        )
    made = await conn.execute_core(
        insert(_i)
        .values(channel_id=row.id, invitee_id=invitee, invited_by=inviter)
        .returning(_i.c.id, _i.c.created_at)
    )
    new = made.one()
    return Invitation(int(new.id), row.name, inviter, invitee, new.created_at)


async def decide(conn: "Connection", invitation_id: int, user_id: str, *, accept: bool) -> str:
    """The person ``user_id`` accepts or declines their own pending invitation; returns the
    channel's name. Accepting makes them a member."""
    found = (
        await conn.execute_core(
            select(_i.c.channel_id, _c.c.name)
            .join(_c, _c.c.id == _i.c.channel_id)
            .where(_i.c.id == invitation_id, _i.c.invitee_id == user_id, _i.c.decision.is_(None))
        )
    ).first()
    if found is None:
        raise ChannelRefused(
            "channel.invitation_not_found",
            f"you have no pending channel invitation {invitation_id}",
            invitation=invitation_id,
        )
    await conn.execute_core(
        update(_i)
        .where(_i.c.id == invitation_id)
        .values(decision=ACCEPTED if accept else DECLINED, decided_at=func.now())
    )
    if accept and not await _is_member(conn, found.channel_id, user_id):
        await conn.execute_core(insert(_m).values(channel_id=found.channel_id, user_id=user_id))
    return str(found.name)


async def leave(conn: "Connection", name: str, user_id: str) -> bool:
    """``user_id`` leaves ``name``. True when they owned it: it turns read-only until an admin
    assigns a new owner (never handed over automatically)."""
    row = await _member_row(conn, channel_name(name), user_id)
    await conn.execute_core(delete(_m).where(_m.c.channel_id == row.id, _m.c.user_id == user_id))
    owned = row.owner_id == user_id
    if owned:
        await conn.execute_core(
            update(_c).where(_c.c.id == row.id).values(owner_left_at=func.now())
        )
    return owned


async def remove(conn: "Connection", name: str, actor: str, member: str) -> None:
    """The owner ``actor`` removes ``member`` from ``name``."""
    row = await _member_row(conn, channel_name(name), actor)
    _owner_only(row, actor, "remove members")
    if member == actor:
        raise ChannelRefused(
            "channel.owner_cannot_be_removed",
            f"the owner of #{row.name} leaves it rather than removing themselves",
            channel=row.name,
        )
    gone = await conn.execute_core(
        delete(_m).where(_m.c.channel_id == row.id, _m.c.user_id == member)
    )
    if gone.rowcount != 1:
        raise ChannelRefused(
            "channel.not_a_member",
            f"{member} is not a member of #{row.name}",
            channel=row.name,
            member=member,
        )


async def archive(conn: "Connection", name: str, actor: str, *, archived: bool) -> None:
    """The owner ``actor`` archives ``name`` (read-only, kept and restorable) or restores it."""
    row = await _member_row(conn, channel_name(name), actor)
    _owner_only(row, actor, "archive or restore it")
    await conn.execute_core(
        update(_c).where(_c.c.id == row.id).values(archived_at=func.now() if archived else None)
    )


def _parameters(parameters: list[Any] | None) -> list[Any]:
    values = list(parameters or [])
    for value in values:
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ChannelRefused(
                "channel.parameter_invalid",
                f"a post's parameter is a string, number, boolean or null, not {value!r}",
            )
    return values


async def post(
    conn: "Connection",
    name: str,
    poster: str,
    *,
    question: str,
    statement: str,
    parameters: list[Any] | None,
    model_version: int,
) -> Post:
    """Post to ``name`` the request ``statement`` with its resolved ``parameters``, asked as
    ``question``, at ``model_version``. The poster is kept as the post's label only."""
    row = await _member_row(conn, channel_name(name), poster)
    _writable(row)
    if not question.strip():
        raise ChannelRefused("channel.question_required", "a post says what it asks")
    if not statement.strip():
        raise ChannelRefused("channel.statement_required", "a post carries the statement it ran")
    values = _parameters(parameters)
    made = await conn.execute_core(
        insert(_p)
        .values(
            channel_id=row.id,
            poster_id=poster,
            question=question,
            statement=statement,
            parameters=values,
            model_version=model_version,
        )
        .returning(_p.c.id, _p.c.posted_at)
    )
    new = made.one()
    return Post(
        int(new.id),
        row.name,
        poster,
        question,
        statement,
        tuple(values),
        model_version,
        new.posted_at,
    )


async def posts_after(
    conn: "Connection", user_id: str, *, name: str | None = None, after: int | None = None
) -> list[Post]:
    """The posts ``user_id`` has not read, oldest first: in ``name``, or in every channel they
    are a member of. With no ``after``, the posts others made after the member's last-seen post;
    with ``after``, every post after that one, theirs included."""
    query = (
        select(
            _p.c.id,
            _c.c.name,
            _p.c.poster_id,
            _p.c.question,
            _p.c.statement,
            _p.c.parameters,
            _p.c.model_version,
            _p.c.posted_at,
        )
        .join(_c, _c.c.id == _p.c.channel_id)
        .join(_m, and_(_m.c.channel_id == _p.c.channel_id, _m.c.user_id == user_id))
        .order_by(_p.c.id)
    )
    if name is not None:
        row = await _member_row(conn, channel_name(name), user_id)
        query = query.where(_p.c.channel_id == row.id)
    if after is None:
        query = query.where(_p.c.id > _m.c.last_seen_post, _p.c.poster_id != user_id)
    else:
        query = query.where(_p.c.id > after)
    return [
        Post(
            int(r.id),
            r.name,
            r.poster_id,
            r.question,
            r.statement,
            tuple(r.parameters),
            int(r.model_version),
            r.posted_at,
        )
        for r in (await conn.execute_core(query)).fetchall()
    ]


async def mark_seen(conn: "Connection", user_id: str, posts: list[Post]) -> None:
    """Move ``user_id``'s last-seen marker in each channel of ``posts`` up to the newest read."""
    newest: dict[str, int] = {}
    for p in posts:
        newest[p.channel] = max(newest.get(p.channel, 0), p.id)
    for name, post_id in newest.items():
        channel_id = select(_c.c.id).where(_c.c.name == name).scalar_subquery()
        await conn.execute_core(
            update(_m)
            .where(
                _m.c.channel_id == channel_id,
                _m.c.user_id == user_id,
                _m.c.last_seen_post < post_id,
            )
            .values(last_seen_post=post_id)
        )


async def _invitations(conn: "Connection", *where: Any) -> list[Invitation]:
    rows = await conn.execute_core(
        select(_i.c.id, _c.c.name, _i.c.invited_by, _i.c.invitee_id, _i.c.created_at)
        .join(_c, _c.c.id == _i.c.channel_id)
        .where(_i.c.decision.is_(None), *where)
        .order_by(_i.c.id)
    )
    return [
        Invitation(int(r.id), r.name, r.invited_by, r.invitee_id, r.created_at)
        for r in rows.fetchall()
    ]


async def pending_invitations(conn: "Connection", user_id: str) -> list[Invitation]:
    """``user_id``'s invitations not yet accepted or declined, oldest first."""
    return await _invitations(conn, _i.c.invitee_id == user_id)


async def mine(conn: "Connection", user_id: str) -> list[Channel]:
    """The channels ``user_id`` is a member of, by name, with their members and pending
    invitations."""
    rows = (
        await conn.execute_core(
            select(_c)
            .join(_m, and_(_m.c.channel_id == _c.c.id, _m.c.user_id == user_id))
            .order_by(_c.c.name)
        )
    ).fetchall()
    if not rows:
        return []
    ids = [r.id for r in rows]
    members: dict[int, list[str]] = {i: [] for i in ids}
    for m in (
        await conn.execute_core(
            select(_m.c.channel_id, _m.c.user_id)
            .where(_m.c.channel_id.in_(ids))
            .order_by(_m.c.joined_at, _m.c.user_id)
        )
    ).fetchall():
        members[m.channel_id].append(m.user_id)
    invited: dict[str, list[Invitation]] = {r.name: [] for r in rows}
    for inv in await _invitations(conn, _i.c.channel_id.in_(ids)):
        invited[inv.channel].append(inv)
    return [
        Channel(
            int(r.id),
            r.name,
            r.owner_id,
            bool(r.members_may_invite),
            r.created_at,
            r.archived_at,
            r.owner_left_at,
            tuple(members[r.id]),
            tuple(invited[r.name]),
        )
        for r in rows
    ]


async def unread(conn: "Connection", user_id: str) -> dict[str, int]:
    """By channel name, how many posts others made after ``user_id``'s last-seen post."""
    rows = await conn.execute_core(
        select(_c.c.name, func.count(_p.c.id))
        .select_from(_m)
        .join(_c, _c.c.id == _m.c.channel_id)
        .join(
            _p,
            and_(
                _p.c.channel_id == _m.c.channel_id,
                _p.c.id > _m.c.last_seen_post,
                _p.c.poster_id != _m.c.user_id,
            ),
        )
        .where(_m.c.user_id == user_id)
        .group_by(_c.c.name)
        .order_by(_c.c.name)
    )
    return {r[0]: int(r[1]) for r in rows.fetchall()}
