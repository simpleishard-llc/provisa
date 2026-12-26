# Copyright (c) 2026 Kenneth Stott
# Canary: b7a781f5-26bd-4f7c-8757-c866db89f262
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routes of agents (REQ-2465).

What a person may use:

* ``GET /admin/agents`` -- the agents they are entitled to, each as it is offered to them.
* ``GET /admin/agents/{name}`` -- one of them. An agent that does not exist and one the caller is
  not entitled to are refused alike.

The roles an agent is granted to are the ceiling, and a person's ``agents`` list selects within
them (REQ-2219). Every way to an agent asks here: :func:`agent_to_use`, the entitlement alone, for
its MCP address; :func:`agent_to_chat_with`, the entitlement and the chat right (REQ-2469), for its
chat page.

What a person sees and sets of an agent they may use:

* ``GET /admin/agents/{name}/contract`` -- what a call of it takes and the results it returns
  (``agents.contract.describe``): all that another program calling it is told.
* ``GET /admin/agents/{name}/page`` -- its page (``agents.contract.describe_page``): its layout, and
  each setting with its value for the caller. What the chat page and the embedded chat draw.
* ``PUT /admin/agents/{name}/settings`` -- the caller's own values, all of them: a setting left out
  goes back to its default. Answered with the page.
* ``GET /admin/agent-widgets`` -- the widgets a layout block may be, each with its parameters.

What their owners define, for a holder of ``agent_rw`` in the agent's domain:

* ``GET    /admin/agent-definitions`` -- the definitions in the caller's domains, in full.
* ``GET    /admin/agent-definitions/{name}``
* ``PUT    /admin/agent-definitions/{name}`` -- create the agent, or replace its definition.
* ``DELETE /admin/agent-definitions/{name}``

An agent is offered to a signed-in person, since it acts for whoever starts it. An org's public
visitor is refused as anyone not signed in is; a deployment with no sign-in answers its one caller.

An entitlement to an agent gives no right to data, and the right to define one gives no use of it.
An environment deploy, merge or undo that changes an agent asks for ``agent_rw`` too
(:func:`agent_change_right`).
"""

# Requirements: REQ-2465, REQ-2219, REQ-2469

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from provisa.agents import ask_your_data
from provisa.agents.contract import (
    LANGUAGES,
    STRICT,
    WIDGETS,
    AgentContract,
    AgentSetting,
    LayoutBlock,
    View,
    contract_of,
    describe,
    describe_page,
    setting_refusal,
    settings_of,
    values_in_force,
)
from provisa.agents.mcp_address import ServedAgent
from provisa.agents.offer import Reach, offered
from provisa.agents.plan import reasoning
from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import (
    acting_role_of_request,
    allowed_domains_request,
    has_capability_request,
    require_capability_request,
    require_person,
    require_right_in_domains_request,
    right_domain_refusal,
    right_reach,
)
from provisa.api.errors import ApiError
from provisa.core.model_uri import agent_uri
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.env_deploy import AgentChangeRight
    from provisa.core.models import Agent, ProvisaConfig

router = APIRouter(prefix="/admin", tags=["admin", "agents"])

AGENT_RW = Capability.AGENT_RW.value


class AgentBody(BaseModel):
    """An agent's definition, all but its name; what is left out is empty, or off."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    domain_id: str
    roles: list[str]
    purpose: str | None = None
    other_domains: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    instructions: str | None = None
    # Checked with the agent, as its contract is.
    skills: list[dict[str, Any]] = Field(default_factory=list)
    opening_message: str | None = None
    suggested_questions: list[str] = Field(default_factory=list)
    chat_page: bool = False
    # Checked with the agent (models.Agent), so that what is refused is refused with its reason.
    contract: dict[str, Any] | None = None
    settings: list[Any] = Field(default_factory=list)
    layout: list[Any] = Field(default_factory=list)
    update_when: str | None = None
    views: list[Any] = Field(default_factory=list)
    # Its steps (agents.plan); left out, those of an agent that reasons.
    plan: list[Any] = Field(default_factory=lambda: [step.model_dump() for step in reasoning()])


class SettingValuesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any]


def _db() -> Any:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "agents.database_unavailable", "The control plane is not reachable")
    return state.model_db


def _not_found(name: str) -> ApiError:
    return ApiError(404, "agents.not_found", f"No agent named {name!r}", name=name)


def _answer(request: Request, agent: Mapping[str, Any]) -> dict[str, Any]:
    """An agent under its semantic address (REQ-1385)."""
    uri = agent_uri(require_active_org_id(request), agent["domain_id"], agent["name"])
    return {**{to_camel(k): v for k, v in agent.items()}, "uri": uri}


def _offer_answer(request: Request, offer: Mapping[str, Any]) -> dict[str, Any]:
    """An agent as it is offered, and whether it is the one Provisa ships, whose name and purpose
    a page says in the reader's language."""
    return {**_answer(request, offer), "shipped": offer["name"] == ask_your_data.NAME}


def _fixed(request: Request) -> dict[str, Any]:
    """The setting values the caller's role leaves no choice of: a role that may not bypass the
    relationship guard follows the model's definitions strictly (REQ-603), and no query is written
    beside the one that answers for a role that is shown none (REQ-2469)."""
    from provisa.api.app import state
    from provisa.nl.runner import nl_may_bypass

    fixed: dict[str, Any] = {}
    if not nl_may_bypass(acting_role_of_request(request), state):
        fixed[STRICT] = True
    if not has_capability_request(request, Capability.QUERY_DEVELOPMENT.value):
        fixed[LANGUAGES] = []
    return fixed


def _reach(request: Request) -> Reach:
    """What the caller may use, by the rules every other surface asks (REQ-870, REQ-1591)."""
    from provisa.api.app import state
    from provisa.entitlements.runtime import reaches_agent
    from provisa.security.meta_role import acting_roles
    from provisa.security.mutation_authz import command_reachable

    role = acting_role_of_request(request)
    roles = acting_roles(state, role)
    domains = allowed_domains_request(request)
    commands = {**state.tracked_functions, **state.tracked_webhooks}

    def _command(name: str) -> bool:
        # A command the running model does not serve is offered to nobody.
        return name in commands and any(
            command_reachable(commands[name], {"id": r, **state.roles[r]}) for r in roles
        )

    return Reach(
        lambda agent: reaches_agent(state, role, agent),
        lambda domain_id: domains is None or domain_id in domains,
        _command,
    )


def _require_user(request: Request) -> None:
    """An agent is offered to a person. ``anonymous`` is the one caller of a deployment with no
    sign-in; the auth middleware binds it nowhere else."""
    require_person(request, "auth.required", "Authentication required", unsecured="anonymous")


async def agent_to_use(role_id: str, name: str) -> dict[str, Any]:
    """The agent ``name`` as it is stored, for the bound person acting as ``role_id``, who must be
    entitled to it: what its MCP address asks. Refused by name; one that does not exist is refused
    alike."""
    from provisa.api.app import state
    from provisa.entitlements.runtime import reaches_agent

    async with _db().acquire() as conn:
        held = await ask_your_data.held(conn, name, state.roles)
    if held is None or not reaches_agent(state, role_id, held):
        raise _not_found(name)
    return held


async def agent_at_mcp_address(request: Request, name: str) -> ServedAgent:
    """The agent ``name`` as its MCP address serves it to the caller: the entitlement alone is
    asked, and what it names is offered as far as the caller's own rights reach."""
    _agent_user(request)
    return await _served(request, await agent_to_use(acting_role_of_request(request), name))


async def _served(request: Request, held: dict[str, Any]) -> ServedAgent:
    """The stored agent ``held``, found to be the caller's to use, as the caller is served it."""
    from provisa.api.app import state
    from provisa.core.repositories import agent as agent_repo
    from provisa.security.rights import SYSTEM_DOMAINS

    person, name = _agent_user(request), held["name"]
    offer = offered(held, _reach(request))
    assert offer is not None  # agent_to_use refused whoever is not entitled to it
    # A command of a domain it does not work within is refused there (action_exec), so not named.
    served = {**state.tracked_webhooks, **state.tracked_functions}
    works_within = {*offer["domains"], *SYSTEM_DOMAINS}
    commands = tuple(c for c in offer["commands"] if served[c]["domain_id"] in works_within)
    async with _db().acquire() as conn:
        kept = await agent_repo.kept_values(conn, name, person)
    return ServedAgent(
        agent=held,
        domains=tuple(offer["domains"]),
        commands=commands,
        settings=values_in_force(settings_of(held), offer["domains"], kept, _fixed(request)),
    )


async def agent_to_chat_with(request: Request, name: str) -> ServedAgent:
    """The agent ``name`` for a caller who chats with it: the chat right and the entitlement, each
    refused by name, and so is an agent that has no chat page."""
    _require_user(request)
    require_capability_request(request, Capability.CHAT.value)
    held = await agent_to_use(acting_role_of_request(request), name)
    if not held["chat_page"]:
        raise ApiError(
            404,
            "agents.no_chat_page",
            f"The agent {name!r} has no chat page; it is reached at its MCP address",
            name=name,
        )
    return await _served(request, held)


@router.get("/agents")
async def list_agents(request: Request) -> dict:
    from provisa.api.app import state

    _require_user(request)
    reach = _reach(request)
    async with _db().acquire() as conn:
        held = await ask_your_data.all_held(conn, state.roles)
    return {
        "agents": [_offer_answer(request, o) for a in held if (o := offered(a, reach)) is not None]
    }


@router.get("/agents/{name}")
async def get_agent(request: Request, name: str) -> dict:
    _require_user(request)
    held = await agent_to_use(acting_role_of_request(request), name)
    offer = offered(held, _reach(request))
    assert offer is not None  # agent_to_use refused whoever is not entitled to it
    return _offer_answer(request, offer)


@router.get("/agent-definitions")
async def list_definitions(request: Request) -> dict:
    from provisa.api.app import state
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    within = right_reach(getattr(request.state, "identity", None), state, AGENT_RW)
    async with _db().acquire() as conn:
        held = await agent_repo.list_all(conn)
    return {
        "agents": [_answer(request, a) for a in held if within is None or a["domain_id"] in within]
    }


@router.get("/agent-definitions/{name}")
async def get_definition(request: Request, name: str) -> dict:
    """An agent's definition, for whoever may define agents in its domain. The shipped agent is of
    no organization's domain: whoever may define an agent anywhere reads it, to copy it."""
    from provisa.api.app import state

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        held = await ask_your_data.held(conn, name, state.roles)
    if held is None:
        raise _not_found(name)
    if name != ask_your_data.NAME:
        require_right_in_domains_request(request, AGENT_RW, {held["domain_id"]})
    return _answer(request, held)


def _checked(name: str, body: AgentBody) -> "Agent":
    """The agent ``body`` defines, refused with its reason when it cannot be one."""
    from provisa.core.models import Agent

    try:
        return Agent(name=name, **body.model_dump())
    except ValidationError as exc:
        reason = "; ".join(
            ": ".join(filter(None, (".".join(map(str, e["loc"])), e["msg"]))) for e in exc.errors()
        )
        raise ApiError(422, "agents.invalid", reason, reason=reason) from exc


@router.put("/agent-definitions/{name}")
async def save_definition(request: Request, name: str, body: AgentBody) -> dict:
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    agent = _checked(name, body)
    async with _db().acquire() as conn:
        async with conn.transaction():
            held = await agent_repo.get(conn, name)
            # Moving an agent changes both domains: the one it leaves and the one it joins.
            stored = set() if held is None else {held["domain_id"]}
            require_right_in_domains_request(request, AGENT_RW, stored | {agent.domain_id})
            try:
                await agent_repo.upsert(conn, agent)
            except agent_repo.AgentNameTaken as exc:
                raise ApiError(409, "agents.name_taken", str(exc), name=name) from exc
            except agent_repo.AgentReferenceUnknown as exc:
                raise ApiError(
                    422,
                    "agents.unknown_reference",
                    str(exc),
                    kind=exc.kind,
                    names=", ".join(exc.unknown),
                ) from exc
    await _serve_agents_as_stored()
    return _answer(request, agent.model_dump())


@router.post("/agent-definitions/{name}/page")
async def preview_page(request: Request, name: str, body: AgentBody) -> dict:
    """The page the definition would draw, for the live view beside its form; nothing is kept."""
    require_capability_request(request, AGENT_RW)
    agent = _checked(name, body)
    require_right_in_domains_request(request, AGENT_RW, {agent.domain_id})
    held = agent.model_dump()
    domains = list(dict.fromkeys([agent.domain_id, *agent.other_domains]))
    layout = [LayoutBlock.model_validate(b) for b in held["layout"]]
    parts = _Offered(contract_of(held), settings_of(held), layout, held["views"], domains, {})
    return {
        "page": parts.page({}),
        "contract": describe(parts.contract, parts.settings, domains, {}, {}),
    }


@router.delete("/agent-definitions/{name}")
async def delete_definition(request: Request, name: str) -> dict:
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        async with conn.transaction():
            held = await agent_repo.get(conn, name)
            if held is None:
                raise _not_found(name)
            require_right_in_domains_request(request, AGENT_RW, {held["domain_id"]})
            await agent_repo.delete(conn, name)
    await _serve_agents_as_stored()
    return {"deleted": name}


async def _serve_agents_as_stored() -> None:
    """Build the model again where what it holds of the agents changed: each one's name, domain and
    roles, which the entitlement lists are read against (REQ-2219). A change of the rest (its text,
    say) builds nothing (config_stamp.NOT_READ_BY_THE_BUILD)."""
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas(if_stale=True)


async def require_agents_importable(
    conn: "Connection", request: Request, config: "ProvisaConfig"
) -> None:
    """Refuse an import that creates or changes an agent in a domain where the caller does not
    hold ``agent_rw``: its text reaches a model whichever way it arrives. An agent the import
    states as it already stands asks nothing."""
    from provisa.core.repositories import agent as agent_repo

    touched: set[str] = set()
    for agent in config.agents:
        held = await agent_repo.get(conn, agent.name)
        if held != agent.model_dump():
            touched |= {agent.domain_id} | (set() if held is None else {held["domain_id"]})
    if touched:
        require_right_in_domains_request(request, AGENT_RW, touched)


def agent_change_right(request: Request) -> "AgentChangeRight":
    """What a load into an environment asks of ``request``'s caller for each agent it creates,
    changes or removes: ``agent_rw`` in the agent's domain, as saving it does. Refused naming it."""
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)

    def _ask(name: str, domains: frozenset[str]) -> None:
        refusal = right_domain_refusal(identity, state, AGENT_RW, domains)
        if refusal is not None:
            raise ApiError(
                403,
                "agents.change_not_permitted",
                f"This would change the agent {name!r}: {refusal}",
                name=name,
                right=AGENT_RW,
                domains=", ".join(sorted(domains)),
            )

    return _ask


def _agent_user(request: Request) -> str:
    """Whose setting values a request reaches: the signed-in person's, or those of the one caller
    of a deployment with no sign-in."""
    return require_person(
        request, "auth.required", "Authentication required", unsecured="anonymous"
    )


@dataclass(frozen=True)
class _Offered:
    """The parts of an agent that a person entitled to it sees and sets, and the domains of it they
    are offered."""

    contract: AgentContract
    settings: list[AgentSetting]
    layout: list[LayoutBlock]
    views: list[View]
    domains: list[str]
    #: The setting values their role leaves no choice of (:func:`_fixed`).
    fixed: Mapping[str, Any]

    def page(self, kept: Mapping[str, Any]) -> dict[str, Any]:
        return describe_page(
            self.contract, self.settings, self.layout, self.views, self.domains, kept, self.fixed
        )


def _of_queries(block: LayoutBlock) -> bool:
    """Whether ``block`` is about the queries behind an answer: them, or the languages they are
    written in."""
    return block.widget == "queries" or block.parameters.get("setting") == LANGUAGES


async def _offered_parts(conn: "Connection", request: Request, name: str) -> _Offered:
    """The agent ``name`` as the caller is offered it; refused as :func:`get_agent` refuses."""
    from provisa.api.app import state

    held = await ask_your_data.held(conn, name, state.roles)
    offer = None if held is None else offered(held, _reach(request))
    if held is None or offer is None:
        raise _not_found(name)
    layout = [LayoutBlock.model_validate(b) for b in held["layout"]]
    # REQ-2469: a generated query is shown to a holder of query_development alone.
    if not has_capability_request(request, Capability.QUERY_DEVELOPMENT.value):
        layout = [b for b in layout if not _of_queries(b)]
    return _Offered(
        contract_of(held),
        settings_of(held),
        layout,
        held["views"],
        offer["domains"],
        _fixed(request),
    )


async def _offered_and_kept(request: Request, name: str) -> tuple[_Offered, dict[str, Any]]:
    from provisa.core.repositories import agent as agent_repo

    person = _agent_user(request)
    async with _db().acquire() as conn:
        parts = await _offered_parts(conn, request, name)
        return parts, await agent_repo.kept_values(conn, name, person)


@router.get("/agents/{name}/contract")
async def get_contract(request: Request, name: str) -> dict:
    parts, kept = await _offered_and_kept(request, name)
    return describe(parts.contract, parts.settings, parts.domains, kept, parts.fixed)


@router.get("/agents/{name}/page")
async def get_page(request: Request, name: str) -> dict:
    parts, kept = await _offered_and_kept(request, name)
    return parts.page(kept)


@router.put("/agents/{name}/settings")
async def save_setting_values(request: Request, name: str, body: SettingValuesBody) -> dict:
    from provisa.core.repositories import agent as agent_repo

    person = _agent_user(request)
    async with _db().acquire() as conn:
        async with conn.transaction():
            parts = await _offered_parts(conn, request, name)
            for setting, value in body.values.items():
                reason = setting_refusal(parts.settings, setting, value, parts.domains)
                if reason is not None:
                    raise ApiError(
                        422,
                        "agents.setting_refused",
                        f"The setting {setting!r} was not saved: it {reason}",
                        setting=setting,
                        reason=reason,
                    )
            # A value their role now leaves no choice of is not theirs to say, and what they chose
            # of it before is kept for a role that does.
            before = await agent_repo.kept_values(conn, name, person)
            values = {k: v for k, v in before.items() if k in parts.fixed} | {
                k: v for k, v in body.values.items() if k not in parts.fixed
            }
            await agent_repo.keep_values(conn, name, person, values)
    return parts.page(values)


@router.get("/agent-widgets")
async def list_widgets(request: Request) -> dict:
    _require_user(request)
    return {"widgets": [w.model_dump(mode="json") for w in WIDGETS]}
