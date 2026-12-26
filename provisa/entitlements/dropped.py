# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3f6a14-7c52-4e0b-8b8e-2f61c0a7d935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A deleted agent leaves every list that names it (REQ-2465, REQ-2219).

An entry names an agent by its domain and name. One left behind would give an agent made later
under that name to whoever was listed for the one deleted. An agent's name is its org's alone, so
an entry is its by the name, whatever domain it gives: one written before the agent moved goes too.

A list left with no entry is kept, empty: no list means whatever the role is granted, and an empty
one means none. An entry that names more than the agent (``sales``, ``sales.*``, ``*``) stays. What
an identity provider sends is the provider's to change, and a sign-in brings it again.
"""

# Requirements: REQ-2465, REQ-2219

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.schema_org import roles
from provisa.entitlements import history, pending, store
from provisa.entitlements.lists import PROVISA, ExpiryRule

if TYPE_CHECKING:
    from provisa.core.database import Connection

AGENTS_KIND = "agents"

_REASON = "agent deleted"


def _names(identifier: str, agent: str) -> bool:
    _, _, last = identifier.rpartition(".")
    return "." in identifier and last.lower() == agent.lower()


def _without(identifiers: Iterable[str], agent: str) -> list[str]:
    return [i for i in identifiers if not _names(i, agent)]


async def drop_agent(conn: "Connection", agent: str, *, set_by: str | None) -> None:
    """Take ``agent`` out of what Provisa holds of each person's agents: their lists, the expiry
    rules set with them, and the grants waiting for someone to sign in. The caller holds the
    transaction that deletes the agent."""
    held = history.current(
        await history.entitlement_periods(conn, source=PROVISA, kind=AGENTS_KIND)
    )
    for row in (p.row for p in held):
        kept = _without(row.identifiers, agent)
        if len(kept) != len(row.identifiers):
            await store.set_list(
                conn,
                row.principal,
                row.role_id,
                AGENTS_KIND,
                kept,
                set_by=set_by,
                reason=_REASON,
                capability=row.capability,
            )
    await _drop_from_expiries(conn, agent, set_by)
    await pending.drop_entries(conn, AGENTS_KIND, lambda i: _names(i, agent))


async def _drop_from_expiries(conn: "Connection", agent: str, set_by: str | None) -> None:
    """A rule set with a list of agents lets the agent go, and one left naming nothing is
    withdrawn. A rule set with no list may name another kind of object, and stays."""
    for row in (p.row for p in history.current(await history.expiry_periods(conn))):
        if row.list_kind != AGENTS_KIND:
            continue
        ends: Mapping[str, list[str]] = row.ends
        kept = {c: left for c, ids in ends.items() if (left := _without(ids, agent))}
        if kept == ends:
            continue
        rule = ExpiryRule(
            row.role_id,
            row.ends_at,
            {c: tuple(ids) for c, ids in ends.items()},
            rule_key=row.rule_key,
            list_kind=row.list_kind,
        )
        if kept:
            await store.change_expiry(
                conn, rule, row.principal, row.ends_at, kept, set_by=set_by, reason=_REASON
            )
        else:
            await store.withdraw_expiry(conn, rule, row.principal, set_by=set_by, reason=_REASON)


async def drop_agent_from_role_defaults(conn: "Connection", agent: str) -> None:
    """Take ``agent`` out of the lists a role gives whoever holds it with no list of their own. The
    caller holds the transaction that deletes the agent."""
    rows = await conn.execute_core(select(roles.c.id, roles.c.default_entitlements))
    for role_id, defaults in rows.fetchall():
        named = (defaults or {}).get(AGENTS_KIND)
        if named is None:
            continue
        kept = _without(named, agent)
        if len(kept) != len(named):
            await conn.execute_core(
                update(roles)
                .where(roles.c.id == role_id)
                .values(default_entitlements={**defaults, AGENTS_KIND: kept})
            )
