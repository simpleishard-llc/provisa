# Copyright (c) 2026 Kenneth Stott
# Canary: 687dd5de-accc-422d-8d8e-e8d39d897634
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Agent repository: the one writer of the ``agents`` table, and of the values people keep for an
agent's settings (REQ-2465).

An agent is a named setup of the MCP server for one subject. It names its domain, the other domains
it works within, the roles granted its use and the commands it features, and each must exist when it
is saved; the reference registry (``repositories.integrity``) then keeps them: a rename moves the
name in the agent, and a removal is refused naming the agents.
"""

# Requirements: REQ-2465

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as _delete
from sqlalchemy import select

from provisa.agents import ask_your_data
from provisa.core import builtin_commands, model_change, model_uri
from provisa.core.models import Agent
from provisa.core.repositories.consequences import Change, admit_delete, assess
from provisa.core.repositories.integrity import Dependent, ObjectRef, remove_parts
from provisa.core.schema_org import (
    agent_setting_values,
    agents,
    domains,
    roles,
    tracked_functions,
    tracked_webhooks,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection


class AgentNameTaken(ValueError):
    """An agent under the name of the one Provisa ships, which is no row of the model."""

    def __init__(self, agent: str) -> None:
        super().__init__(f"the name {agent!r} is taken by the agent Provisa ships")


class AgentReferenceUnknown(ValueError):
    """An agent that names a domain, a role or a command that does not exist."""

    def __init__(self, agent: str, kind: str, unknown: list[str]) -> None:
        self.agent = agent
        self.kind = kind
        self.unknown = unknown
        super().__init__(
            f"agent {agent!r} names the {kind} {', '.join(map(repr, unknown))}, "
            "which does not exist"
        )


class AgentDeleteRefused(ValueError):
    """An agent that may not be deleted because other objects refer to it; ``dependents`` lists
    them."""

    def __init__(self, agent: str, dependents: list[Dependent]) -> None:
        self.dependents = dependents
        super().__init__(
            f"agent {agent!r} is still referred to by: "
            + ", ".join(f"{d.ref.kind} {d.ref.id}" for d in dependents)
        )


async def _names(conn: "Connection", statement: Any) -> set[str]:
    return {r[0] for r in (await conn.execute_core(statement)).fetchall()}


async def _refuse_unknown(conn: "Connection", agent: Agent) -> None:
    named = {
        # REQ-2248: a retired domain is out of service and holds nothing new.
        "domain": (
            [agent.domain_id, *agent.other_domains],
            await _names(conn, select(domains.c.id).where(domains.c.retired.is_(False))),
        ),
        "role": (agent.roles, await _names(conn, select(roles.c.id))),
        "command": (
            agent.commands,
            await _names(conn, select(tracked_functions.c.name))
            | await _names(conn, select(tracked_webhooks.c.name))
            | builtin_commands.shipped_kinds().keys(),  # REQ-1008: the commands Provisa ships
        ),
    }
    for kind, (names, known) in named.items():
        unknown = [n for n in names if n not in known]
        if unknown:
            raise AgentReferenceUnknown(agent.name, kind, unknown)


async def upsert(conn: "Connection", agent: Agent) -> None:
    """Create the agent, or replace its definition. :class:`AgentReferenceUnknown` when it names a
    domain, a role or a command that does not exist, :class:`AgentNameTaken` when its name is the
    shipped agent's."""
    if agent.name == ask_your_data.NAME:
        raise AgentNameTaken(agent.name)
    await _refuse_unknown(conn, agent)
    assessment = await assess(conn, Change(ObjectRef("agent", agent.name)))  # REQ-1969
    if not assessment.passes(None):
        raise RuntimeError(
            f"agent {agent.name!r}: the consequences gate did not pass its save "
            f"({assessment.verdict.value})"
        )
    model_change.name(  # REQ-1524
        "upsert", model_change.uri(model_uri.agent_uri, agent.domain_id, agent.name)
    )
    row = agent.model_dump()
    await conn.upsert(
        agents,
        row,
        index_elements=["name"],
        update_columns=[c for c in row if c != "name"],
    )


async def get(conn: "Connection", name: str) -> dict | None:
    row = (await conn.execute_core(select(agents).where(agents.c.name == name))).fetchone()
    return dict(row._mapping) if row is not None else None


async def refs(conn: "Connection") -> tuple[tuple[str, str, tuple[str, ...]], ...]:  # REQ-2219
    """(name, domain id, the roles granted it) of every agent: what an entitlement list can name,
    and the ceiling it selects within."""
    result = await conn.execute_core(
        select(agents.c.name, agents.c.domain_id, agents.c.roles).order_by(agents.c.name)
    )
    return tuple((r.name, r.domain_id, tuple(r.roles)) for r in result.fetchall())


async def list_all(conn: "Connection") -> list[dict]:
    result = await conn.execute_core(select(agents).order_by(agents.c.name))
    return [dict(r._mapping) for r in result.fetchall()]


async def delete(conn: "Connection", name: str) -> bool:
    """Delete one agent with its tags and the values people keep for it; False when there is none. It passes the consequences gate
    (REQ-1969); no kind of object refers to an agent. The caller holds the transaction."""
    held = await get(conn, name)
    if held is None:
        return False
    model_change.name(  # REQ-1524
        "delete", model_change.uri(model_uri.agent_uri, held["domain_id"], name)
    )
    ref = ObjectRef("agent", name)
    await admit_delete(conn, ref, lambda blocking: AgentDeleteRefused(name, blocking))
    await remove_parts(conn, ref)
    await conn.execute_core(_delete(agents).where(agents.c.name == name))
    return True


async def kept_values(conn: "Connection", name: str, user_id: str) -> dict[str, Any]:
    """The values ``user_id`` keeps for the settings of the agent ``name``, as they were saved;
    ``agents.contract.values_in_force`` says which the agent still takes."""
    v = agent_setting_values.c
    result = await conn.execute_core(
        select(v.setting, v.value).where(v.agent_name == name, v.user_id == user_id)
    )
    return {r.setting: r.value for r in result.fetchall()}


async def keep_values(
    conn: "Connection", name: str, user_id: str, values: Mapping[str, Any]
) -> None:
    """Keep ``values`` as all that ``user_id`` sets of the agent ``name``: a setting left out goes
    back to its default. The caller has checked each (``agents.contract.setting_refusal``) and
    holds the transaction."""
    v = agent_setting_values.c
    await conn.execute_core(
        _delete(agent_setting_values).where(
            v.agent_name == name, v.user_id == user_id, v.setting.not_in(list(values))
        )
    )
    # An upsert, so that two saves of one person at once both succeed.
    for setting, value in sorted(values.items()):
        await conn.upsert(
            agent_setting_values,
            {"user_id": user_id, "agent_name": name, "setting": setting, "value": value},
            index_elements=["user_id", "agent_name", "setting"],
            update_columns=["value"],
        )
