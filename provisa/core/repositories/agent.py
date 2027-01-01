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
it works within, the roles granted its use and the commands it features, and its page names the
views, metrics and entities its data widgets draw and the commands its buttons run; each must exist
when it is saved; the reference registry (``repositories.integrity``) then keeps them: a rename moves the
name in the agent, and a removal is refused naming the agents.
"""

# Requirements: REQ-2465

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as _delete
from sqlalchemy import select

from provisa.agents import ask_your_data
from provisa.agents.contract import STRICT, AgentSetting, named, query_choice
from provisa.core import builtin_commands, model_change, model_uri
from provisa.core.command_bindings import CommandBindingRefused, check_names
from provisa.core.models import Agent
from provisa.core.repositories.consequences import Change, admit_delete, assess
from provisa.core.repositories.integrity import (
    Dependent,
    ObjectRef,
    refuse_agent_a_view_calls,
    remove_parts,
)
from provisa.core.schema_org import (
    agent_setting_values,
    agents,
    domains,
    entities,
    metrics,
    registered_tables,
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


class AgentCommandOutside(ValueError):
    """An agent that features a command of a domain it does not work within, where the command
    would be neither named nor run."""

    def __init__(self, agent: str, command: str, domain_id: str) -> None:
        self.command = command
        self.domain_id = domain_id
        super().__init__(
            f"agent {agent!r} features the command {command!r} of the domain {domain_id!r}, which "
            "is not one of the agent's domains: add the domain to the agent, or leave the command "
            "out"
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


class AgentCircle(ValueError):
    """An agent that would use itself, directly or through the agents it uses (REQ-2478)."""

    def __init__(self, circle: list[str]) -> None:
        self.circle = circle
        super().__init__(f"agent {circle[0]!r} would use itself: {' -> '.join(circle)}")


async def _names(conn: "Connection", statement: Any) -> set[str]:
    return {r[0] for r in (await conn.execute_core(statement)).fetchall()}


async def _view_names(conn: "Connection") -> set[str]:
    """Each live view by the names SQL reads it by: its alias and its table name, each alone and
    after its domain (REQ-2465: a data widget names a view as SQL reads it)."""
    t = registered_tables.c
    rows = await conn.execute_core(
        select(t.domain_id, t.alias, t.table_name).where(
            t.view_sql.is_not(None), t.retired.is_(False)
        )
    )
    found: set[str] = set()
    for row in rows.fetchall():
        for name in filter(None, (row.alias, row.table_name)):
            found |= {name, f"{row.domain_id}.{name}"}
    return found


def circle_of(uses: Mapping[str, Iterable[str]], name: str) -> list[str] | None:
    """How the agent ``name`` comes back to itself, or None. ``uses``: each agent's commands."""
    ways, seen = [[name]], set()
    while ways:
        way = ways.pop()
        for used in uses.get(way[-1], ()):  # a command that is no agent uses none
            if used == name:
                return [*way, used]
            if used not in seen:
                seen.add(used)
                ways.append([*way, used])
    return None


async def _refuse_circle(conn: "Connection", agent: Agent, others: Mapping[str, Agent]) -> None:
    """Refuse an agent the agents it uses lead back to, naming the circle (REQ-2478)."""
    result = await conn.execute_core(select(agents.c.name, agents.c.commands))
    uses = {r.name: list(r.commands) for r in result.fetchall()}
    uses |= {n: a.commands for n, a in others.items()} | {agent.name: agent.commands}
    circle = circle_of(uses, agent.name)
    if circle is not None:
        raise AgentCircle(circle)


async def _refuse_name_held(conn: "Connection", agent: Agent) -> None:
    """Refuse an agent whose name another command is called by in a language
    (``CommandBindingRefused``, naming both), as a command's save is refused (REQ-2478): the build
    refuses two commands of one name, and with them the whole model."""
    from provisa.agents.as_command import command_of
    from provisa.codesource.columns import COLUMN_TRANSFORM

    f, w = tracked_functions.c, tracked_webhooks.c
    functions = (
        await conn.execute_core(select(f.name, f.impl_kind, f.language_bindings))
    ).fetchall()
    held = [
        *builtin_commands.declared(),
        *(
            dict(r._mapping)
            for r in functions
            if r.impl_kind not in (builtin_commands.SYSTEM_GRANT, COLUMN_TRANSFORM)
        ),
        *({"name": n} for n in await _names(conn, select(w.name))),
    ]
    if any(c["name"] == agent.name for c in held):
        raise CommandBindingRefused(
            f"the name {agent.name!r} is held by another command, and an agent is a command"
        )
    # Only its names are checked here, which no command's hints change.
    check_names([*held, command_of(agent.model_dump(), {})])


async def _refuse_unknown(conn: "Connection", agent: Agent, others: Mapping[str, Agent]) -> None:
    commands = (
        await _names(conn, select(tracked_functions.c.name))
        | await _names(conn, select(tracked_webhooks.c.name))
        | builtin_commands.shipped_kinds().keys()  # REQ-1008: the commands Provisa ships
    )
    layout = [b.model_dump() for b in agent.layout]
    named_by_page = {
        "view": (sorted(named(layout, "table")), await _view_names(conn)),
        "metric": (
            sorted(named(layout, "metric")),
            await _names(conn, select(metrics.c.name).where(metrics.c.retired.is_(False))),
        ),
        "entity": (sorted(named(layout, "entity")), await _names(conn, select(entities.c.name))),
        "command": (sorted(named(layout, "command")), commands),
    }
    references = {
        # REQ-2248: a retired domain is out of service and holds nothing new.
        "domain": (
            [agent.domain_id, *agent.other_domains],
            await _names(conn, select(domains.c.id).where(domains.c.retired.is_(False))),
        ),
        "role": (agent.roles, await _names(conn, select(roles.c.id))),
        "command": (
            agent.commands,
            commands
            | await _names(conn, select(agents.c.name))  # REQ-2478: an agent is a command
            | {agent.name, *others},
        ),
    }
    for kind, (names, known) in [*references.items(), *named_by_page.items()]:
        unknown = [n for n in names if n not in known]
        if unknown:
            raise AgentReferenceUnknown(agent.name, kind, unknown)


async def refuse_command_outside(conn: "Connection", agent: Agent) -> None:
    """Refuse a featured command that lies in none of the agent's domains, naming both
    (:class:`AgentCommandOutside`): a call at the agent's address stays within them. The system
    domains are in every agent's reach (``security.selected_domains``), and the commands Provisa
    ships lie there.

    Asked when a person saves the agent, not of a configuration's load: a command may move to
    another domain after the save, and the model that then stands must load again."""
    from provisa.security.rights import SYSTEM_DOMAINS

    within = {agent.domain_id, *agent.other_domains, *SYSTEM_DOMAINS}
    domain_of: dict[str, str] = {}
    for held in (tracked_functions, tracked_webhooks, agents):
        rows = await conn.execute_core(
            select(held.c.name, held.c.domain_id).where(held.c.name.in_(agent.commands))
        )
        domain_of |= {r.name: r.domain_id for r in rows.fetchall()}
    for command in agent.commands:
        if command in domain_of and domain_of[command] not in within:
            raise AgentCommandOutside(agent.name, command, domain_of[command])


async def upsert(conn: "Connection", agent: Agent, *, beside: Iterable[Agent] = ()) -> None:
    """Create the agent, or replace its definition. :class:`AgentReferenceUnknown` when it names a
    domain, a role or a command that does not exist, :class:`AgentNameTaken` when its name is the
    shipped agent's, :class:`AgentCircle` when it would use itself, and ``CommandBindingRefused``
    when another command holds its name. ``beside`` are the agents a configuration saves with it,
    in whatever order it names them."""
    if agent.name == ask_your_data.NAME:
        raise AgentNameTaken(agent.name)
    others = {a.name: a for a in beside}
    await _refuse_unknown(conn, agent, others)
    await _refuse_circle(conn, agent, others)
    await _refuse_name_held(conn, agent)
    await refuse_agent_a_view_calls(conn, agent.name)  # a view calls no agent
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
    return _held(row) if row is not None else None


def _held(row: Any) -> dict:
    """A stored agent, its settings as they are declared now (REQ-603: one saved with Strict holds
    the choice it became)."""
    held = dict(row._mapping)
    settings = [AgentSetting.model_validate(s).model_dump() for s in held["settings"]]
    return held | {"settings": settings}


async def refs(conn: "Connection") -> tuple[tuple[str, str, tuple[str, ...]], ...]:  # REQ-2219
    """(name, domain id, the roles granted it) of every agent: what an entitlement list can name,
    and the ceiling it selects within."""
    result = await conn.execute_core(
        select(agents.c.name, agents.c.domain_id, agents.c.roles).order_by(agents.c.name)
    )
    return tuple((r.name, r.domain_id, tuple(r.roles)) for r in result.fetchall())


async def list_all(conn: "Connection") -> list[dict]:
    result = await conn.execute_core(select(agents).order_by(agents.c.name))
    return [_held(r) for r in result.fetchall()]


async def delete(conn: "Connection", name: str) -> bool:
    """Delete one agent with its tags, the values people keep for it and the entries that name it in
    people's lists and roles' defaults (REQ-2219); False when there is none. It passes the
    consequences gate (REQ-1969), which refuses one that another agent uses. The caller holds the
    transaction."""
    from provisa.entitlements.dropped import drop_agent, drop_agent_from_role_defaults

    held = await get(conn, name)
    if held is None:
        return False
    model_change.name(  # REQ-1524
        "delete", model_change.uri(model_uri.agent_uri, held["domain_id"], name)
    )
    ref = ObjectRef("agent", name)
    await admit_delete(conn, ref, lambda blocking: AgentDeleteRefused(name, blocking))
    await remove_parts(conn, ref)
    await drop_agent(conn, name, set_by=model_change.actor())
    await drop_agent_from_role_defaults(conn, name)
    await conn.execute_core(_delete(agents).where(agents.c.name == name))
    return True


async def kept_values(conn: "Connection", name: str, user_id: str) -> dict[str, Any]:
    """The values ``user_id`` keeps for the settings of the agent ``name``, as they were saved;
    ``agents.contract.values_in_force`` says which the agent still takes."""
    v = agent_setting_values.c
    result = await conn.execute_core(
        select(v.setting, v.value).where(v.agent_name == name, v.user_id == user_id)
    )
    # REQ-603: a value of Strict kept as on or off is the choice it became.
    return {
        r.setting: query_choice(r.value) if r.setting == STRICT else r.value
        for r in result.fetchall()
    }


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
