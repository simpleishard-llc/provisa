# Copyright (c) 2026 Kenneth Stott
# Canary: 8bb0c139-54fa-4793-b8e2-48c8a84b31f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The data changes behind the MCP tools as system commands (REQ-1008, amended 2026-12-02).

``CALL provisa.refresh_mv(mv_id)``, ``provisa.graph_clear()``, ``provisa.profiler_run(source_id)``,
``provisa.profile_table(table_id)``, ``provisa.synthetic_generate(dataset_id)``,
``provisa.synthetic_drop(dataset_id)``, ``provisa.environment_generate_model(env, runs, seed,
scale, digest)``, ``provisa.environment_recopy_sources(env, sources)`` and
``provisa.environment_reset_mutations(env)`` are built-ins (core/system_commands.yaml), called on
every protocol through the one command invocation (``invoke_tracked_function``), which admits the
caller by the command's grant first. Each grant mirrors the right its tool asked for.

Inside, every change runs as the caller under the caller's rights: the admin route the UI calls is
handed a request acting as the caller's role, for the principal the surface bound
(:func:`provisa.audit.context.current_audit_identity`) in the org bound for the call, so the
route's own guard decides as it does for the UI. The MCP and Polly tools of the same purpose only
call these commands (api/mcp/tool_commands.py) and read the rows back with :func:`answer`.

A value that is a list or a mapping is one JSON text column, as SQL clients read it: the columns
:data:`JSON_COLUMNS` names, always JSON whatever the value.
"""

# Requirements: REQ-1008, REQ-2176, REQ-1934, REQ-1942, REQ-133, REQ-1263

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from typing import Any

from provisa.api.engine_error_names import client_text

#: The columns each command answers as JSON text, by tool.
JSON_COLUMNS: dict[str, frozenset[str]] = {
    "run_profiler": frozenset({"requires"}),
    "generate_environment_model": frozenset({"warning"}),
    "recopy_environment_sources": frozenset({"sources"}),
    "reset_environment_mutations": frozenset({"tables"}),
}

#: The tools whose command answers one row per outcome; every other answers one row.
_MANY = frozenset({"run_profiler"})


def _row(tool: str, answer: dict) -> dict:
    encoded = JSON_COLUMNS.get(tool, frozenset())
    return {k: json.dumps(v, default=str) if k in encoded else v for k, v in answer.items()}


def answer(tool: str, rows: list[dict]) -> Any:
    """The rows ``tool``'s command answered, read back as the tool answers: its JSON columns
    decoded; one row as the mapping it is, or every row for a tool answering one per outcome."""
    encoded = JSON_COLUMNS.get(tool, frozenset())
    read = [
        {k: json.loads(v) if k in encoded and v is not None else v for k, v in r.items()}
        for r in rows
    ]
    if tool in _MANY:
        return read
    (one,) = read
    return one


def _caller(state: Any, role: str) -> tuple[str, str]:
    """The principal the surface bound for the call, and ``role``, a role it may act as. Every
    caller-facing surface binds its principal (audit.context)."""
    from provisa.api.mcp.tools import require_role
    from provisa.audit.context import current_audit_identity

    role = require_role(role, state)
    caller = current_audit_identity()
    if caller is None:
        raise RuntimeError(
            "a data-change command ran with no caller bound: every surface that calls a "
            "command binds its principal (audit.context.current_audit_identity)"
        )
    return caller.user_id, role


def _signed_in(user_id: str) -> Any:
    """The authenticated identity the surface bound the call for (its entitlement binding, which
    every caller-facing surface makes with the identity it checked); None where none was bound,
    as on a deployment that authenticates nobody."""
    from provisa.entitlements.runtime import bound_request

    bound = bound_request()
    signed_in = None if bound is None else bound.credential
    if signed_in is not None and signed_in.user_id != user_id:
        raise RuntimeError(
            f"a data-change command ran for {user_id!r} with {signed_in.user_id!r}'s credential "
            "bound: the audit identity and the entitlement binding name one caller"
        )
    return signed_in


def _held_claims(acting: tuple[str, ...], signed_in: Any) -> list[str]:
    """The role claims the call's identity carries: the roles it acts as, and with them every claim
    of a caller's sign-in, which say what it holds in another environment where roles come from
    claims (admin/env_rights). A personal access token's are in its ``owner_roles``."""
    from provisa.auth.held_assignments import token_scopes

    if signed_in is None or token_scopes(signed_in) is not None:
        return list(acting)
    return list(dict.fromkeys([*acting, *signed_in.roles]))


async def _acts_as_all(state: Any, acting: tuple[str, ...], signed_in: Any, org_id: str) -> bool:
    """Whether a call acting as ``acting``, which is not the role its caller's sign-in was settled
    for, acts as every role the caller holds (REQ-1528), read now in the environment bound for the
    call: a route may run a command as another role than the one its request acts as."""
    if signed_in is None:
        # Bound again from what a call captured, with no credential (EntitlementRequest): which
        # roles its person holds is not known, so the call has its role's rights and no more.
        return False
    from provisa.auth.held_assignments import acts_as_all, held_assignments

    held = await held_assignments(state, signed_in, org_id)
    return acts_as_all(state, acting, [a.role_id for a in held])


async def caller_request(state: Any, role: str) -> Any:
    """The request the admin route is handed: the caller acting as ``role``, in the org bound for
    the call. Its rights are the caller's, as over HTTP: those of the role it acts as, and, acting
    as every role it holds, what owning the environment the call is bound to confers (REQ-1528,
    env_routing) -- narrowed, for a
    personal access token, to what its scopes reach (REQ-1263, amended 2026-12-15): the identity
    carries the credential the surface authenticated: its kind, its scopes, the environment it was
    issued for (REQ-1503) and the roles its owner holds by their sign-in. Several roles acting
    together are carried as the roles they are (REQ-2060): a claim is one role."""
    from provisa.api.env_routing import bind_owner_capabilities
    from provisa.auth.models import AuthIdentity
    from provisa.core.request_context import active_env, require_current_org
    from provisa.security.rights import members_of

    user_id, role = _caller(state, role)
    org_id = require_current_org()
    signed_in = _signed_in(user_id)
    acting = members_of(role)
    identity = AuthIdentity(
        user_id=user_id,
        email=None,
        display_name=None,
        roles=_held_claims(acting, signed_in),
        active_org_id=org_id,
        acting_roles=list(acting),
        raw_claims={} if signed_in is None else dict(signed_in.raw_claims),
        credential=None if signed_in is None else signed_in.credential,
        credential_id=None if signed_in is None else signed_in.credential_id,
        credential_env=None if signed_in is None else signed_in.credential_env,
        owner_roles=None if signed_in is None else signed_in.owner_roles,
    )
    await bind_owner_capabilities(state.admin_db, org_id, active_env(), identity)
    if signed_in is not None and signed_in.acts_as == role:
        # The same roles the sign-in acts as: its own answer, which knows what the caller named.
        identity.acts_as, identity.acts_as_all = role, signed_in.acts_as_all
    elif identity.env_capabilities:
        identity.acts_as, identity.acts_as_all = (
            role,
            await _acts_as_all(state, acting, signed_in, org_id),
        )
    # The one header names the role, as a page's does: a change to another environment than the
    # one serving the call asks what that role holds there (admin/env_rights). A command call
    # carries no Idempotency-Key, so a decision applies as it always did (REQ-2216).
    return SimpleNamespace(
        headers={"x-provisa-role": ",".join(acting)},
        state=SimpleNamespace(identity=identity, active_org_id=org_id, role=role),
    )


def _text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


# -- materialized views ---------------------------------------------------------------------------


async def refresh_view(
    state: Any, mv_id: str, *, full: bool = False, window: date | None = None
) -> dict:
    """Refresh the materialized view ``mv_id`` now (REQ-133, REQ-2109, REQ-2120): what the admin
    refresh and ``provisa.refresh_mv`` both do, answered as the admin mutation's result fields.
    A failed refresh is answered as one, with the view's own error."""
    import logging

    mv = state.mv_registry.get(mv_id)
    if mv is None:
        return {
            "success": False,
            "message": client_text(f"MV {mv_id!r} not found"),
            "code": "schema.mv_not_found",
            "params": {"mv": mv_id},
        }
    from provisa.mv.refresh import (
        SealedBuildNotDone,
        SealedBuildRefused,
        refresh_failure,
        refresh_mv,
    )

    try:
        assert state.federation_engine is not None
        # REQ-879: coordinate the refresh across the fleet via the shared control-plane catalog.
        await refresh_mv(
            state.federation_engine,
            mv,
            state.mv_registry,
            store=state.model_db,
            ledger=state.tenant_db,
            full=full,
            window=window,
        )
        # refresh_mv records a failed refresh on the view and returns (it runs on the scheduler
        # too, where there is nobody to raise to). The caller who asked is answered: a failed
        # refresh is reported as one, with the view's own error -- the text the view list shows
        # as its last error.
        failure = refresh_failure(mv)
        if failure is not None:
            return {"success": False, "message": client_text(failure)}
        return {
            "success": True,
            "message": client_text(f"MV {mv_id!r} refreshed"),
            "code": "schema.mv_refreshed",
            "params": {"mv": mv_id},
        }
    except SealedBuildRefused as refused:  # REQ-2120
        return {
            "success": False,
            "message": client_text(str(refused)),
            "code": "schema.mv_window_needs_calendar",
            "params": {"mv": mv_id},
        }
    except SealedBuildNotDone as unsealed:  # REQ-2120
        return {
            "success": False,
            "message": client_text(str(unsealed)),
            "code": (
                "schema.mv_window_held"
                if unsealed.reason == "held"
                else "schema.mv_window_unchanged"
            ),
            "params": {"mv": mv_id, "day": unsealed.day.isoformat()},
        }
    except Exception as e:  # allow-ble: the admin refresh's own answer -- a refresh that failed is reported to the caller who asked, with its error
        logging.getLogger(__name__).exception("refresh_mv %r failed", mv_id)
        return {"success": False, "message": client_text(str(e))}


async def refresh_mv_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.refresh_mv(mv_id)``: the view refreshed as the caller, who needs what
    the admin refresh asks: the table editor's right (table_registration), or the right to author
    views in the view's own domain (REQ-2516)."""
    from provisa.api.admin.materialize_right import refresh_refusal
    from provisa.api.errors import ApiError

    request = await caller_request(state, role)
    refusal = await refresh_refusal(
        getattr(request.state, "identity", None), state, str(args["mv_id"])
    )
    if refusal is not None:
        raise ApiError(403, "auth.missing_capability", refusal)
    done = await refresh_view(state, str(args["mv_id"]))
    return [{"success": done["success"], "message": client_text(done["message"])}]


# -- the graph session ----------------------------------------------------------------------------


async def graph_clear(_args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.graph_clear()``: the caller's graph session ends (REQ-2176) -- the
    labels, nodes and relationships its Cypher made, on every client, are dropped."""
    from provisa.api import graph_session

    user_id, _role = _caller(state, role)
    await graph_session.clear(state, user_id)
    return [{"cleared": True}]


# -- the Data Profiler ------------------------------------------------------------------------------

#: The fields of one profiler outcome (profiler.source.run_source), each row carrying all of them.
_OUTCOME = ("table", "run_id", "error", "not_read", "requires")


async def profiler_run(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.profiler_run(source_id)``: every member table of the profiler
    profiled now, as the caller (source_registration). One row per member."""
    from provisa.api.admin.profiler_router import run_profiler as route

    outcomes = await route(await caller_request(state, role), str(args["source_id"]))
    return [_row("run_profiler", {k: o.get(k) for k in _OUTCOME}) for o in outcomes]


async def profile_table(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.profile_table(table_id)``: one table profiled now, as the caller
    (table_registration)."""
    from provisa.api.admin.profiler_router import run_profile_now

    return [await run_profile_now(await caller_request(state, role), int(args["table_id"]))]


# -- synthetic datasets ---------------------------------------------------------------------------


async def synthetic_generate(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.synthetic_generate(dataset_id)``: a dataset's rows generated into
    its store schema, as the caller (environment_management)."""
    from provisa.api.admin.synthetic_router import generate_dataset

    return [await generate_dataset(await caller_request(state, role), str(args["dataset_id"]))]


async def synthetic_drop(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.synthetic_drop(dataset_id)``: a dataset and its generated tables
    dropped, as the caller (environment_management)."""
    from provisa.api.admin.synthetic_router import drop_dataset

    return [await drop_dataset(await caller_request(state, role), str(args["dataset_id"]))]


# -- environment data (REQ-1942) ------------------------------------------------------------------


async def environment_recopy_sources(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.environment_recopy_sources(env, sources)``: the named sources'
    connections (comma-separated ids; null for every source) replaced with the parent's, as the
    caller (environment_data)."""
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.admin.environment_data_router import RecopyBody, recopy_sources

    request = await caller_request(state, role)
    require_capability_request(request, "environment_data")
    named = _text_or_none(args["sources"])
    sources = None if named is None else [s.strip() for s in named.split(",") if s.strip()]
    done = await recopy_sources(
        request, require_active_org_id(request), str(args["env"]), RecopyBody(sources=sources)
    )
    return [_row("recopy_environment_sources", done)]


async def environment_generate_model(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.environment_generate_model(env, runs, seed, scale, digest)``: a Test
    environment's whole model generated, as the caller (environment_data), in two calls. With no
    digest it answers the Limitations of Synthetic Data warning and generates nothing; given the
    warning's digest, with the same choices, it starts the generation. ``runs`` is each table's
    profile run by table id, as JSON text; null takes the plan's."""
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.admin.environment_data_router import (
        ConfirmBody,
        GenerateBody,
        confirm_generation,
        generate_model,
    )

    request = await caller_request(state, role)
    require_capability_request(request, "environment_data")
    written = _text_or_none(args["runs"])
    given = {} if written is None else {"runs": {int(k): v for k, v in json.loads(written).items()}}
    org_id = require_active_org_id(request)
    env = str(args["env"])
    seed = int(args["seed"])
    scale = float(args["scale"])
    digest = _text_or_none(args["digest"])
    if digest is None:  # REQ-1942: the first step answers the warning and generates nothing
        done = await generate_model(
            request, org_id, env, GenerateBody(seed=seed, scale=scale, **given)
        )
    else:
        body = ConfirmBody(seed=seed, scale=scale, digest=digest, **given)
        done = await confirm_generation(request, org_id, env, body)
    return [_row("generate_environment_model", done)]


async def environment_reset_mutations(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.environment_reset_mutations(env)``: a Reversible environment's kept
    mutations dropped, as the caller (environment_data)."""
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.admin.environment_data_router import reset_mutations

    request = await caller_request(state, role)
    require_capability_request(request, "environment_data")
    done = await reset_mutations(request, require_active_org_id(request), str(args["env"]))
    return [_row("reset_environment_mutations", done)]
