# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2e9f14-3b68-4c05-9a71-e84f06c5d2b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent acting under the approval a person gave it (REQ-2471; the text and what is kept are
``agents.approvals``).

:func:`act` makes one change as the person, through the pipeline and the governed dispatch every
call of theirs goes through, audited as theirs with the agent as its source. :func:`run_unattended`
is one run of the agent that a trigger started, in the same chat engine: it acts for the person of
the trigger, in the roles of the approval, as far as they hold them now, and does nothing without
one.
"""

# Requirements: REQ-2471, REQ-2054, REQ-1263

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from provisa.agents import approvals
from provisa.agents.approvals import Action, Approval, Standing
from provisa.nl.scope import Scope

if TYPE_CHECKING:
    from provisa.agents.chat_page import AgentTurn
    from provisa.auth.models import AuthIdentity

#: The model calls one unattended run may take. Nobody is there to say go on, so it is more than a
#: message of a conversation has.
_ROUNDS = 24


class NoApproval(PermissionError):
    """An agent would act by itself with no approval of the person's in force."""


def source_of(agent: str) -> str:
    """What the audit log names as the source of what an agent does under an approval."""
    return f"agent:{agent}"


def roles_named(state: Any, role: str) -> tuple[str, ...]:
    """The roles a request acting as ``role`` names: a meta-role's members, and the derived roles
    (REQ-2057) it is qualified by."""
    from provisa.security.meta_role import acting_roles, is_meta_role_id

    qualifiers = state.meta_qualifiers.get(role, ()) if is_meta_role_id(role) else ()
    return tuple(dict.fromkeys((*acting_roles(state, role), *qualifiers)))


async def standing_of(state: Any, agent: str, person: str, role: str) -> Standing:
    """How a conversation of ``person``, acting as ``role``, stands with their approval."""
    async with state.model_db.acquire() as conn:
        held = await approvals.given(conn, agent, person)
    if held is not None and not held.in_force_for(roles_named(state, role)):
        held = None
    return Standing(held)


# -- one change ------------------------------------------------------------------------------------


def _checked(state: Any, role: str, action: Action) -> Action:
    """``action`` ready to run. ValueError where it is no one statement, or touches rows that exist
    and does not say which."""
    if action.sql is None:
        return action
    import sqlglot
    from sqlglot import exp

    from provisa.api.mcp.sql_quoting import quote_identifiers
    from provisa.api.mcp.statement_changes import refuse_change

    sql, error = quote_identifiers(action.sql)
    if error is not None:
        raise ValueError(f"the statement could not be read: {error}")
    statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    if len(statements) != 1:
        raise ValueError(f"sql holds {len(statements)} statements: give one")
    touches = statements[0].find(
        exp.Update, exp.Delete, exp.Merge, exp.OnConflict, exp.TruncateTable
    )
    if action.reads is None:
        if touches is not None:
            raise ValueError(
                "this statement changes or removes rows that exist: give in reads the SELECT of "
                "those rows, and compare what it returns with the approval first"
            )
        return replace(action, sql=sql)
    reads, error = quote_identifiers(action.reads)
    if error is not None:
        raise ValueError(f"reads could not be read: {error}")
    refuse_change(state, role, "sql", reads)
    return replace(action, sql=sql, reads=reads)


async def _run(state: Any, role: str, action: Action, request: Any) -> tuple[dict, dict | None]:
    """Make the change ``action``: what it answers, and the rows it touches as they were before it,
    as far as ``role`` may see them."""
    from provisa.api.json_response import dumps_plain
    from provisa.api.mcp import tools as mcp_tools

    if action.command is not None:
        from provisa.api.mcp.chat import run_command

        assert action.arguments is not None  # Action.of
        arguments = dict(action.arguments)
        return await run_command(state, role, action.command, arguments, request=request), None
    earlier = None
    if action.reads is not None:
        read = await mcp_tools.run_sql(state, role, action.reads)
        earlier = json.loads(dumps_plain({"rows": read["rows"], "total_rows": read["total_rows"]}))
    assert action.sql is not None  # Action.of
    return await mcp_tools.run_sql(state, role, action.sql), earlier


async def _made(
    state: Any, role: str, action: Action, kept: str, *, agent: str, person: str, request: Any
) -> dict:
    """Run ``action``, whose row is ``kept``, and keep how it ended."""
    from provisa.api.mcp.chat import tool_error
    from provisa.audit.context import audit_identity_scope

    try:
        with audit_identity_scope(person, source_of(agent)):
            answer, earlier = await _run(state, role, action, request)
    except Exception as exc:
        async with state.model_db.acquire() as conn:
            await approvals.ended(conn, kept, approvals.FAILED, error=tool_error(exc))
        raise
    async with state.model_db.acquire() as conn:
        await approvals.ended(conn, kept, approvals.SUCCEEDED, earlier=earlier)
    return answer if earlier is None else {**answer, "earlier": earlier}


async def act(
    state: Any,
    role: str,
    agent: "AgentTurn",
    given: Mapping[str, Any],
    *,
    scope: Scope,
    request: Any,
) -> dict:
    """What a call of ``act_under_approval`` answers. The approval is read again: one withdrawn or
    edited since the turn began covers nothing more of it."""
    from provisa.security.selected_domains import within

    standing = agent.standing
    assert standing is not None and standing.approval is not None  # the tool is offered with one
    approval = standing.approval
    covered = given.get("covered_by")
    if not isinstance(covered, str) or not covered.strip():
        raise ValueError("covered_by is missing: the words of the approval that cover this")
    action = Action.of(given)
    if action is None:
        raise ValueError("name what to do: a command with its arguments, or sql")
    action = _checked(state, role, action)
    async with state.model_db.acquire() as conn:
        now = await approvals.given(conn, agent.name, approval.person)
        if now is None or (now.text, now.roles) != (approval.text, approval.roles):
            raise NoApproval("the person has withdrawn or changed the approval: do no more by it")
        kept = await approvals.keep(
            conn,
            agent.name,
            approval.person,
            approvals.RUNNING,
            covered,
            action,
            trigger_id=standing.trigger_id,
        )
    with within(scope):
        return await _made(
            state,
            role,
            action,
            kept,
            agent=agent.name,
            person=approval.person,
            request=request,
        )


async def ask(state: Any, role: str, agent: "AgentTurn", given: Mapping[str, Any]) -> dict:
    """What a call of ``leave_question`` answers: the question waits for the person."""
    standing = agent.standing
    assert standing is not None and standing.approval is not None  # as for act
    question = given.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question is missing")
    action = Action.of(given)
    if action is not None:
        action = _checked(state, role, action)
    async with state.model_db.acquire() as conn:
        await approvals.keep(
            conn,
            agent.name,
            standing.approval.person,
            approvals.WAITING,
            question,
            action,
            trigger_id=standing.trigger_id,
        )
    return {"waiting": "The question is kept for the person. Go on with the rest."}


async def answer(
    state: Any, role: str, question: Mapping[str, Any], *, scope: Scope, request: Any
) -> dict:
    """Make the change a waiting question (its row, taken as running) is about, as the person who
    answers it."""
    from provisa.security.selected_domains import within

    action = Action(
        command=question["command"],
        arguments=question["arguments"],
        sql=question["statement"],
        reads=question["reads"],
    )
    with within(scope):
        return await _made(
            state,
            role,
            action,
            question["id"],
            agent=question["agent_name"],
            person=question["user_id"],
            request=request,
        )


# -- a run a trigger started -----------------------------------------------------------------------


async def _identity_of(state: Any, org_id: str, approval: Approval) -> tuple["AuthIdentity", str]:
    """The person of ``approval`` as they stand now, and the role a run acts as: the approval's
    roles, each still held. They are not signed in, so they are read as the owner of a personal
    access token is (REQ-1263), its scopes the approval's roles. PermissionError when they are
    no longer of the org, no longer hold a role, or cannot be read."""
    from provisa.audit.context import ANONYMOUS_USER
    from provisa.auth.bearer import auth_active
    from provisa.auth.models import NO_END, AuthIdentity, OwnerListsUnread
    from provisa.security.meta_role import resolve_requested_role

    named = ",".join(approval.roles)
    if not auth_active(state, "agents"):
        if approval.person != ANONYMOUS_USER:
            raise NoApproval(f"{approval.person!r} does not sign in to this deployment")
        # REQ-535: its one caller acts as whatever roles a request names.
        role = resolve_requested_role(state, set(approval.roles), named)
        return AuthIdentity(
            user_id=ANONYMOUS_USER,
            email=None,
            display_name=None,
            roles=list(approval.roles),
            acting_roles=[role],
        ), role

    from provisa.api.org_resolve import resolve_session_org
    from provisa.auth.derived_roles import principal_of
    from provisa.auth.held_assignments import may_act_cross_org, sign_in_roles
    from provisa.auth.wiring import build_auth_provider

    provider = build_auth_provider(state.auth_config, admin_pool=state.admin_db)
    try:
        identity = await provider.with_owner_lists(
            AuthIdentity(
                user_id=approval.person,
                email=None,
                display_name=None,
                roles=[],
                raw_claims={
                    "pat": True,
                    "scopes": list(approval.roles),
                    "token_name": f"approval of {approval.agent}",
                },
                active_org_id=org_id,
                credential="pat",
                proven_until=NO_END,
            )
        )
    except (OwnerListsUnread, ValueError) as unread:
        raise NoApproval(
            f"what {approval.person!r} may do cannot be read now, so {approval.agent} does "
            "nothing for them: they sign in again"
        ) from unread
    await resolve_session_org(
        state,
        user_id=approval.person,
        can_act_any_org=await may_act_cross_org(state, identity),
        credential_org=org_id,
    )
    _, held = await sign_in_roles(state, identity, org_id)
    role = resolve_requested_role(state, set(held), named, lambda: principal_of(state, identity)[1])
    return replace(identity, acting_roles=[role]), role


def _request_of(identity: "AuthIdentity", org_id: str, role: str) -> Any:
    """What the tools that act as the person read of a request, for a run that has none. Its app
    serves no route: an unattended agent has none of the admin API."""
    from fastapi import FastAPI

    return SimpleNamespace(
        headers={},
        app=FastAPI(),
        state=SimpleNamespace(identity=identity, active_org_id=org_id, role=role),
    )


async def run_unattended(
    state: Any,
    org_id: str,
    agent: str,
    person: str,
    *,
    trigger_id: str,
    fired_by: str | None,
    given: Mapping[str, Any],
) -> None:
    """One run of ``agent`` for ``person``, started by the trigger ``trigger_id`` with nobody there.
    Called with ``org_id`` bound. Raises when they gave it no approval, when they may no longer act
    as it says, and when the agent could not finish."""
    from provisa.agents.chat_page import AgentTurn
    from provisa.api.admin.agents_admin import agent_at_mcp_address
    from provisa.api.mcp.chat import run_chat
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope
    from provisa.core.request_context import current_acting_role

    async with state.model_db.acquire() as conn:
        approval = await approvals.given(conn, agent, person)
    if approval is None:
        raise NoApproval(f"{person!r} has given {agent} no approval, so it does nothing by itself")
    identity, role = await _identity_of(state, org_id, approval)
    request = _request_of(identity, org_id, role)
    said = ""
    acting = current_acting_role.set(role)
    try:
        with principal_scope(state, identity, role), audit_identity_scope(person, source_of(agent)):
            served = await agent_at_mcp_address(request, agent)
            turn = run_chat(
                state,
                role,
                [
                    {
                        "role": "user",
                        "content": approvals.started_by(trigger_id, fired_by, given),
                    }
                ],
                max_iterations=_ROUNDS,
                request=request,
                domains=sorted(served.scope()),
                agent=AgentTurn(served, standing=Standing(approval, trigger_id)),
            )
            async with contextlib.aclosing(turn) as events:
                async for event in events:
                    if event["type"] == "error":
                        raise RuntimeError(event["error"])
                    if event["type"] == "text":
                        if event.get("unanswered"):
                            raise RuntimeError(event["text"].strip())
                        said += event["text"]
    finally:
        current_acting_role.reset(acting)
    async with state.model_db.acquire() as conn:
        await approvals.keep(
            conn, agent, person, approvals.SAID, said.strip(), trigger_id=trigger_id
        )
