# Copyright (c) 2026 Kenneth Stott
# Canary: 6b3d9c17-4a82-4e56-9f01-2c7a0d4f8b62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared, surface-agnostic executor for registered tracked functions (REQ-872, REQ-869).

Authorizes by contract (REQ-869) then hands off to the extensible-function dispatcher
(REQ-885), which routes on ``impl_kind`` and emits a non-bypassable invocation trace
(REQ-886). ``source_procedure`` is the original REQ-205–208 stored-procedure path.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, NamedTuple

import httpx

from provisa.agents.as_command import AGENT, as_itself, is_agent, refuse_unnamed, withheld
from provisa.core.command_hints import declared as declared_hints, metered, used_model
from provisa.api.data.action_governance import ActionEnforcement, govern_action_rows
from provisa.api.data.argument_literals import UnknownLiteral, read_literal
from provisa.api.errors import ApiError
from provisa.core import identity_caches
from provisa.core.builtin_commands import is_system
from provisa.core.pg_error import PostgresError
from provisa.core.secrets import resolve_secrets
from provisa.executor.function_dispatch import dispatch_function
from provisa.security import sandbox_egress  # REQ-2006
from provisa.security.rights import require_role
from provisa.security.selected_domains import refuse_object
from provisa.security.mutation_authz import (
    CommandNotFound,
    MutationNotPermitted,
    admit_command as _admit_command,
    command_reachable,
)

if TYPE_CHECKING:
    from provisa.audit.pipeline import PendingAudit


def unknown_command(name: str) -> ApiError:
    """The one answer for a command that is not there for the caller: unregistered, not assigned
    to the role, or outside its domains. The same on every surface."""
    return ApiError(404, "functions.unknown_command", f"Unknown command: {name!r}", name=name)


def admit_command(command: dict, state, role_id: str | None, name: str) -> dict:
    """The one command admission (security/mutation_authz.admit_command) rendered as the API's
    answer: not found for a command the role may not use, 403 for a call without a role. Returns
    the acting role."""
    role = state.roles.get(role_id) if role_id is not None else None
    try:
        _admit_command(command, role, name)
    except CommandNotFound as exc:
        raise unknown_command(name) from exc
    except MutationNotPermitted as exc:
        raise ApiError(
            403,
            "authz.mutation_not_permitted",
            str(exc),
            field_name=exc.field_name,
            reason=exc.reason,
        ) from exc
    assert role is not None and role_id is not None  # admit_command refuses a call without one
    if withheld(state, role_id, command):  # REQ-2478: an agent takes the person's entitlement too
        raise unknown_command(name)
    refuse_unnamed(command)  # REQ-2478: an agent's turn calls only what the agent names
    # REQ-2253, REQ-2465: an AI-assisted call runs no command of a domain outside its own; one
    # Provisa ships reads the domains itself.
    if not is_system(command):
        refuse_object(f"Command {name!r}", {command.get("domain_id") or ""})
    return role


def _open_call(name: str, args: dict, state, role_id: str) -> "PendingAudit | None":
    """The record of a call: the command, the role, and the NAMES of its arguments (never their
    values). At Guaranteed the record that it started is committed (REQ-2410)."""
    enforced = {"command": {"name": name, "arguments": list(args)}}
    return _open(f"CALL {name}({', '.join(args)})", enforced, state, role_id)


def _open(text: str, enforced: dict, state, role_id: str) -> "PendingAudit | None":
    """The record of what ``text`` is about to do."""
    import time

    from provisa.audit.context import current_audit_identity
    from provisa.audit.pipeline import PendingAudit
    from provisa.audit.start import begin_started

    identity = current_audit_identity()
    if identity is None:
        return None
    return begin_started(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=text,
            language="sql",
            table_ids=[],
            started=time.monotonic(),
            model_stamp=state.model_stamp,
            enforced=enforced,
        ),
        state,
    )


def _recorded_call(
    name: str, args: dict, state, role_id: str
) -> contextlib.AbstractContextManager[None]:
    """Record a call, which the block runs (:func:`_recording`)."""
    enforced = {"command": {"name": name, "arguments": list(args)}}
    return _recording(f"CALL {name}({', '.join(args)})", enforced, state, role_id)


def recorded_statement(
    text: str, state, role_id: str
) -> contextlib.AbstractContextManager[None]:  # REQ-2515
    """Record a statement that changes the model itself, which the block runs."""
    return _recording(text, {}, state, role_id)


@contextlib.contextmanager
def _recording(text: str, enforced: dict, state, role_id: str) -> Iterator[None]:
    """Record what the block runs: before it runs; and at Guaranteed (REQ-2410) its start before it
    runs, and how it ended after."""
    from provisa.audit.pipeline import enqueue_audit

    pending = _open(text, enforced, state, role_id)
    if pending is None or pending.start is None:
        enqueue_audit(pending, 200, state, route="command")
        yield
        return
    status = 500
    try:
        yield
        status = 200
    except ApiError as exc:
        status = exc.status_code
        raise
    finally:
        enqueue_audit(pending, status, state, route="command")


def _statement_failed(fn: dict, exc: Exception) -> ApiError | None:
    """The error a statement command answers when its statement fails in the engine or a source:
    a 500 naming the command and the cause (``functions.statement_failed``), never the catch-all's
    bare "Internal server error". None for a failure answered by its own handler: a refusal or an
    error with its own code (a governance or parameter refusal, a read refused, a replica still
    building), the request's deadline, a resource error."""
    from provisa.core.read_refusal import ReadRefused
    from provisa.federation.replica_state import ReplicaBuilding

    answered = (
        PermissionError,
        ReadRefused,
        ReplicaBuilding,
        TimeoutError,
        MemoryError,
        ConnectionError,
    )
    if isinstance(exc, answered) or isinstance(getattr(exc, "code", None), str):
        return None
    name = fn["name"]
    return ApiError(
        500,
        "functions.statement_failed",
        f"Command {name!r} failed: {exc}",
        name=name,
        error=str(exc),
    )


async def _run_recorded(fn: dict, args: dict, state, role_id: str) -> list[dict]:  # REQ-2001
    """A statement command's run and its provenance record: enough to prove what produced the
    rows -- the statement as registered, its hash and contract version, the bound argument
    values, the models it embedded with (with their versions), the caller, its start and end,
    its outcome, the tables it read, the table it wrote and the rows affected. Written once the
    run ends, however it ends; append-only, as every audit row. No copy of the data is kept."""
    import time

    from provisa.audit.context import current_audit_identity
    from provisa.audit.pipeline import PendingAudit, enqueue_audit
    from provisa.audit.start import begin_started
    from provisa.executor.function_dispatch import _bind_arg_names
    from provisa.executor.statement_command import RUN_FACTS

    identity = current_audit_identity()
    contract = fn["contract"]
    values = _bind_arg_names(fn, args)

    def _pending(embed: list) -> PendingAudit | None:
        if identity is None:
            return None
        return PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=fn["binding"]["sql"],
            language="sql",
            table_ids=[],
            started=started,
            model_stamp=state.model_stamp,
            enforced={
                "command": {
                    "name": fn["name"],
                    "kind": "statement",
                    "statement_hash": contract["statement_hash"],
                    "contract_version": contract["version"],
                    "arguments": {k: _recorded(v) for k, v in values.items()},
                    "reads": list(contract["reads"]),
                    "writes": contract["writes"],
                    "embed": embed,
                }
            },
        )

    started = time.monotonic()
    opened = _pending([])
    if opened is not None:
        begin_started(opened, state)  # REQ-2410
    token = RUN_FACTS.set(None)
    status = 500
    try:
        rows = await dispatch_function(fn, args, state, role_id)
        status = 200
        return rows
    except ApiError as exc:
        status = exc.status_code
        raise
    except Exception as exc:  # allow-ble: request boundary -- a statement command's failure is answered by name, as a query's is (endpoint._executed)
        failed = _statement_failed(fn, exc)
        if failed is None:
            raise
        status = failed.status_code
        raise failed from exc
    finally:
        facts = RUN_FACTS.get()
        RUN_FACTS.reset(token)
        if facts is not None and facts["embed"]:
            used_model(None)  # REQ-2478
        ended = _pending(facts["embed"] if facts is not None else [])
        if ended is not None and opened is not None:
            ended.start = opened.start
        enqueue_audit(
            ended,
            status,
            state,
            route="command",
            row_count=facts["rows"] if facts is not None else None,
        )


def _recorded(value):
    """An argument value as the record holds it: JSON-safe, as given."""
    import json

    try:
        json.dumps(value)
    except TypeError:
        return str(value)
    return value


# id(state.tracked_functions) -> (that registry, {(id(role), id(webhooks), webhooks, language,
# single_domain): (role, webhooks, commands)}). A model change replaces its lists and role maps,
# never edits them (core/identity_caches, REQ-2149), so the objects a role's commands were read
# from are the version the answer is for; each entry holds them, so no id is reused while it
# answers. REQ-2403: the SQL surfaces ask on every statement (function_call.standalone_call).
_USABLE: dict[int, tuple[Any, dict[tuple[Any, ...], tuple[Any, Any, "_Usable"]]]] = (
    identity_caches.registered({})
)
_MAX_REGISTRIES = 64
_MAX_PER_REGISTRY = 1024


def usable_commands(
    state, role_id: str, *, webhooks: bool = True, language: str = "sql"
) -> dict[str, dict]:
    """The commands ``role_id`` may call, by their command binding in ``language`` (REQ-2168):
    assigned to it, in a domain it reaches, and offered in the language. A surface that
    recognizes a command by its name in the statement (SQL, Cypher) recognizes only these, so a
    command the role may not use reads exactly like a name that was never registered.

    Worked out once per role and model (REQ-2403) and shared: a caller reads it, never changes it.
    An agent (REQ-2478) is among them for a person entitled to it, which is asked on every call."""
    usable = _usable_by_role(state, role_id, webhooks, language)
    hidden = {n for n in usable.agents if withheld(state, role_id, usable.commands[n])}
    if not hidden:
        return usable.commands
    return {n: c for n, c in usable.commands.items() if n not in hidden}


class _Usable(NamedTuple):
    """The commands a role may call, and the names among them that are agents."""

    commands: dict[str, dict]
    agents: tuple[str, ...]


def _usable_by_role(state, role_id: str, webhooks: bool, language: str) -> _Usable:
    from provisa.core import domain_policy

    role = (getattr(state, "roles", None) or {}).get(role_id)
    if role is None:
        return _Usable({}, ())
    # The model's own objects, by identity: an empty list read as ``or {}`` would be a new one on
    # every call.
    functions = getattr(state, "tracked_functions", None)
    hooks = getattr(state, "tracked_webhooks", None) if webhooks else None
    key = (id(role), id(hooks), webhooks, language, domain_policy.single_domain())
    held = _USABLE.get(id(functions))
    if held is not None and held[0] is functions:
        kept = held[1].get(key)
        if kept is not None and kept[0] is role and kept[1] is hooks:
            return kept[2]
    commands = _usable_commands(role, functions, hooks, language)
    usable = _Usable(commands, tuple(n for n, c in commands.items() if is_agent(c)))
    if held is None or held[0] is not functions:
        if len(_USABLE) >= _MAX_REGISTRIES:
            _USABLE.pop(next(iter(_USABLE)), None)
        held = (functions, {})
        identity_caches.keep(_USABLE, functions, held)
    if len(held[1]) >= _MAX_PER_REGISTRY:
        held[1].pop(next(iter(held[1])), None)
    held[1][key] = (role, hooks, usable)
    return usable


def _usable_commands(
    role: dict, functions: dict[str, dict] | None, hooks: dict[str, dict] | None, language: str
) -> dict[str, dict]:
    from provisa.compiler.operation_function import offers_sql_form
    from provisa.core.command_bindings import bound

    pools = [functions or {}, hooks or {}]
    return bound(
        (
            command
            for pool in pools
            for command in pool.values()
            if command_reachable(command, role) and offers_sql_form(command, language)
        ),
        language,
    )


def command_named(state, role_id: str | None, language: str, name: str) -> str:
    """The command ``name`` calls in ``language`` -- its registered name -- or the unknown-command
    answer when no command is bound to it there. Whether the role may call it is the one command
    admission's (``invoke_tracked_function``), which answers a command it may not use the same."""
    from provisa.core.command_bindings import bound

    if role_id is None:
        raise unknown_command(name)
    pools = [
        *(getattr(state, "tracked_functions", None) or {}).values(),
        *(getattr(state, "tracked_webhooks", None) or {}).values(),
    ]
    command = bound(pools, language).get(name)
    if command is None:
        raise unknown_command(name)
    return command["name"]


def list_visible_commands(state, role_id: str | None, language: str) -> list[dict]:
    """Every registered command visible to ``role_id``, as ordered metadata dicts (REQ-1156).

    The one discovery path every surface (MCP, Arrow Flight, gRPC, Cypher/Bolt) projects, so a
    command registered once is listable on all of them — not only invocable. ``visible_to``
    filtering matches the REST/OpenAPI surface exactly (openapi_spec.py): an empty ``visible_to``
    assigns the command to no role (REQ-2154). Each entry carries the two orthogonal dimensions the req names:
    ``kind`` (query vs mutation) and ``set_returning`` (``return_schema`` or ``returns =
    "schema.table"`` -> table-valued). Aliased duplicates (the domain-prefixed keys added in
    app_loaders) collapse to one entry per command name.

    ``role_id`` None means the broadest, role-agnostic catalog view (every command), matching the
    Flight table catalog; a concrete role filters by ``visible_to`` (empty ``visible_to`` = no
    role), matching the REST/OpenAPI surface.
    """
    from provisa.compiler.operation_function import offers_sql_form
    from provisa.core.command_bindings import binding_name
    from provisa.core.void_command import is_void

    out: list[dict] = []
    seen: set[str] = set()
    # Functions AND webhooks are both governed commands (REQ-872): a webhook is a scalar-argument
    # HTTP mutation. Both project into the one catalog every surface reads, so a webhook is
    # discoverable (and invocable) on SQL/Cypher/gRPC/REST/MCP, not only as a GraphQL mutation.
    for fn in [
        *(getattr(state, "tracked_functions", {}) or {}).values(),
        *(getattr(state, "tracked_webhooks", {}) or {}).values(),
    ]:
        name = fn.get("name")
        if not name or name in seen:
            continue
        if role_id is None:
            if is_agent(fn):  # REQ-2478: it is offered to a person, and no role names none
                continue
        elif not command_reachable(fn, require_role(state.roles, role_id)) or withheld(
            state, role_id, fn
        ):
            continue
        seen.add(name)
        # REQ-2168: listed by its command binding in the surface's language; one excluded from
        # the language is not listed there.
        called = binding_name(fn, language)
        # REQ-1986, ONE FIELD: a read with its table on is no SQL function; SQL lists its table.
        if called is None or not offers_sql_form(fn, language):
            continue
        out.append(
            {
                "name": called,
                "command": name,
                "domain": fn.get("domain_id", "") or "",
                "kind": fn.get("kind", "mutation"),
                "set_returning": bool(
                    fn.get("return_schema") or fn.get("returns") or fn.get("inline_return_type")
                ),
                # REQ-2001: a VOID command declares no outputs; a call answers no columns.
                "void": is_void(fn),
                "arguments": [
                    {
                        "name": a.get("name"),
                        "type": a.get("type", "String"),
                        # REQ-2168: an argument that declares a default may be left out.
                        **({"default": a["default"]} if "default" in a else {}),
                    }
                    for a in (fn.get("arguments") or [])
                    if a.get("name")
                ],
                "description": fn.get("description", "") or "",
                # REQ-2478: what it is, and what its author declared of it.
                "type": AGENT if is_agent(fn) else "function",
                "hints": declared_hints(fn),
            }
        )
    return sorted(out, key=lambda c: (c["domain"], c["name"]))


def _admitted(name: str, state, role_id: str | None) -> dict:
    command = (getattr(state, "tracked_functions", None) or {}).get(name) or (
        getattr(state, "tracked_webhooks", None) or {}
    ).get(name)
    if command is None:
        raise unknown_command(name)
    admit_command(command, state, role_id, name)
    return command


def _signature(name: str, declared: list[dict]) -> str:
    import json

    args = ", ".join(
        f"{a['name']}"
        + (f" = {json.dumps(a['default'], default=str)}" if "default" in a else "")
        + f" :: {str(a.get('type', 'String')).upper()}"
        for a in declared
    )
    return f"{name}({args})"


def bind_named_args(name: str, given: dict, state, role_id: str | None) -> dict:
    """Named argument values (GraphQL, gRPC) in ``name``'s declared order — the order a
    positional call binds them. Admitted first (nothing told of a command the caller may not
    use); then an argument not given, or one the command does not declare, is refused by name."""
    command = _admitted(name, state, role_id)
    declared = [a for a in command.get("arguments") or [] if a.get("name")]
    names = [a["name"] for a in declared]
    signature = _signature(name, declared)
    unknown = [k for k in given if k not in names]
    if unknown:
        raise ApiError(
            400,
            "functions.argument_not_declared",
            f"{signature}: argument {unknown[0]!r} is not one it declares",
            signature=signature,
            argument=unknown[0],
        )
    # REQ-2168: an argument left out takes its default; one that declares none is required.
    optional = {a["name"] for a in declared if "default" in a}
    missing = [n for n in names if n not in given and n not in optional]
    if missing:
        raise ApiError(
            400,
            "functions.argument_missing",
            f"{signature}: argument {missing[0]!r} was not given",
            signature=signature,
            argument=missing[0],
        )
    return {n: given[n] if n in given else _default_of(declared, n) for n in names}


def _default_of(declared: list[dict], name: str):
    return next(a["default"] for a in declared if a["name"] == name)


def bind_command_args(name: str, values: list | dict, state, role_id: str | None) -> dict:
    """Positional argument ``values`` bound to ``name``'s declared arguments, for a surface that
    passes them by position (Cypher CALL). The command is admitted first, so a caller learns
    nothing of a command it may not use; then a count that does not match its signature is
    refused, naming the command and the signature.

    ``values`` may instead be a Cypher ``CALL name``'s parameters (``ImplicitArguments``,
    REQ-2001): each declared argument is then bound from the parameter of its name."""
    from provisa.cypher.command_call import ImplicitArguments

    command = _admitted(name, state, role_id)
    declared = [a for a in command.get("arguments") or [] if a.get("name")]
    if isinstance(values, ImplicitArguments):
        return _of_declared_types(name, declared, _bind_implicit(name, declared, values))
    # REQ-2168: the trailing arguments that declare a default may be left out.
    required = len(declared)
    while required and "default" in declared[required - 1]:
        required -= 1
    if not required <= len(values) <= len(declared):
        takes = (
            f"{len(declared)}" if required == len(declared) else f"{required} to {len(declared)}"
        )
        raise ApiError(
            400,
            "functions.argument_count",
            f"{_signature(name, declared)} takes {takes} argument(s); {len(values)} given",
            signature=_signature(name, declared),
            count=len(declared),
            given=len(values),
        )
    return _of_declared_types(
        name,
        declared,
        {a["name"]: values[i] if i < len(values) else a["default"] for i, a in enumerate(declared)},
    )


#: The IR types (core/ir_types) whose values a Cypher call passes as one JSON kind, and the
#: Python kinds each takes: a whole number for an integer, any number for a floating or exact
#: number (openCypher: an INTEGER is assignable to a FLOAT or NUMBER), true or false for a
#: boolean. A value of another type (a date, a JSON document) is written in the kinds it is
#: read from, so it is not checked here.
_ARGUMENT_KINDS: dict[str, tuple[type, ...]] = {
    **dict.fromkeys(("smallint", "integer", "bigint"), (int,)),
    **dict.fromkeys(("float", "double", "numeric"), (int, float)),
    "boolean": (bool,),
}


def _of_declared_types(name: str, declared: list[dict], bound: dict) -> dict:
    """``bound``, each value of its argument's declared type or null; one that is not (a boolean
    for an INTEGER) is refused naming the argument and the signature (openCypher
    InvalidArgumentType)."""
    from provisa.core.ir_types import to_ir

    for arg in declared:
        value = bound[arg["name"]]
        ir = to_ir(str(arg.get("type") or ""))
        if isinstance(value, UnknownLiteral):
            bound[arg["name"]] = _read_quoted(name, declared, arg["name"], ir, value)
            continue
        kinds = _ARGUMENT_KINDS.get(ir)
        if value is None or kinds is None:
            continue
        if isinstance(value, bool) != (bool in kinds) or not isinstance(value, kinds):
            signature = _signature(name, declared)
            raise ApiError(
                400,
                "functions.argument_type",
                f"{signature}: argument {arg['name']!r} is {ir}; {value!r} is not",
                signature=signature,
                argument=arg["name"],
            )
    return bound


class ArgumentInputRefused(ApiError):
    """A quoted literal its parameter's type does not read: PostgreSQL's own error and SQLSTATE
    (``sqlstate``, which pgwire reports it with), naming the argument and the signature."""

    def __init__(self, signature: str, argument: str, refused: PostgresError) -> None:
        super().__init__(
            400,
            "functions.argument_input",
            str(refused),
            signature=signature,
            argument=argument,
            sqlstate=refused.sqlstate,
        )
        self.sqlstate = refused.sqlstate


def _read_quoted(name: str, declared: list[dict], argument: str, ir: str, value: UnknownLiteral):
    """A quoted SQL literal read as its parameter's declared type, as PostgreSQL reads a literal of
    type unknown (argument_literals); one that type does not read is refused with its error."""
    try:
        return read_literal(ir, value)
    except PostgresError as refused:
        raise ArgumentInputRefused(_signature(name, declared), argument, refused) from refused


def _bind_implicit(name: str, declared: list[dict], params: dict) -> dict:
    """Each declared argument from the parameter of the same name; one the request does not
    carry is refused naming it, or takes its default where it declares one (REQ-2168)."""
    missing = [a["name"] for a in declared if a["name"] not in params and "default" not in a]
    if missing:
        signature = _signature(name, declared)
        raise ApiError(
            400,
            "functions.argument_missing",
            f"{signature}: called without parentheses, its argument {missing[0]!r} is bound from "
            f"the parameter ${missing[0]}, which was not supplied",
            signature=signature,
            argument=missing[0],
        )
    return {a["name"]: params[a["name"]] if a["name"] in params else a["default"] for a in declared}


async def run_cypher_call(call, state, role_id: str | None) -> tuple[list[str], list[dict]]:
    """A standalone Cypher ``CALL`` (cypher/command_call.CommandCall), the same for Bolt and
    Cypher over HTTP (REQ-872, REQ-1156): the command its Cypher binding names (REQ-2168),
    admitted, a YIELD of a VOID one refused naming VOID (REQ-2001), its arguments bound, run,
    and its rows shaped by the call's YIELD and RETURN. A refusal of the call as written is a
    ``CommandCallRefused``."""
    from provisa.core.builtin_commands import path_outputs
    from provisa.core.void_command import is_void
    from provisa.cypher.command_call import check_yields, project

    name = command_named(state, role_id, "cypher", call.name)
    check_yields(call, is_void(_admitted(name, state, role_id)))
    args = bind_command_args(name, call.values, state, role_id)
    rows = await invoke_tracked_function(name, args, state, role_id)
    cols, shaped = project(call, rows)
    if path_outputs(call.name):
        # REQ-2448: a path's nodes and relationships by their numbers, as a statement's are.
        from provisa.compiler import temp_tables
        from provisa.ephemeral import seam
        from provisa.graph_analytics.projection import caller_graph

        assert role_id is not None  # the command was admitted for it
        graph = caller_graph(state, role_id)
        shaped = await seam.identified(shaped, state, temp_tables.current(), graph)
    return cols, shaped


async def invoke_tracked_function(
    name: str, args: dict, state, role_id: str | None, *, capped: bool = True
) -> list[dict]:
    """The one path every surface routes through to invoke a registered function.

    Every surface (GraphQL, SQL, pgwire, Cypher, Bolt, gRPC, MCP, REST): the one command
    admission (:func:`admit_command`), approval where declared, the call recorded, then dispatch
    by implementation kind (REQ-885) with a mandatory invocation trace (REQ-886); the after-write
    step when it declares ``writes_table``; the returned rows as the role may see them. ``args``
    is an ordered dict of argument values. ``capped``: as :func:`govern_action_rows` reads it.
    """
    rows, _enforcement = await invoke_command(name, args, state, role_id, capped=capped)
    return rows


async def invoke_command(
    name: str, args: dict, state, role_id: str | None, *, capped: bool = True
) -> tuple[list[dict], ActionEnforcement | None]:
    """:func:`invoke_tracked_function`, also answering what governance applied to the rows
    (``None`` when the command declares no column contract). The admin test call reports it."""
    fn = state.tracked_functions.get(name)
    if fn:
        args = await _approved(name, fn, args, state, role_id)
        assert role_id is not None
        if fn.get("impl_kind") == "statement":
            async with metered(name, state):  # REQ-2478
                with as_itself():
                    rows = await _run_recorded(fn, args, state, role_id)  # REQ-2001
            return await _answered(rows, fn, role_id, state, capped=capped)
        async with metered(name, state):  # REQ-2478
            with _recorded_call(name, args, state, role_id), as_itself():
                rows = await dispatch_function(fn, args, state, role_id)
        # A statement command's write passed the pipeline's own write terminal, which already
        # did what follows a write to its table (REQ-2001).
        if fn.get("writes_table") and fn.get("impl_kind") != "statement":
            await _table_was_written(fn, state)
        return await _answered(rows, fn, role_id, state, capped=capped)
    # A webhook is a governed command too (REQ-872): every surface routes here, so a webhook is
    # invocable beyond GraphQL. Kept a distinct path because a webhook is a scalar-argument HTTP
    # POST — the function dispatcher rejects scalar-only external calls (they can't batch).
    webhook = (getattr(state, "tracked_webhooks", None) or {}).get(name)
    if webhook is not None:
        async with metered(name, state):  # REQ-2478
            return await _invoke_webhook(
                name, _with_defaults(webhook, args), state, role_id, capped=capped
            )
    reason = state.undefined_commands.get(name)
    if reason is not None:
        # REQ-1942: a command of a source bound to a synthetic store is not defined in a Test (synthetic)
        # environment; the call is refused saying why, on every surface.
        raise ApiError(409, "functions.not_defined_synthetic", reason, name=name)
    raise unknown_command(name)


async def _approved(name: str, fn: dict, args: dict, state, role_id: str | None) -> dict:
    """A call of command ``fn`` admitted for ``role_id``, and approved where it needs approval: its
    arguments, an omitted one taking its default (REQ-2168)."""
    role = admit_command(fn, state, role_id, name)
    args = _with_defaults(fn, args)
    if fn.get("requires_approval"):
        await _require_approval(fn, args, state, role_id, role)
    return args


async def admitted_call(
    name: str, given: dict, state, role_id: str
) -> tuple[dict, dict, Callable[[int, int], None]]:
    """A call of the built-in command ``name`` that its own surface runs part by part (REQ-2282, a
    search streamed by source): admitted, its named arguments bound and read as their declared
    types and approved as :func:`invoke_command` does, and not run; at Guaranteed (REQ-2410) the
    record that it started is committed. The command, its arguments, and what records the call once
    it has ended, however it ended: called with its status and the rows it answered. Each part's
    rows pass :func:`answered_rows`."""
    from provisa.audit.pipeline import build_audit_record, complete_audit_record

    bound = bind_named_args(name, given, state, role_id)
    fn = state.tracked_functions[name]
    declared = [a for a in fn.get("arguments") or [] if a.get("name")]
    bound = _of_declared_types(name, declared, bound)
    args = await _approved(name, fn, bound, state, role_id)
    pending = _open_call(name, args, state, role_id)
    # Built here, in the caller's context, which may be gone when its stream ends.
    record = build_audit_record(pending, 200, state, route="command")

    def ended(status_code: int, rows: int) -> None:
        if pending is not None and record is not None:
            complete_audit_record(record, pending.started, status_code, rows)

    return fn, args, ended


async def answered_rows(rows: list[dict], fn: dict, role_id: str, state) -> list[dict]:
    """``rows`` of a call :func:`admitted_call` opened, as the role may see them."""
    governed, _enforcement = await _answered(rows, fn, role_id, state)
    return governed


async def _answered(
    rows: list[dict], fn: dict, role_id: str, state, *, capped: bool = True
) -> tuple[list[dict], ActionEnforcement | None]:
    """What a call answers: a VOID command (REQ-2001), having run, an empty result with no
    columns, whatever its implementation gave back; any other, its rows as the role may see them."""
    from provisa.core.void_command import is_void

    if is_void(fn):
        return [], None
    return await govern_action_rows(rows, fn, role_id, state, capped=capped)


def _with_defaults(command: dict, args: dict) -> dict:
    """``args`` by name, an omitted argument taking its default (REQ-2168); one a call cannot
    bind is refused naming it."""
    from provisa.core.argument_defaults import ArgumentDefaultRefused, with_defaults

    try:
        return with_defaults(command, args)
    except ArgumentDefaultRefused as exc:
        raise ApiError(400, "functions.argument_refused", str(exc), reason=str(exc)) from exc


def _webhook_body(wh: dict, args: dict) -> dict:
    """Map args to the webhook's declared argument names → the JSON request body.

    The SQL surfaces pass positional args (``a0``, ``a1`` …); the GraphQL path passes them keyed by
    name. Bind positional args to the declared names so the body is correct on every surface.
    """
    declared = [a["name"] for a in wh.get("arguments") or [] if a.get("name")]
    keys = list(args)
    if declared and keys and all(k == f"a{i}" for i, k in enumerate(keys)):
        return {declared[i]: v for i, v in enumerate(args.values()) if i < len(declared)}
    return dict(args)


async def invoke_tracked_webhook(
    name: str, args: dict, state, role_id: str | None, *, capped: bool = True
) -> list[dict]:
    """Invoke a registered webhook (a governed HTTP-POST mutation) — the one shared webhook path.

    The same admission and record as a function, then POSTs the argument body to the webhook's
    URL and normalizes the response to a list of row dicts; the rows as the role may see them.
    """
    rows, _enforcement = await _invoke_webhook(name, args, state, role_id, capped=capped)
    return rows


async def _invoke_webhook(
    name: str, args: dict, state, role_id: str | None, *, capped: bool = True
) -> tuple[list[dict], ActionEnforcement | None]:
    wh = (getattr(state, "tracked_webhooks", None) or {}).get(name)
    if not wh:
        raise unknown_command(name)
    role = admit_command(wh, state, role_id, name)
    assert role_id is not None
    if wh.get("requires_approval"):
        # REQ-209: approved before the webhook is called, exactly as a command is (REQ-1924).
        await _require_approval(wh, args, state, role_id, role)
    timeout = wh["timeout_ms"] / 1000
    with _recorded_call(name, args, state, role_id):
        # REQ-2006: a held org's webhook reaches public destinations only, each hop checked.
        async with httpx.AsyncClient(
            timeout=timeout, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            # The URL is kept as written; an environment or secret reference in it is resolved here.
            url = resolve_secrets(wh["url"])
            resp = await client.request(wh["method"].upper(), url, json=_webhook_body(wh, args))
        if not resp.is_success:
            # The status alone: httpx's own text of it, and the answer, may hold the URL's secret.
            answered = f"its webhook answered HTTP {resp.status_code}"
            raise ApiError(
                502,
                "functions.statement_failed",
                f"Command {name!r} failed: {answered}",
                name=name,
                error=answered,
            )
    body = resp.json()
    rows = body if isinstance(body, list) else [body]
    return await govern_action_rows(rows, wh, role_id, state, capped=capped)


async def _table_was_written(fn: dict, state) -> None:
    """REQ-1924, REQ-871: the command wrote the table it was registered as writing; what follows
    any write to that table follows this one."""
    from provisa.api.data.table_written import after_table_written
    from provisa.executor.source_operation import written_table

    table = written_table(state, fn["source_id"], fn["writes_table"])
    if table is None:
        raise ApiError(
            500,
            "functions.written_table_missing",
            f"command {fn['name']!r} writes {fn['writes_table']!r}, which is not registered",
            name=fn["name"],
            table=fn["writes_table"],
        )
    await after_table_written(
        state,
        table_id=table["id"],
        table_name=table["table_name"],
        source_id=fn["source_id"],
    )


async def _require_approval(fn: dict, args: dict, state, role_id: str | None, role) -> None:
    """REQ-1924: a command that needs approval runs only when the deployment's approval hook
    (REQ-203) approves the call -- who calls it, as which role, with what arguments. A
    deployment with no hook cannot approve one, so the call is refused."""
    from provisa.audit.context import asking_user
    from provisa.auth.approval_hook import ApprovalRequest
    from provisa.core.request_context import session_vars_for

    hook = getattr(state, "approval_hook", None)
    if hook is None:
        raise ApiError(
            403,
            "functions.approval_unavailable",
            f"command {fn['name']!r} needs approval and no approval hook is configured",
            name=fn["name"],
        )
    verdict = await hook.evaluate(
        ApprovalRequest(
            user=asking_user(),
            roles=[role_id] if role_id else [],
            tables=[],
            columns=[],
            operation="command",
            session_vars=session_vars_for(role),
            command=fn["name"],
            arguments=args,
        )
    )
    reason = None if verdict.approved else str(verdict.reason)
    if verdict.approved and verdict.additional_filter is not None:
        reason = "its filter cannot be applied to a command, which reads no table"
    if reason is not None:
        raise ApiError(
            403,
            "functions.approval_denied",
            f"Approval denied for {fn['name']!r}: {reason}",
            name=fn["name"],
            reason=reason,
        )
