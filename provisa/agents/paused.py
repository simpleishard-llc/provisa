# Copyright (c) 2026 Kenneth Stott
# Canary: cd00b30c-d698-4ae3-81d4-d15405fd3ba5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's answer that waits for the person's browser (REQ-1795), its rounds kept on the server.

A paused answer is resumed by the browser sending the conversation again (REQ-1850). What the
answer had said and read until then is one row here, and the browser is given a mark that names it,
in the place of the assistant turn it stands for: a client of the chat's format sends the mark back
as it would the turn. The row is read by any worker, for the same person, role and agent only, and
only while the role reads each table the answer read as it did. The browser sends the mark again
with every later question, so a row is kept until it has gone unused for :data:`IDLE`."""

# Requirements: REQ-2469, REQ-1850

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, insert, update

from provisa.audit.context import TablesRead
from provisa.core.schema_org import paused_agent_answers

if TYPE_CHECKING:
    from provisa.api.mcp.standing_approval import Reading

#: The type of the one content block that stands for the rounds kept.
MARK = "kept_answer"
#: How long the rounds of a conversation may go unused.
IDLE = timedelta(days=7)

_t = paused_agent_answers.c


class NotKept(ValueError):
    """A mark that names nothing this caller may go on with."""

    def __init__(self) -> None:
        super().__init__(
            "This conversation can no longer be continued: what the agent had read for an earlier "
            "answer is not kept any more. Start a new conversation."
        )


def _of_those_read(reading: Reading, read: TablesRead) -> str:
    """``reading.read_as``, of the tables ``read`` alone and those their rows come from. Of every
    table where it cannot be said which were: of a command's rows, or where the model moved since
    the turn began, as when a view was saved again over other tables (REQ-2469). How a table
    registered since the turn began was read is not known, so it is kept as None, which no later
    reading is: the answer is not gone on with."""
    whole = json.loads(reading.read_as)
    known = set(reading.ids.values())
    unknown = {f"table {table}": None for table in read.ids - known}
    if unknown:
        return json.dumps({**whole, "tables": {**whole["tables"], **unknown}}, sort_keys=True)
    if read.any_table or reading.moved():
        return reading.read_as
    ids = reading.with_behind(read.ids)
    if not ids <= known:  # an entity's values are copied from a table the role cannot name
        return reading.read_as
    tables = {name: how for name, how in whole["tables"].items() if reading.ids[name] in ids}
    return json.dumps({**whole, "tables": tables}, sort_keys=True)


async def held(
    state: Any,
    event: dict,
    *,
    person: str,
    role: str,
    agent: str,
    reading: Reading,
    read: TablesRead,
    requests: dict[str, dict],
) -> dict:
    """``event``, a paused answer, with its rounds kept here for ``person`` and the mark in their
    place. ``reading`` is how ``role`` read its tables as the turn began, and ``read`` those the
    answer read. ``requests`` is what :func:`request_held` reads back: for each improvement request
    the answer waits to send, by call id, what was run for the answer it is about. The rows unused
    for :data:`IDLE` are deleted."""
    from provisa.encryption.runtime import encryption_service
    from provisa.security.redaction import note_live_credential

    now = datetime.now(UTC)
    ref = note_live_credential(
        "paused_answer",
        secrets.token_urlsafe(32),
        expires_in=IDLE.total_seconds(),
        one_time=True,
    )
    rounds = {
        "before": event["prior_messages"],
        "said": event["assistant_content"],
        "results": event["server_tool_results"],
        "read_as": await asyncio.to_thread(_of_those_read, reading, read),
        "requests": requests,
    }
    async with state.tenant_db.acquire() as conn:
        await conn.execute_core(delete(paused_agent_answers).where(_t.used_at < now - IDLE))
        await conn.execute_core(
            insert(paused_agent_answers).values(
                ref=ref,
                user_id=person,
                role_id=role,
                agent_name=agent,
                rounds=encryption_service().encrypt(json.dumps(rounds).encode("utf-8")),
                used_at=now,
            )
        )
    return {
        **event,
        "assistant_content": [{"type": MARK, "id": ref}],
        "server_tool_results": [],
        "prior_messages": [],
    }


def _marked(message: dict) -> str | None:
    """What the mark ``message`` is names, None when it is no mark."""
    content = message["content"]
    if message["role"] != "assistant" or not isinstance(content, list) or len(content) != 1:
        return None
    [block] = content
    if not isinstance(block, dict) or block.get("type") != MARK:
        return None
    ref = block.get("id")
    if not isinstance(ref, str):
        raise NotKept()
    return ref


def marks(messages: list[dict]) -> set[str]:
    """What the marks among ``messages`` name."""
    return {ref for m in messages if (ref := _marked(m)) is not None}


def _reads_the_same(then: str, now: str) -> bool:
    """Whether every table kept as read ``then`` is read the same ``now``, a statement of how every
    table is read (``standing_approval.reads_as_every``)."""
    before, after = json.loads(then), json.loads(now)
    return before["role"] == after["role"] and (before["tables"].items() <= after["tables"].items())


async def restored(
    state: Any,
    messages: list[dict],
    *,
    person: str,
    role: str,
    agent: str,
    reading: Reading,
    read: TablesRead,
) -> list[dict]:
    """``messages`` as the model is sent them: each mark replaced by the rounds it stands for, and
    their results put before the browser's own in the turn that follows it. What those rounds read
    is added to ``read``: the answer that goes on from them may say any of it again."""
    refs = marks(messages)
    if not refs:
        return messages
    kept = await _kept(state, refs, person=person, role=role, agent=agent)
    if not all(_reads_the_same(rounds["read_as"], reading.read_as) for rounds in kept.values()):
        raise NotKept()
    for rounds in kept.values():
        read.ids.update(reading.ids[name] for name in json.loads(rounds["read_as"])["tables"])
    out: list[dict] = []
    results: list[Any] = []
    for message in messages:
        ref = _marked(message)
        if ref is not None:
            out += [*kept[ref]["before"], {"role": "assistant", "content": kept[ref]["said"]}]
            results = kept[ref]["results"]
            continue
        if results:
            message = {**message, "content": [*results, *message["content"]]}
            results = []
        out.append(message)
    return out


async def request_held(
    state: Any, ref: str, call: str, *, person: str, role: str, agent: str
) -> dict:
    """What was run for the answer the improvement request ``call`` of the paused answer ``ref`` is
    about. It holds no row, so how the role reads its tables now is not asked."""
    [rounds] = (await _kept(state, {ref}, person=person, role=role, agent=agent)).values()
    if call not in rounds["requests"]:
        raise NotKept()
    return rounds["requests"][call]


async def _kept(
    state: Any, refs: set[str], *, person: str, role: str, agent: str
) -> dict[str, dict]:
    """The rounds each of ``refs`` names, their use marked. Raises :class:`NotKept` when one names
    none of this person's, acting as ``role``, with ``agent``."""
    from provisa.encryption.runtime import encryption_service

    now = datetime.now(UTC)
    async with state.tenant_db.acquire() as conn:
        found = (
            await conn.execute_core(
                update(paused_agent_answers)
                .where(
                    _t.ref.in_(refs),
                    _t.user_id == person,
                    _t.role_id == role,
                    _t.agent_name == agent,
                    _t.used_at >= now - IDLE,
                )
                .values(used_at=now)
                .returning(_t.ref, _t.rounds)
            )
        ).fetchall()
    if {row.ref for row in found} != refs:
        raise NotKept()
    sealed = encryption_service()
    return {row.ref: json.loads(sealed.decrypt(bytes(row.rounds))) for row in found}
