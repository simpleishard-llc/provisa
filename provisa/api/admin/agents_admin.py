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

# Requirements: REQ-2465, REQ-2219, REQ-2469, REQ-2471

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from provisa.agents.contract import (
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


class ApprovalBody(BaseModel):  # REQ-2471
    model_config = ConfigDict(extra="forbid")

    text: str


class AnswerBody(BaseModel):  # REQ-2471
    model_config = ConfigDict(extra="forbid")

    #: Have the change made; false dismisses the question.
    run: bool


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
    from provisa.core.repositories import agent as agent_repo
    from provisa.entitlements.runtime import reaches_agent

    async with _db().acquire() as conn:
        held = await agent_repo.get(conn, name)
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
        settings=values_in_force(settings_of(held), offer["domains"], kept),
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
    from provisa.core.repositories import agent as agent_repo

    _require_user(request)
    reach = _reach(request)
    async with _db().acquire() as conn:
        held = await agent_repo.list_all(conn)
    return {"agents": [_answer(request, o) for a in held if (o := offered(a, reach)) is not None]}


@router.get("/agents/{name}")
async def get_agent(request: Request, name: str) -> dict:
    _require_user(request)
    held = await agent_to_use(acting_role_of_request(request), name)
    offer = offered(held, _reach(request))
    assert offer is not None  # agent_to_use refused whoever is not entitled to it
    return _answer(request, offer)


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
    from provisa.core.repositories import agent as agent_repo

    require_capability_request(request, AGENT_RW)
    async with _db().acquire() as conn:
        held = await agent_repo.get(conn, name)
    if held is None:
        raise _not_found(name)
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
    parts = _Offered(contract_of(held), settings_of(held), layout, held["views"], domains)
    return {
        "page": parts.page({}),
        "contract": describe(parts.contract, parts.settings, domains, {}),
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

    def page(self, kept: Mapping[str, Any]) -> dict[str, Any]:
        return describe_page(
            self.contract, self.settings, self.layout, self.views, self.domains, kept
        )


async def _offered_parts(conn: "Connection", request: Request, name: str) -> _Offered:
    """The agent ``name`` as the caller is offered it; refused as :func:`get_agent` refuses."""
    from provisa.core.repositories import agent as agent_repo

    held = await agent_repo.get(conn, name)
    offer = None if held is None else offered(held, _reach(request))
    if held is None or offer is None:
        raise _not_found(name)
    layout = [LayoutBlock.model_validate(b) for b in held["layout"]]
    return _Offered(contract_of(held), settings_of(held), layout, held["views"], offer["domains"])


async def _offered_and_kept(request: Request, name: str) -> tuple[_Offered, dict[str, Any]]:
    from provisa.core.repositories import agent as agent_repo

    person = _agent_user(request)
    async with _db().acquire() as conn:
        parts = await _offered_parts(conn, request, name)
        return parts, await agent_repo.kept_values(conn, name, person)


@router.get("/agents/{name}/contract")
async def get_contract(request: Request, name: str) -> dict:
    parts, kept = await _offered_and_kept(request, name)
    return describe(parts.contract, parts.settings, parts.domains, kept)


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
            await agent_repo.keep_values(conn, name, person, body.values)
    return parts.page(body.values)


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
    _agent_user(request)
    await agent_to_use(acting_role_of_request(request), name)
    return await _approval(request, name)


@router.put("/agents/{name}/approval")
async def give_approval(request: Request, name: str, body: ApprovalBody) -> dict:  # REQ-2471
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
    """Open to whoever gave one, entitled to the agent still or not: a person can always take back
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
    """The change runs as the caller, within the agent's domains; how it ended is on its row, a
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
            except Exception:  # noqa: BLE001 - kept on the question's row, which is answered below
                log.exception("agent %s: the change a person had made failed", name)
    return await _approval(request, name)


@router.get("/agent-widgets")
async def list_widgets(request: Request) -> dict:
    _require_user(request)
    return {"widgets": [w.model_dump(mode="json") for w in WIDGETS]}
