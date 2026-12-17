# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e7a52-1f84-4d6b-b0a2-6e8d4f1c7b93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared channels (REQ-2411), first version, on a control plane: a channel's owner invites people
of the same org, who join only by their own accept; a post keeps the request and never rows; each
reader runs it under their own rights, labelled live; the notices every MCP result carries until
acted on; and every join, removal and post in the administrative trail."""

# Requirements: REQ-2411

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from provisa.channels import notices, reading, service, store
from provisa.core.schema_org import admin_audit_log, channel_posts

pytestmark = pytest.mark.unit

_ORG = "default"
_SQL = "SELECT id, region FROM sales.orders WHERE region = $1"


@pytest.fixture
def state(control_plane, monkeypatch):
    members = {"fin", "sales", "ops"}

    async def _same_org(_state: Any, user_id: str, org_id: str) -> bool:
        return org_id == _ORG and user_id in members

    monkeypatch.setattr(store, "same_org", _same_org)
    return SimpleNamespace(model_db=control_plane.org())


async def _trail(state) -> list[tuple[str, str, str]]:
    async with state.model_db.acquire() as conn:
        rows = await conn.execute_core(
            select(
                admin_audit_log.c.action, admin_audit_log.c.actor_id, admin_audit_log.c.subject_id
            ).order_by(admin_audit_log.c.id)
        )
        return [tuple(r) for r in rows.fetchall()]


async def _channel_with(state, *joined: str) -> None:
    await service.create(state, _ORG, "fin", "#q4-review")
    for person in joined:
        invitation = await service.invite(state, _ORG, "fin", "q4-review", person)
        await service.decide(state, _ORG, person, invitation["id"], accept=True)


def _runner(rows_by_statement: dict[str, list[dict]] | None = None, refuse: bool = False):
    ran: list[tuple[str, list]] = []

    async def _run(statement: str, parameters: list) -> dict:
        ran.append((statement, parameters))
        if refuse:
            raise PermissionError("role 'sales' may not read table sales.orders")
        return {"rows": (rows_by_statement or {}).get(statement, [])}

    return _run, ran


async def test_an_invitee_is_a_member_only_after_their_own_accept(state):
    await service.create(state, _ORG, "fin", "q4-review")
    invitation = await service.invite(state, _ORG, "fin", "q4-review", "sales")
    listed = await service.listing(state, "fin")
    (channel,) = listed["channels"]
    assert channel["members"] == ["fin"] and channel["owner"] == "fin"
    assert [i["invitee"] for i in channel["invitations"]] == ["sales"]
    # Not a member yet: the channel does not exist to them, and posting is refused.
    assert (await service.listing(state, "sales"))["channels"] == []
    with pytest.raises(store.ChannelRefused) as refused:
        await service.post(
            state, _ORG, "sales", "q4-review", question="q", statement="SELECT 1", parameters=None
        )
    assert refused.value.code == "channel.not_found"
    # Someone else cannot answer the invitation for them.
    with pytest.raises(store.ChannelRefused) as refused:
        await service.decide(state, _ORG, "fin", invitation["id"], accept=True)
    assert refused.value.code == "channel.invitation_not_found"
    await service.decide(state, _ORG, "sales", invitation["id"], accept=True)
    (channel,) = (await service.listing(state, "sales"))["channels"]
    assert channel["members"] == ["fin", "sales"] and channel["invitations"] == []


async def test_invitations_are_same_org_only(state):
    await service.create(state, _ORG, "fin", "q4-review")
    with pytest.raises(store.ChannelRefused) as refused:
        await service.invite(state, _ORG, "fin", "q4-review", "outsider")
    assert refused.value.code == "channel.invitee_not_in_org"


async def test_only_the_owner_invites_unless_members_may(state):
    await _channel_with(state, "sales")
    with pytest.raises(store.ChannelRefused) as refused:
        await service.invite(state, _ORG, "sales", "q4-review", "ops")
    assert refused.value.code == "channel.owner_only"
    await service.create(state, _ORG, "fin", "open-room", members_may_invite=True)
    first = await service.invite(state, _ORG, "fin", "open-room", "sales")
    await service.decide(state, _ORG, "sales", first["id"], accept=True)
    assert (await service.invite(state, _ORG, "sales", "open-room", "ops"))["invitee"] == "ops"


async def test_a_declined_invitation_joins_no_one_and_may_be_sent_again(state):
    await service.create(state, _ORG, "fin", "q4-review")
    first = await service.invite(state, _ORG, "fin", "q4-review", "sales")
    with pytest.raises(store.ChannelRefused) as refused:
        await service.invite(state, _ORG, "fin", "q4-review", "sales")
    assert refused.value.code == "channel.already_invited"
    assert (await service.decide(state, _ORG, "sales", first["id"], accept=False)) == {
        "channel": "q4-review",
        "joined": False,
    }
    assert (await service.listing(state, "sales"))["channels"] == []
    assert (await service.invite(state, _ORG, "fin", "q4-review", "sales"))["id"] != first["id"]


async def test_a_post_keeps_the_request_never_rows(state):
    await _channel_with(state, "sales")
    made = await service.post(
        state,
        _ORG,
        "fin",
        "q4-review",
        question="Top customers in the east?",
        statement=_SQL,
        parameters=["east"],
    )
    async with state.model_db.acquire() as conn:
        (row,) = (await conn.execute_core(select(channel_posts))).fetchall()
    assert set(row._mapping) == {
        "id",
        "channel_id",
        "poster_id",
        "question",
        "statement",
        "parameters",
        "model_version",
        "posted_at",
    }
    assert (row.poster_id, row.statement, row.parameters) == ("fin", _SQL, ["east"])
    assert row.model_version == made["model_version"] and made["label"] == reading.LIVE


async def test_each_reader_runs_the_post_under_their_own_rights(state):
    await _channel_with(state, "sales")
    await service.post(
        state, _ORG, "fin", "q4-review", question="East?", statement=_SQL, parameters=["east"]
    )
    refused_run, ran = _runner(refuse=True)
    answer = await service.read(state, "sales", refused_run)
    (post,) = answer["posts"]
    # The reader's own run, with the post's parameters; refused by their rights, by name, no rows.
    assert ran == [(_SQL, ["east"])]
    assert "result" not in post and "sales.orders" in post["refused"]
    assert post["request_access"] == reading.REQUEST_ACCESS
    assert post["label"] == reading.LIVE and post["poster"] == "fin"
    # The member's words are carried as data, and the answer says so.
    assert post["member_text"] == {"question": "East?"} and answer["about"] == reading.DATA_NOTE


async def test_read_returns_only_posts_after_the_last_seen_marker(state):
    await _channel_with(state, "sales")
    for n in (1, 2):
        await service.post(
            state,
            _ORG,
            "fin",
            "q4-review",
            question=f"q{n}",
            statement=f"SELECT {n}",
            parameters=None,
        )
    run, _ran = _runner({"SELECT 1": [{"n": 1}], "SELECT 2": [{"n": 2}]})
    first = await service.read(state, "sales", run, name="#q4-review")
    assert [p["member_text"]["question"] for p in first["posts"]] == ["q1", "q2"]
    assert first["posts"][0]["result"] == {"rows": [{"n": 1}]}
    # Read: nothing is new, and almost nothing comes back.
    assert await service.read(state, "sales", run) == {"posts": []}
    third = await service.post(
        state, _ORG, "fin", "q4-review", question="q3", statement="SELECT 3", parameters=None
    )
    again = await service.read(state, "sales", run)
    assert [p["id"] for p in again["posts"]] == [third["id"]]
    # A named marker reads every post after it, the reader's view of history.
    history = await service.read(state, "sales", run, after=0)
    assert [p["member_text"]["question"] for p in history["posts"]] == ["q1", "q2", "q3"]


async def test_notices_name_pending_invitations_and_unread_posts_until_acted_on(state):
    await service.create(state, _ORG, "fin", "q4-review")
    invitation = await service.invite(state, _ORG, "fin", "q4-review", "sales")
    (line,) = await notices.for_person(state.model_db, "sales")
    assert "fin invited you to #q4-review" in line and "an agent cannot accept for you" in line
    await service.post(
        state, _ORG, "fin", "q4-review", question="secret?", statement="SELECT 1", parameters=None
    )
    await service.decide(state, _ORG, "sales", invitation["id"], accept=True)
    owed = await notices.for_person(state.model_db, "sales")
    assert owed == ["1 new post in #q4-review: read them with read_channel."]
    # No post content in a notice; the poster is owed nothing for their own post.
    assert "secret" not in " ".join(owed) and await notices.for_person(state.model_db, "fin") == []
    run, _ran = _runner()
    await service.read(state, "sales", run)
    assert await notices.for_person(state.model_db, "sales") == []


async def test_archive_and_an_owner_leaving_make_the_channel_read_only(state):
    await _channel_with(state, "sales")
    with pytest.raises(store.ChannelRefused) as refused:
        await service.archive(state, _ORG, "sales", "q4-review", archived=True)
    assert refused.value.code == "channel.owner_only"
    await service.archive(state, _ORG, "fin", "q4-review", archived=True)
    with pytest.raises(store.ChannelRefused) as refused:
        await service.post(
            state, _ORG, "sales", "q4-review", question="q", statement="SELECT 1", parameters=None
        )
    assert refused.value.code == "channel.archived"
    await service.archive(state, _ORG, "fin", "q4-review", archived=False)
    assert (await service.leave(state, _ORG, "fin", "q4-review"))["read_only"] is True
    with pytest.raises(store.ChannelRefused) as refused:
        await service.post(
            state, _ORG, "sales", "q4-review", question="q", statement="SELECT 1", parameters=None
        )
    assert refused.value.code == "channel.read_only"


async def test_joins_removals_and_posts_are_audited(state):
    await _channel_with(state, "sales", "ops")
    await service.post(
        state, _ORG, "sales", "q4-review", question="q", statement="SELECT 1", parameters=None
    )
    await service.remove(state, _ORG, "fin", "q4-review", "ops")
    await service.leave(state, _ORG, "sales", "q4-review")
    trail = await _trail(state)
    assert ("channel.joined", "sales", "sales") in trail
    assert ("channel.joined", "ops", "ops") in trail
    assert ("channel.posted", "sales", "q4-review") in trail
    assert ("channel.member_removed", "fin", "ops") in trail
    assert ("channel.left", "sales", "sales") in trail
    with pytest.raises(store.ChannelRefused) as refused:
        await service.remove(state, _ORG, "fin", "q4-review", "ops")
    assert refused.value.code == "channel.not_a_member"


async def test_a_channel_name_is_checked_by_name(state):
    with pytest.raises(store.ChannelRefused) as refused:
        await service.create(state, _ORG, "fin", "Q4 Review!")
    assert refused.value.code == "channel.name_invalid"
    await service.create(state, _ORG, "fin", "q4-review")
    with pytest.raises(store.ChannelRefused) as refused:
        await service.create(state, _ORG, "sales", "#q4-review")
    assert refused.value.code == "channel.name_taken"
