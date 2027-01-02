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
* ``GET /admin/agents/{name}/approval`` -- what the caller approved it to do without asking
  (REQ-2471), what it did by itself for them, and the questions that wait for them.
* ``PUT /admin/agents/{name}/approval`` -- give or edit it: the text, for the roles the caller acts
  as. ``DELETE`` withdraws it.
* ``POST /admin/agents/{name}/questions/{id}`` -- answer one that waits: have its change made, as
  the caller, or dismiss it.
* ``GET /admin/agent-widgets`` -- the widgets a layout block may be, each with its parameters.
* ``POST /admin/agents/{name}/widgets/{at}/rows`` -- the rows of the data widget at that place of
  its page, read from the source it names with the page values given, as the caller
  (``agents.widgets``). It asks for the entitlement alone: the page opens drawn without a model.

A browser page of another site is answered of an agent only where the agent lists that site
(REQ-2468); its MCP address is no page and asks for no listing.

What their owners define, for a holder of ``agent_rw`` in the agent's domain:

* ``GET    /admin/agent-definitions`` -- the definitions in the caller's domains, in full.
* ``GET    /admin/agent-definitions/{name}``
* ``PUT    /admin/agent-definitions/{name}`` -- create the agent, or replace its definition. A
  command it features lies in one of its domains, or the save is refused naming both.
* ``DELETE /admin/agent-definitions/{name}``
* ``POST   /admin/agent-definitions/{name}/pin`` -- put an answer of the conversation on its page
  and among its results, which the conversation changes.

An agent is offered to a signed-in person, since it acts for whoever starts it. An org's public
visitor is refused as anyone not signed in is; a deployment with no sign-in answers its one caller.

An entitlement to an agent gives no right to data, and the right to define one gives no use of it.
An environment deploy, merge or undo that changes an agent asks for ``agent_rw`` too
(:func:`agent_change_right`).
"""

# Requirements: REQ-2465, REQ-2219, REQ-2468, REQ-2469, REQ-2471

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from provisa.agents import ask_your_data, widgets
from provisa.agents.as_command import command_of, withheld
from provisa.agents.contract import (
    ANY_JOIN,
    LANGUAGES,
    SQL_CYPHER,
    STRICT,
    WIDGETS,
    AgentContract,
    AgentSetting,
    LayoutBlock,
    View,
    contract_of,
    describe,
    describe_page,
    is_headless,
    plain_layout,
    setting_refusal,
    settings_for,
    settings_of,
    values_in_force,
)
from provisa.agents.embedding import elsewhere
from provisa.agents.mcp_address import ServedAgent, address_of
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
from provisa.api.admin.env_rights import EnvRights
from provisa.api.errors import ApiError
from provisa.core.command_bindings import CommandBindingRefused
from provisa.core.repositories.integrity import ViewCallsAgent
from provisa.core.command_hints import (
    CommandHints,
    as_admin_reads,
    known_as_admin_reads,
    usages,
)
from provisa.core.model_uri import agent_uri
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.env_deploy import AgentChangeRight
    from provisa.core.models import Agent, ProvisaConfig

router = APIRouter(prefix="/admin", tags=["admin", "agents"])
log = logging.getLogger(__name__)

AGENT_RW = Capability.AGENT_RW.value


class AgentBody(BaseModel):
    """An agent's definition, all but its name; what is left out is empty, or off."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    domain_id: str
    roles: list[str]
    purpose: str | None = None
    other_domains: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    hints: CommandHints = Field(default_factory=CommandHints)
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
    sites: list[str] = Field(default_factory=list)  # REQ-2468
    # Its steps (agents.plan); left out, those of an agent that reasons.
    plan: list[Any] = Field(default_factory=lambda: [step.model_dump() for step in reasoning()])

    @classmethod
    def checked_as(cls) -> "type[Agent]":
        """The model that checks what is sent (:func:`_checked`), whose fields say what each list
        here holds (``mcp.admin_api.rest_routes``)."""
        from provisa.core.models import Agent

        return Agent


class FixPlanBody(BaseModel):
    """A run of the agent that answered: its conversation, and the values of the ask it was
    started with (REQ-2479)."""

    model_config = ConfigDict(extra="forbid")

    messages: list[dict[str, Any]] = Field(min_length=1)
    asked: dict[str, Any] = Field(default_factory=dict)


class SettingValuesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any]


class ApprovalBody(BaseModel):  # REQ-2471
    model_config = ConfigDict(extra="forbid")

    text: str


class AnswerBody(BaseModel):  # REQ-2471
    model_config = ConfigDict(extra="forbid")

    #: Have the change made; false dismisses the question.
    run: bool


class WidgetRowsBody(BaseModel):
    """The page values a data widget is read with; one left out has its filter's default."""

    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any] = Field(default_factory=dict)


class PinBody(BaseModel):
    """An answer put on an agent's page: the widget that draws it, the query it came from, the
    question it answered, and the result of the agent it is, where it is one already."""

    model_config = ConfigDict(extra="forbid")

    widget: Literal["number", "chart", "table"]
    sql: str = Field(min_length=1)
    question: str = Field(min_length=1)
    result: str | None = None


def _db() -> Any:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "agents.database_unavailable", "The control plane is not reachable")
    return state.model_db


def _not_found(name: str) -> ApiError:
    return ApiError(404, "agents.not_found", f"No agent named {name!r}", name=name)


def _answer(request: Request, agent: Mapping[str, Any]) -> dict[str, Any]:
    """An agent under its semantic address (REQ-1385), with the address an MCP client reaches it
    at: null where the MCP server is off."""
    from provisa.api.mcp.status import connect_url

    uri = agent_uri(require_active_org_id(request), agent["domain_id"], agent["name"])
    server = connect_url(request)
    return {
        **{to_camel(k): v for k, v in agent.items()},
        "uri": uri,
        "mcpAddress": None if server is None else address_of(server, agent["name"]),
    }


def _offer_answer(request: Request, offer: Mapping[str, Any]) -> dict[str, Any]:
    """An agent as it is offered, and whether it is the one Provisa ships, whose name and purpose
    a page says in the reader's language."""
    return {**_answer(request, offer), "shipped": offer["name"] == ask_your_data.NAME}


def _fixed(request: Request) -> dict[str, Any]:
    """The setting values the caller's role leaves no choice of: no query is written beside the
    one that answers for a role that is shown none (REQ-2469)."""
    if has_capability_request(request, Capability.QUERY_DEVELOPMENT.value):
        return {}
    return {LANGUAGES: []}


def _settings(request: Request, held: Mapping[str, Any]) -> list[AgentSetting]:
    """The settings of the stored agent ``held`` as the caller's role is offered them (REQ-603)."""
    from provisa.api.app import state
    from provisa.nl.runner import nl_may_bypass

    return settings_for(settings_of(held), nl_may_bypass(acting_role_of_request(request), state))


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
        return (
            name in commands
            and any(command_reachable(commands[name], {"id": r, **state.roles[r]}) for r in roles)
            and not withheld(state, role, commands[name])  # REQ-2478: an agent it uses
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


def _require_site(request: Request, agent: Mapping[str, Any]) -> None:  # REQ-2468
    """Refuse a page of a site ``agent`` does not list, naming both. Asked once the caller is found
    entitled to the agent, so that it tells no one else that there is one."""
    from provisa.api.app import state
    from provisa.core.mail import public_org_origin

    # A caller who is no browser names no site, and the configured addresses are not read for it.
    if "origin" not in request.headers:
        return
    own: set[str] = set()
    if state.config is not None:
        configured = state.config.mail.base_url
        own = {
            configured.strip().rstrip("/"),
            public_org_origin(configured, require_active_org_id(request)),
        }
    site = elsewhere(request.headers, own)
    if site is not None and site not in agent["sites"]:
        raise ApiError(
            403,
            "agents.site_not_listed",
            f"The agent {agent['name']!r} may not be embedded in {site}: its owners list the sites "
            "it may be embedded in",
            name=agent["name"],
            site=site,
        )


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
        settings=values_in_force(_settings(request, held), offer["domains"], kept, _fixed(request)),
    )


async def agent_to_chat_with(request: Request, name: str) -> ServedAgent:
    """The agent ``name`` for a caller who chats with it: the chat right and the entitlement, each
    refused by name, and so is an agent that has no chat page."""
    _require_user(request)
    require_capability_request(request, Capability.CHAT.value)
    held = await agent_to_use(acting_role_of_request(request), name)
    _require_site(request, held)
    if not held["chat_page"] or is_headless(held):
        raise ApiError(
            404,
            "agents.no_chat_page",
            f"The agent {name!r} has no chat page; it is reached at its MCP address",
            name=name,
        )
    return await _served(request, held)


@router.get("/agents")
async def list_agents(request: Request) -> dict:
    """The agents with a page that the caller may use, each as it is offered to them."""
    from provisa.api.app import state

    _require_user(request)
    reach = _reach(request)
    async with _db().acquire() as conn:
        held = await ask_your_data.all_held(conn, state.roles)
    # REQ-2478: one with no page is not offered among those to open.
    opened = [o for a in held if not is_headless(a) and (o := offered(a, reach)) is not None]
    return {"agents": [_offer_answer(request, o) for o in opened]}


@router.get("/agents/{name}")
async def get_agent(request: Request, name: str) -> dict:
    """One agent the caller may use, as it is offered to them."""
    _require_user(request)
    held = await agent_to_use(acting_role_of_request(request), name)
    _require_site(request, held)
    offer = offered(held, _reach(request))
    assert offer is not None  # agent_to_use refused whoever is not entitled to it
    return _offer_answer(request, offer)


@router.get("/agent-definitions")
async def list_definitions(request: Request) -> dict:
    """The agents of the domains the caller may define agents in, and the one Provisa ships, an
    example whoever may define an agent anywhere reads and copies (REQ-2465)."""
    from provisa.api.app import state

    require_capability_request(request, AGENT_RW)
    within = right_reach(getattr(request.state, "identity", None), state, AGENT_RW)
    async with _db().acquire() as conn:
        held = await ask_your_data.all_held(conn, state.roles)
    usage = await usages(_db())  # REQ-2478
    return {
        "agents": [
            {
                **_definition(request, a),
                "known": known_as_admin_reads(a["name"], True, usage),
                "shipped": a["name"] == ask_your_data.NAME,
            }
            for a in held
            if within is None or a["name"] == ask_your_data.NAME or a["domain_id"] in within
        ]
    }


def _definition(request: Request, agent: Mapping[str, Any]) -> dict[str, Any]:
    # The shipped agent works in every domain, "No domain" (the empty id) among them; a definition
    # names none by an empty name (models.Agent), so it is read, drawn and copied without it.
    others = [d for d in agent["other_domains"] if d]
    return {
        **_answer(request, {**agent, "other_domains": others}),
        "hints": as_admin_reads(agent),
    }


@router.get("/agent-models")
async def list_model_providers(request: Request) -> dict:
    """The providers a model step may name (REQ-2479): those the organization has set up, their
    names alone, for whoever may define an agent."""
    from provisa.api.admin.ai_models_router import providers_set_up

    require_capability_request(request, AGENT_RW)
    return {"providers": await providers_set_up()}


@router.get("/agent-models/{provider}")
async def list_provider_models(request: Request, provider: str) -> dict:
    """The models ``provider`` serves the organization, for the same people."""
    from provisa.api.admin.ai_models_router import models_of

    require_capability_request(request, AGENT_RW)
    return {"provider": provider, "models": await models_of(provider)}


@router.get("/agent-definitions/{name}")
async def get_definition(request: Request, name: str) -> dict:
    """An agent's definition, for whoever may define agents in its domain. The shipped agent is of
    no organization's domain: whoever may define an agent anywhere reads it, to copy it."""
    from provisa.api.app import state

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        held = await ask_your_data.held(conn, name, state.roles)
    if held is None or name != ask_your_data.NAME:
        held = _defined_by_caller(request, name, held)
    return _definition(request, held)


def _defined_by_caller(request: Request, name: str, held: dict[str, Any] | None) -> dict[str, Any]:
    """The stored agent ``held``, when the caller defines agents in its domain. One of another
    domain is refused as one that does not exist, naming neither it nor its domain."""
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    if held is None or (
        right_domain_refusal(identity, state, AGENT_RW, frozenset({held["domain_id"]})) is not None
    ):
        raise _not_found(name)
    return held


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
    """Create the agent, or replace its whole definition: what is left out is empty or off,
    so to change one, send what GET gives with the change, without name, uri and mcpAddress.
    domain_id and roles are required, and an agent of that name already there is replaced. A layout
    block's widget and parameters are those GET /admin/agent-widgets lists."""
    from provisa.api.mcp.tool_groups import check_command_names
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
                # REQ-2478: its names alone are checked, which no command's hints change.
                check_command_names([command_of(agent.model_dump(), {})])
                await agent_repo.upsert(conn, agent)
                # After the save's own checks, so a domain that does not exist is refused as that;
                # a refusal here takes the save back with the transaction.
                await agent_repo.refuse_command_outside(conn, agent)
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
            except agent_repo.AgentCommandOutside as exc:
                raise ApiError(
                    422,
                    "agents.command_outside_domains",
                    str(exc),
                    name=name,
                    command=exc.command,
                    domain=exc.domain_id,
                ) from exc
            except agent_repo.AgentCircle as exc:
                raise ApiError(
                    422, "agents.uses_itself", str(exc), circle=" -> ".join(exc.circle)
                ) from exc
            except CommandBindingRefused as exc:
                raise ApiError(422, "agents.name_taken", str(exc), reason=str(exc)) from exc
            except ViewCallsAgent as exc:  # REQ-2478: a view calls no agent
                view, called = exc.params["view"], exc.params["agent"]
                raise ApiError(422, exc.code, str(exc), view=view, agent=called) from exc
    await _serve_agents_as_stored()
    return _definition(request, agent.model_dump())


@router.post("/agent-definitions/{name}/page")
async def preview_page(request: Request, name: str, body: AgentBody) -> dict:
    """The page the definition would draw, for the live view beside its form; nothing is kept."""
    require_capability_request(request, AGENT_RW)
    agent = _checked(name, body)
    if name != ask_your_data.NAME:  # read as get_definition reads it
        require_right_in_domains_request(request, AGENT_RW, {agent.domain_id})
    held = agent.model_dump()
    domains = list(dict.fromkeys([agent.domain_id, *agent.other_domains]))
    layout = [LayoutBlock.model_validate(b) for b in held["layout"]]
    parts = _Offered(contract_of(held), settings_of(held), layout, held["views"], domains, {})
    return {
        "page": parts.page(name, {}),
        "contract": describe(parts.contract, parts.settings, domains, {}, {}),
    }


@router.post("/agent-definitions/{name}/plan")
async def fix_plan(request: Request, name: str, body: FixPlanBody) -> dict:
    """Fix the plan (REQ-2479): the steps of the run ``body`` gives, as the agent's plan, for its
    author to read, edit and save as any change of the agent. Nothing is kept here."""
    from provisa.agents.as_command import asked_of
    from provisa.agents.plan_fix import PlanNotFixed, fixed
    from provisa.api.mcp.chat import ANSWER_NOW_PREFIX
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        held = _defined_by_caller(request, name, await agent_repo.get(conn, name))
    domains = [held["domain_id"], *held["other_domains"]]
    asked = asked_of(contract_of(held), name, body.asked, domains)
    try:
        plan = fixed(held, body.messages, asked, ANSWER_NOW_PREFIX)
    except PlanNotFixed as exc:
        raise ApiError(422, "agents.plan_not_fixed", str(exc), reason=str(exc)) from exc
    return {"plan": [step.model_dump() for step in plan.steps], "notes": plan.notes}


@router.delete("/agent-definitions/{name}")
async def delete_definition(request: Request, name: str) -> dict:
    """Delete an agent: its chat page and its MCP address stop working. Refused while another agent
    uses it."""
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        async with conn.transaction():
            _defined_by_caller(request, name, await agent_repo.get(conn, name))
            try:
                await agent_repo.delete(conn, name)
            except agent_repo.AgentDeleteRefused as exc:  # REQ-2478: an agent uses it
                raise ApiError(409, "agents.in_use", str(exc), name=name, reason=str(exc)) from exc
    await _serve_agents_as_stored()
    return {"deleted": name}


async def _serve_agents_as_stored() -> None:
    """Build the model again where what it holds of the agents changed: each one's name, domain and
    roles, which the entitlement lists are read against (REQ-2219), and the signature it is called
    by as a command (REQ-2478). A change of the rest (its instructions, say) builds nothing
    (config_stamp.NOT_READ_BY_THE_BUILD)."""
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas(if_stale=True)


async def require_agents_importable(
    conn: "Connection", request: Request, config: "ProvisaConfig"
) -> None:
    """Refuse an import that creates or changes an agent, or a tag on one, in a domain where the
    caller does not hold ``agent_rw``: its text reaches a model whichever way it arrives. An agent
    or a tag the import states as it already stands asks nothing."""
    from provisa.core.repositories import agent as agent_repo

    touched = await _domains_of_changed_tags(conn, config)
    for agent in config.agents:
        held = await agent_repo.get(conn, agent.name)
        if held != agent.model_dump():
            touched |= {agent.domain_id} | (set() if held is None else {held["domain_id"]})
    if touched:
        require_right_in_domains_request(request, AGENT_RW, touched)


async def _domains_of_changed_tags(conn: "Connection", config: "ProvisaConfig") -> set[str]:
    """The domains of the agents ``config`` puts a tag on, or changes one of: where each is stored,
    and where ``config`` declares it. A tag it states as it already stands is no change."""
    from provisa.core.repositories import agent as agent_repo
    from provisa.core.repositories import tag as tag_repo

    declared = {agent.name: agent.domain_id for agent in config.agents}
    changed: set[str] = set()
    for tag in config.tag_assignments:
        if (
            tag.object_type == "agent"
            and tag.agent_name is not None
            and not await tag_repo.stands(conn, tag)
        ):
            changed.add(tag.agent_name)
    domains = {declared[name] for name in changed & declared.keys()}
    for name in changed:
        held = await agent_repo.get(conn, name)
        if held is not None:
            domains.add(held["domain_id"])
    return domains


def agent_change_right(held: EnvRights) -> "AgentChangeRight":
    """What a load into an environment asks of its caller for each agent it creates, changes or
    removes: ``agent_rw`` in the agent's domain, as saving it does. ``held`` is what the caller
    holds in the environment the load changes. Refused naming the agent."""

    def _ask(name: str, domains: frozenset[str]) -> None:
        refusal = right_domain_refusal(held.identity, held, AGENT_RW, domains)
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
    #: None for one with no page (REQ-2478).
    layout: list[LayoutBlock] | None
    views: list[View]
    domains: list[str]
    #: The setting values their role leaves no choice of (:func:`_fixed`).
    fixed: Mapping[str, Any]

    def blocks(self, name: str) -> list[LayoutBlock]:
        """The blocks of its page; refused for one with no page (REQ-2478)."""
        if self.layout is None:
            raise ApiError(
                404,
                "agents.no_page",
                f"The agent {name!r} has no page: it is called as a command",
                name=name,
            )
        return self.layout

    def page(self, name: str, kept: Mapping[str, Any]) -> dict[str, Any]:
        return describe_page(
            self.contract,
            self.settings,
            self.blocks(name),
            self.views,
            self.domains,
            kept,
            self.fixed,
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
    _require_site(request, held)
    layout = None if is_headless(held) else [LayoutBlock.model_validate(b) for b in held["layout"]]
    # REQ-2469: a generated query is shown to a holder of query_development alone.
    if layout is not None and not has_capability_request(
        request, Capability.QUERY_DEVELOPMENT.value
    ):
        layout = [b for b in layout if not _of_queries(b)]
    return _Offered(
        contract_of(held),
        _settings(request, held),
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
    """What a call of an agent takes and the results it returns."""
    parts, kept = await _offered_and_kept(request, name)
    return describe(parts.contract, parts.settings, parts.domains, kept, parts.fixed)


@router.get("/agents/{name}/page")
async def get_page(request: Request, name: str) -> dict:
    """An agent's page: its layout, and each setting with its value for the caller."""
    parts, kept = await _offered_and_kept(request, name)
    return parts.page(name, kept)


@router.put("/agents/{name}/settings")
async def save_setting_values(request: Request, name: str, body: SettingValuesBody) -> dict:
    """Save the caller's own values of an agent's settings, all of them: one left out goes back to
    its default."""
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
            # REQ-603: likewise any join, which a role that may not use it is shown as the choice
            # below it: saved unchanged, it is still what they chose.
            offered_it = any(ANY_JOIN in s.options for s in parts.settings if s.name == STRICT)
            if (before.get(STRICT), values.get(STRICT), offered_it) == (
                ANY_JOIN,
                SQL_CYPHER,
                False,
            ):
                values[STRICT] = ANY_JOIN
            await agent_repo.keep_values(conn, name, person, values)
    return parts.page(name, values)


@router.post("/agents/{name}/widgets/{at}/rows")
async def widget_rows(request: Request, name: str, at: int, body: WidgetRowsBody) -> dict:
    """The rows of the data widget at place ``at`` of the page the caller is offered, read from its
    source with the page values given, by the rules of any other query and as the caller's role
    (REQ-2465). One that is refused says so, in its place; the others are read apart from it."""
    from provisa.api.app import state
    from provisa.api.mcp import tools as mcp_tools

    _agent_user(request)
    async with _db().acquire() as conn:
        parts = await _offered_parts(conn, request, name)
    layout = parts.blocks(name)
    if not 0 <= at < len(layout):
        raise ApiError(
            404, "agents.no_widget", f"The page of {name!r} has no block {at}", name=name, at=at
        )
    block = layout[at]
    source = widgets.source_of(block)
    if source is None or source.kind == "entity":
        raise ApiError(
            422,
            "agents.no_source",
            f"Block {at} of the page of {name!r} reads no rows of a source of its own",
            name=name,
            at=at,
        )
    try:
        values = widgets.values_in_force(layout, body.values)
    except ValueError as exc:
        raise ApiError(422, "agents.value_refused", str(exc), reason=str(exc)) from exc
    ran = widgets.statement(block, values)
    try:
        read = await mcp_tools.run_sql(
            state, acting_role_of_request(request), ran.sql, params=ran.params
        )
    except (PermissionError, ValueError) as exc:
        raise ApiError(403, "agents.widget_refused", str(exc), reason=str(exc)) from exc
    # REQ-2469: the statement run is shown to a holder of query_development alone.
    shown = has_capability_request(request, Capability.QUERY_DEVELOPMENT.value)
    return {
        "columns": read["columns"],
        "rows": read["rows"],
        "total_rows": read["total_rows"],
        "truncated": read["truncated"],
        # When its data is from: the read is made now, by the rules of any other query.
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "statement": ran.sql if shown else None,
    }


@router.post("/agent-definitions/{name}/pin")
async def pin_answer(request: Request, name: str, body: PinBody) -> dict:
    """Put an answer of the conversation on the agent's page, for whoever may change the agent, as
    one of its results: it opens on the rows of the query the answer came from, and a message
    changes it with the others (REQ-2465). An agent with no layout of its own keeps its plain page,
    and one that declared no result keeps its answer in text."""
    from provisa.core.models import Agent
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        async with conn.transaction():
            held = _defined_by_caller(request, name, await agent_repo.get(conn, name))
            laid_out = [LayoutBlock.model_validate(b) for b in held["layout"]]
            contract = contract_of(held)
            layout = laid_out if laid_out else plain_layout(contract, settings_of(held))
            try:
                contract, layout = widgets.with_answer(
                    contract, layout, body.widget, body.sql, body.question, body.result
                )
            except ValueError as exc:
                raise ApiError(422, "agents.invalid", str(exc), reason=str(exc)) from exc
            try:
                agent = Agent.model_validate(
                    {
                        **held,
                        "contract": contract.model_dump(),
                        "layout": [b.model_dump() for b in layout],
                    }
                )
            except ValidationError as exc:
                reason = "; ".join(str(e["msg"]) for e in exc.errors())
                raise ApiError(422, "agents.invalid", reason, reason=reason) from exc
            await agent_repo.upsert(conn, agent)
    await _serve_agents_as_stored()
    return _answer(request, agent.model_dump())


async def _approval(request: Request, name: str) -> dict:
    """What the caller approved the agent to do, what it did and what it asks."""
    from provisa.agents import approvals
    from provisa.api.app import state
    from provisa.api.engine_error_names import client_value
    from provisa.api.mcp.standing_approval import read_the_same

    person = _agent_user(request)
    role = acting_role_of_request(request)
    async with _db().acquire() as conn:
        held = await approvals.given(conn, name, person)
        kept = await approvals.listed(conn, name, person)

    # What an action kept, its words, statement, arguments, error and earlier values, is shown
    # only to a role that reads what it read as that role did then (reviews 3 and 4): words a
    # run closed with may quote rows read under a role since taken.
    same = read_the_same(state, role)
    shown = {k["id"]: same(k["read_as"]) for k in kept}

    def withheld_or(k: Mapping[str, Any], value: Any) -> Any:
        return value if shown[k["id"]] else None

    return {
        "approval": None
        if held is None
        else {"text": held.text, "roles": list(held.roles), "givenAt": held.given_at},
        "actions": [
            {
                "id": k["id"],
                "at": k["at"],
                "triggerId": k["trigger_id"],
                "says": withheld_or(k, k["says"]),
                "command": k["command"],
                "arguments": withheld_or(k, k["arguments"]),
                "statement": withheld_or(k, k["statement"]),
                "outcome": k["outcome"],
                "error": client_value(withheld_or(k, k["error"])),
                "earlier": withheld_or(k, k["earlier"]),
                # Kept, but not shown to the role the caller acts as now.
                "withheld": not shown[k["id"]],
            }
            for k in kept
        ],
    }


@router.get("/agents/{name}/approval")
async def get_approval(request: Request, name: str) -> dict:  # REQ-2471
    """What the caller approved an agent to do without asking, what it did by itself for them, and
    the questions that wait for them."""
    _agent_user(request)
    await agent_to_use(acting_role_of_request(request), name)
    return await _approval(request, name)


@router.put("/agents/{name}/approval")
async def give_approval(request: Request, name: str, body: ApprovalBody) -> dict:  # REQ-2471
    """Give or edit the caller's approval of what an agent may do without asking, in their words."""
    from provisa.agents import approvals
    from provisa.api.app import state
    from provisa.api.mcp.standing_approval import roles_named

    person = _agent_user(request)
    role = acting_role_of_request(request)
    await agent_to_use(role, name)
    text = body.text.strip()
    if not text:
        raise ApiError(
            422, "agents.approval_empty", "Say in your own words what it may do without asking"
        )
    async with _db().acquire() as conn:
        await approvals.give(conn, name, person, text, roles_named(state, role))
    return await _approval(request, name)


@router.delete("/agents/{name}/approval")
async def withdraw_approval(request: Request, name: str) -> dict:  # REQ-2471
    """Withdraw the caller's approval of what an agent may do without asking.

    Open to whoever gave one, entitled to the agent still or not: a person can always take back
    what they approved."""
    from provisa.agents import approvals

    person = _agent_user(request)
    async with _db().acquire() as conn:
        await approvals.withdraw(conn, name, person)
    return await _approval(request, name)


@router.post("/agents/{name}/questions/{question_id}")
async def answer_question(
    request: Request, name: str, question_id: str, body: AnswerBody
) -> dict:  # REQ-2471
    """Answer a question an agent left waiting for the caller: have its change made, or dismiss it.

    The change runs as the caller, within the agent's domains; how it ended is on its row, a
    refusal of the caller's own rights among it."""
    from provisa.agents import approvals, mcp_address
    from provisa.api.app import state
    from provisa.api.mcp import standing_approval

    person = _agent_user(request)
    served = await agent_at_mcp_address(request, name)
    async with _db().acquire() as conn:
        async with conn.transaction():  # one refused below waits on
            taken = await approvals.take_question(
                conn,
                name,
                person,
                question_id,
                approvals.RUNNING if body.run else approvals.DISMISSED,
            )
            if taken is None:
                raise ApiError(404, "agents.no_question", "No such question of yours waits here")
            if body.run and taken["command"] is None and taken["statement"] is None:
                raise ApiError(422, "agents.question_names_no_change", "It asks for no change")
            # A question shown withheld is not done unseen (review 4): the rollback leaves it
            # waiting, and it may still be dismissed.
            role = acting_role_of_request(request)
            if body.run and not standing_approval.still_read_as(state, role, taken["read_as"]):
                raise ApiError(
                    403,
                    "agents.question_withheld",
                    "What this question is about is not shown to your role, so it cannot be done "
                    "from here",
                )
    if body.run:
        with mcp_address.serving(served):
            try:
                await standing_approval.answer(
                    state,
                    role,
                    taken,
                    scope=served.scope(),
                    request=request,
                )
            except Exception as failed:  # allow-ble: kept on the question's row, which is answered below; its text may quote rows the person read, so only its kind is logged (REQ-2471, review 8, B2)
                log.error(
                    "agent %s: the change a person had made failed: %s", name, type(failed).__name__
                )
    return await _approval(request, name)


@router.get("/agent-widgets")
async def list_widgets(request: Request) -> dict:
    """The widgets a block of an agent's layout may be, each with what it shows and its
    parameters."""
    _require_user(request)
    return {"widgets": [w.model_dump(mode="json") for w in WIDGETS]}
