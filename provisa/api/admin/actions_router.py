# Copyright (c) 2026 Kenneth Stott
# Canary: a1b2c3d4-e5f6-7890-abcd-ef1234567890
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin REST endpoints for tracked DB functions and webhooks (REQ-205-211)."""

# Requirements: REQ-004, REQ-062, REQ-205, REQ-206, REQ-207, REQ-208, REQ-209, REQ-210, REQ-211, REQ-245, REQ-253, REQ-304, REQ-305, REQ-306, REQ-434

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from provisa.api.errors import ApiError
from provisa.core import freshness_contract
from provisa.core.freshness_contract import FreshnessContract
from provisa.core.host_code import refuse_host_code
from provisa.core.command_hints import (
    CommandHints,
    as_admin_reads,
    known_as_admin_reads,
    usages,
)
from provisa.core.schema_org import agents, tracked_functions, tracked_webhooks
from provisa.security import sandbox_egress  # REQ-2006
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.engine_error_names import client_text

if TYPE_CHECKING:
    from provisa.api.admin.types import TableInput
    from provisa.core.models import CommandBinding, Function
    from provisa.core.repositories.command_template import TemplateColumnNotReturned
    from provisa.executor.source_operation import Operation

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/actions", tags=["admin", "actions"])


def _args_to_ui(raw: list[dict] | None) -> list[dict]:
    """Project stored function arguments to the UI shape (REQ-885: argKind; REQ-1159: dataset columns)."""
    out = []
    for a in raw or []:
        arg = {"name": a["name"], "type": a["type"], "argKind": a.get("arg_kind", "column_value")}
        if a.get("columns"):  # REQ-1159: per-dataset input column contract
            arg["columns"] = a["columns"]
        if "default" in a:  # REQ-2168: left out of a call, the argument takes it
            arg["default"] = a["default"]
        out.append(arg)
    return out


def _args_from_ui(raw: list[dict]) -> list[dict]:
    """Normalize UI arguments to the model shape (argKind → arg_kind), for persistence."""
    out = []
    for a in raw:
        norm = {
            "name": a["name"],
            "type": a["type"],
            "arg_kind": a.get("argKind") or a.get("arg_kind") or "column_value",
        }
        cols = a.get("columns")  # REQ-1159: per-dataset input column contract [{name,type}]
        if cols:
            norm["columns"] = cols
        if "default" in a:  # REQ-2168
            norm["default"] = a["default"]
        out.append(norm)
    return out


def _contract_read(row: dict) -> dict | None:  # REQ-858
    """The freshness contract a command declares, as the admin API writes it."""
    contract = freshness_contract.of(row)
    return None if contract is None else contract.model_dump(by_alias=True)


def _row_to_function(row: dict) -> dict:
    return {
        "name": row["name"],
        "sourceId": row["source_id"],
        "schemaName": row["schema_name"],
        "functionName": row["function_name"],
        "returns": row["returns"],
        "arguments": _args_to_ui(row["arguments"]),
        "visibleTo": list(row["visible_to"] or []),
        "domainId": row["domain_id"],
        "description": row.get("description"),
        "kind": row.get("kind", "mutation"),
        # REQ-1634: the products the command is a member of, read-only here: set on the product.
        "productIds": list(row.get("product_ids") or []),
        "returnSchema": row.get("return_schema"),
        "outputColumns": row.get("output_columns"),  # REQ-1159: IR-typed output dataset contract
        # REQ-885: implementation kind + swappable binding, decoupled from addressing.
        "implKind": row.get("impl_kind", "source_procedure"),
        "binding": row.get("binding") or {},
        "materialize": bool(row.get("materialize", False)),
        "requiresApproval": bool(row.get("requires_approval", False)),  # REQ-1924
        "writesTable": row.get("writes_table"),  # REQ-1924, REQ-871
        "languageBindings": row.get("language_bindings") or {},  # REQ-2168
        "sourceType": row.get("source_type"),  # REQ-1986
        "exposedAsTable": row.get("exposed_as_table"),  # REQ-1986
        "hints": as_admin_reads(row),  # REQ-2478
        "freshnessContract": _contract_read(row),  # REQ-858
    }


def _row_to_webhook(row: dict) -> dict:
    return {
        "name": row["name"],
        "url": row["url"],
        "method": row["method"],
        "timeoutMs": row["timeout_ms"],
        "returns": row.get("returns"),
        "inlineReturnType": row["inline_return_type"] or [],
        "arguments": row["arguments"] or [],
        "visibleTo": list(row["visible_to"] or []),
        "domainId": row["domain_id"],
        "description": row.get("description"),
        "kind": row.get("kind", "mutation"),
        "requiresApproval": bool(row["requires_approval"]),  # REQ-209, REQ-1924
        "hints": as_admin_reads(row),  # REQ-2478
        "freshnessContract": _contract_read(row),  # REQ-858
    }


@router.get("")
async def list_actions(request: Request):  # REQ-205, REQ-209
    """Return all tracked functions and webhooks."""
    require_capability_request(request, "table_registration")
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    from provisa.core.repositories import creation_request as cr_repo

    async with state.model_db.acquire() as conn:
        fn_result = await conn.execute_core(
            select(tracked_functions).order_by(tracked_functions.c.name)
        )
        fn_rows = fn_result.fetchall()
        from provisa.core.repositories import data_product as data_product_repo

        memberships = await data_product_repo.command_memberships(conn)  # REQ-1634
        wh_result = await conn.execute_core(
            select(tracked_webhooks).order_by(tracked_webhooks.c.name)
        )
        wh_rows = wh_result.fetchall()

        # REQ-209: a webhook reaches GraphQL only once its latest creation_request is 'executed'.
        # Surface that gate to the Commands page so a registered-but-unapproved webhook is not
        # mistaken for live (the schema loader applies the same gate in app_loaders).
        webhooks = []
        for r in wh_rows:
            wh = _row_to_webhook(dict(r._mapping))
            wh["approved"] = await cr_repo.latest_status(conn, "webhook", wh["name"]) == "executed"
            webhooks.append(wh)

    from provisa.core import builtin_commands

    usage = await usages(state.model_db)  # REQ-2478
    # REQ-1008 (amended 2026-12-02): the system commands Provisa ships, listed first and marked
    # system; their definitions are Provisa's and are not edited here. Each is granted as the
    # org's override row says, else as shipped (defaultVisibleTo); the override row is no command.
    rows = [dict(r._mapping) for r in fn_rows]
    grants = builtin_commands.grants_of(rows)
    shipped = {f["name"]: f["visible_to"] for f in builtin_commands.declared()}
    functions = [
        {
            **_row_to_function({**f, "product_ids": memberships.get(f["name"], [])}),
            "system": True,
            "defaultVisibleTo": list(shipped[f["name"]]),
            "grantOverridden": f["name"] in grants,
        }
        for f in builtin_commands.effective(grants)
    ] + [
        _row_to_function({**r, "product_ids": memberships.get(r["name"], [])})
        for r in rows
        if r["impl_kind"] != builtin_commands.SYSTEM_GRANT
    ]
    # REQ-2001: a statement command's contract as this build derived it from its statement.
    served = getattr(state, "tracked_functions", None) or {}
    for fn in functions:
        if fn["implKind"] == "statement" and fn["name"] in served:
            fn["contract"] = served[fn["name"]]["contract"]
    for command in (*functions, *webhooks):
        command["known"] = known_as_admin_reads(command["name"], False, usage)
    return {"functions": functions, "webhooks": webhooks}


class FunctionInput(BaseModel):  # REQ-205, REQ-206, REQ-304, REQ-305, REQ-306
    @model_validator(mode="before")
    @classmethod
    def _no_product(cls, data: Any) -> Any:  # REQ-1634
        """A command's products are set on each product (setDataProductMembers), never here: a
        body naming one is refused by name rather than having it dropped."""
        if isinstance(data, dict) and ("productId" in data or "productIds" in data):
            raise ValueError(
                "a command's data products are set on the product (setDataProductMembers), not "
                "on the command"
            )
        return data

    name: str
    sourceId: str = ""
    schemaName: str = "public"
    functionName: str = ""
    returns: str = ""
    arguments: list[dict] = []
    visibleTo: list[str] = []
    domainId: str = ""
    description: str | None = None
    kind: str = "mutation"
    returnSchema: dict | None = None
    # REQ-1159: canonical IR-typed output dataset contract [{name,type}]; returnSchema is its projection.
    outputColumns: list[dict] | None = None
    # REQ-885: implementation-kind dimension + swappable binding + identity model.
    implKind: str = "source_procedure"
    binding: dict = {}
    materialize: bool = False
    requiresApproval: bool = False  # REQ-1924
    writesTable: str | None = None  # REQ-1924, REQ-871: "schema.table" of the table it writes
    # REQ-2168: the command's name per language {language: {name?, exclude?}}.
    languageBindings: dict[str, dict] = {}
    # REQ-1986: the type of the rows a source operation returns as the source's schema names it;
    # set from the operation the source offers, never from what the form sent.
    sourceType: str | None = None
    # REQ-1986: whether a source operation that reads rows is also exposed as a parameterized
    # table derived from it. Left out, it keeps its stored value; at registration it takes the
    # default (on unless a plain list of the same type exists).
    exposedAsTable: bool | None = None
    hints: CommandHints = Field(default_factory=CommandHints)  # REQ-2478
    freshnessContract: FreshnessContract | None = None  # REQ-858


class WebhookInput(BaseModel):  # REQ-209, REQ-210, REQ-211
    name: str
    url: str = ""
    method: str = "POST"
    timeoutMs: int = 5000
    returns: str | None = None
    inlineReturnType: list[dict] = []
    arguments: list[dict] = []
    visibleTo: list[str] = []
    domainId: str = ""
    description: str | None = None
    kind: str = "mutation"
    requiresApproval: bool = False  # REQ-209, REQ-1924: each call approved before it is made
    hints: CommandHints = Field(default_factory=CommandHints)  # REQ-2478
    freshnessContract: FreshnessContract | None = None  # REQ-858


async def _as_source_operation(body: FunctionInput) -> "Operation | None":
    """REQ-1924: a command registered on a remote source is one of the operations the source
    offers as commands -- its write operations, and an OpenAPI source's GETs that answer with
    no row schema, which read -- called as it is. What it is follows from the operation the source offers -- its
    kind, the schema it is registered under, its arguments, each passed through as a JSON value
    -- and not from what the form sent. An operation the source does not offer is refused."""
    from provisa.api.app import state
    from provisa.executor.source_operation import (
        BINARY_ANSWER,
        OPERATION_SCHEMA,
        offered_operation,
    )
    from provisa.executor.snowflake_objects import SNOWFLAKE, names_operation
    from provisa.executor.spark_objects import CALL, SPARK

    source_type = (getattr(state, "source_types", None) or {}).get(body.sourceId, "")
    if source_type == SNOWFLAKE and names_operation(body.functionName):
        # REQ-2230: registered under the schema its object is in; a routine is not an operation.
        schema_name = body.schemaName
    elif source_type == SPARK:
        # REQ-2275: everything a Spark source offers as a command is an operation, registered
        # under the schema its object is in.
        schema_name = body.schemaName
    elif source_type in OPERATION_SCHEMA:
        schema_name = OPERATION_SCHEMA[source_type]
    else:
        return None
    if source_type == "openapi":
        from provisa.api.admin.schema_helpers import _ensure_openapi_spec

        await _ensure_openapi_spec(body.sourceId)
    operation = await offered_operation(state, body.sourceId, body.functionName, schema_name)
    body.implKind = "source_operation"
    body.kind = "query" if operation.reads else "mutation"
    body.schemaName = schema_name
    body.returns = ""
    body.binding = {}
    body.materialize = False
    body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
    # Its answer follows from the operation too: the form's empty output columns would declare
    # it VOID (REQ-2001), which no source operation is.
    body.outputColumns = None
    body.returnSchema = None
    body.sourceType = None
    if operation.table is not None:
        # REQ-1986: an operation that reads rows and requires a parameter is a function returning
        # rows, its arguments typed as the source types them. Which table it returns follows from
        # its table attribute (:func:`_settle_table`).
        body.arguments = [
            {"name": a, "type": t}
            for a, t in zip(operation.arguments, operation.argument_types, strict=True)
        ]
        body.sourceType = operation.returns_type
    if operation.declared:
        body.arguments = [dict(a) for a in operation.declared]  # REQ-2275: the source types them
    if source_type == SPARK and not operation.name.startswith(f"{CALL}."):
        # REQ-2275: what runs on a table writes that table, and a run follows it
        # (spark_objects.run); declared again here, the step after a write would run twice.
        body.writesTable = None
    if operation.binary:
        body.outputColumns = [dict(c) for c in BINARY_ANSWER]
    if source_type == "dbt":  # REQ-2228: it runs wherever dbt already runs
        from provisa.dbt.store import command_target

        body.implKind, body.binding = await command_target(
            state.model_db, body.sourceId, body.functionName
        )
    return operation


async def _settle_table(
    request: Request,
    body: FunctionInput,
    operation: "Operation | None",
    stored: dict | None,
    sent: "TableInput | None" = None,
) -> int | None:
    """REQ-1986: the table attribute of a source operation that reads rows, and what it returns.
    ``stored`` is the function's row before this save (None at registration). On, it returns its
    derived table; off, the rows of the source's plain list of the same type. The attribute
    left out keeps its stored value, or at registration takes the default. Turned off, it is
    refused while anything refers to the derived table; else the id of the table to remove once
    the function is saved. ``sent`` is the Register Table form the function is registered from,
    whose table and column aliases and descriptions its derived table carries."""
    from provisa.api.admin import _function_table as ft
    from provisa.api.app import state

    if operation is None or operation.table is None:
        body.exposedAsTable = None
        return None
    was = None if stored is None else stored.get("exposed_as_table")
    if body.exposedAsTable is None:
        body.exposedAsTable = (
            was
            if was is not None
            else await ft.default_exposed(state, body.sourceId, operation.returns_type)
        )
    if body.exposedAsTable:
        body.returns = await ft.derive_table(request, body.sourceId, body.domainId, operation, sent)
        return None
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        returns = await ft.plain_list_returned(conn, state, body.sourceId, operation)
        hidden = (
            await ft.refuse_hiding(request, conn, body.name, stored["returns"])
            if was and stored is not None
            else None
        )
    body.returns = returns
    return hidden


def _refuse_second_name(body: FunctionInput, operation: "Operation | None") -> None:
    """REQ-1986 (ONE FIELD, BASE OBJECTS): a source operation's read has one name, its table's
    or, returning a base type, the source's name for the operation; the two are one name. A
    command registering it under another is refused, naming the one it has."""
    from provisa.api.admin._function_table import is_operation_name

    if operation is None or operation.table is None or is_operation_name(body.name, operation):
        return
    raise ApiError(
        422,
        "functions.read_named_by_operation",
        f"Operation {operation.name!r} of source {body.sourceId!r} is a read named by the "
        f"source; it is registered as {operation.name!r}, not {body.name!r}",
        name=body.name,
        operation=operation.name,
    )


def _source_type_of(body: FunctionInput) -> str | None:  # REQ-1986
    """The returned rows' source type: a source operation's, as :func:`_as_source_operation`
    read it from the source; no other command has one."""
    return body.sourceType if body.implKind == "source_operation" else None


def _with_sent_governance(declared: list[dict], sent: list[dict] | None) -> list[dict]:
    """REQ-2226, REQ-1159: a code function's declared output columns, each carrying the governance
    the save sent for the column of its name (the Columns tab's grant list, masks, alias and
    description). A column the declaration no longer has drops out with its governance; a renamed
    one is a new column and has none. The name and type are the declaration's."""
    from provisa.core.models import DatasetColumn

    governance = set(DatasetColumn.model_fields) - {"name", "type"}
    by_name = {c["name"]: c for c in sent or []}
    return [
        {**{k: v for k, v in by_name.get(c["name"], {}).items() if k in governance}, **c}
        for c in declared
    ]


async def _as_code_command(body: FunctionInput) -> None:  # REQ-2226
    """A command registered on a code source that names one of its ``@command`` or ``@query``
    functions is that function. What it is follows from the declaration -- a @command a mutation
    and a @query a query, its arguments and its output columns -- and not from what the form
    sent. Any other function is left to :func:`_as_column_transform`, which refuses it by name."""
    from provisa.api.app import state
    from provisa.codesource.commands import CODE_COMMAND, SCHEMA, registration
    from provisa.codesource.source import CODE_SOURCE_TYPES

    source_type = (getattr(state, "source_types", None) or {}).get(body.sourceId, "")
    if source_type not in CODE_SOURCE_TYPES:
        return
    found = await registration(state, body.sourceId, body.functionName)
    if found is None:
        return
    body.kind, body.arguments, declared = found
    body.outputColumns = _with_sent_governance(declared, body.outputColumns)
    body.implKind = CODE_COMMAND
    body.schemaName = SCHEMA
    body.returns = ""
    body.binding = {}
    body.materialize = False
    body.writesTable = None


async def _as_column_transform(body: FunctionInput) -> None:  # REQ-2131
    """A command registered on a code source is one of its ``@columns`` functions, a batch column
    transform. What it is follows from the function's declaration -- its input columns as its
    arguments, its output columns as its output contract, a read -- and not from what the form
    sent. A function that is not one of the source's ``@columns`` functions is refused naming it."""
    from provisa.api.app import state
    from provisa.codesource.columns import (
        COLUMN_TRANSFORM,
        SCHEMA,
        ColumnTransformRefused,
        registration,
    )
    from provisa.codesource.source import CODE_SOURCE_TYPES

    source_type = (getattr(state, "source_types", None) or {}).get(body.sourceId, "")
    if source_type not in CODE_SOURCE_TYPES or body.implKind == "code_command":
        return
    try:
        arguments, outputs = await registration(state, body.sourceId, body.functionName)
    except ColumnTransformRefused as refused:
        raise ApiError(
            422,
            refused.code,
            str(refused),
            function=refused.params["function"],
            reason=refused.params["reason"],
        ) from refused
    body.implKind = COLUMN_TRANSFORM
    body.kind = "query"
    body.schemaName = SCHEMA
    body.returns = ""
    body.binding = {}
    body.materialize = False
    body.writesTable = None
    body.arguments = arguments
    body.outputColumns = _with_sent_governance(outputs, body.outputColumns)


def _as_statement(body: FunctionInput) -> None:  # REQ-2001
    """A statement command's kind and written table are what its statement declares: a kind or
    written table the caller sent that contradicts the statement is refused naming both."""
    if body.implKind != "statement":
        return
    from provisa.core.statement_declaration import StatementCommandRefused, check

    sent = body.model_fields_set
    try:
        found = check(
            body.name,
            body.binding,
            [a["name"] for a in body.arguments],
            body.kind if "kind" in sent else None,
            body.writesTable if "writesTable" in sent else None,
        )
    except StatementCommandRefused as exc:
        raise ApiError(
            422, "actions.statement_invalid", str(exc), name=body.name, reason=exc.reason
        ) from exc
    body.kind = found.kind
    body.writesTable = found.writes
    body.functionName = body.functionName or body.name


def _calls_the_stored_routine(body: FunctionInput, stored: dict) -> bool:  # REQ-205
    """Whether the save leaves the routine the stored command calls as it is: where it is, the
    argument names that tell one overload from another, and the binding, as read or left out."""
    from provisa.core.procedure import BINDING_KEY

    was, held = (stored["binding"] or {}).get(BINDING_KEY), body.binding.get(BINDING_KEY)
    return (
        (body.implKind, body.sourceId, body.schemaName, body.functionName)
        == tuple(stored[k] for k in ("impl_kind", "source_id", "schema_name", "function_name"))
        and {a["name"] for a in body.arguments} == {a["name"] for a in stored["arguments"]}
        and (held is None or held == was)
    )


def _take_procedure(
    body: FunctionInput, binding: dict, types: list[tuple[str, str]], *, keep_kind: bool
) -> None:
    """``body`` as the command of a procedure of ``binding``, whose arguments are of ``types``."""
    sent = {a["name"]: a for a in body.arguments}
    body.binding = binding
    body.arguments = [{**sent.get(name, {}), "name": name, "type": kind} for name, kind in types]
    if not keep_kind:
        body.kind = "mutation"


async def _as_stored_procedure(body: FunctionInput, stored: dict | None = None) -> None:  # REQ-205
    """A command naming a stored procedure of its source is one: a mutation whose arguments are the
    procedure's that take a value, and whose binding holds its parameters as the source's catalog
    lists them. A binding the caller wrote is never kept: its types are written into the call, and
    it could name any routine of the server's. A function of the source is left as it was sent.

    ``stored`` is the command an edit changes: one whose routine stays as it is keeps the stored
    shape, and its source is not asked. An edit's kind is kept as sent, for the save to refuse."""
    from provisa.api.admin.introspect import native_routines
    from provisa.api.app import state
    from provisa.core.procedure import BINDING_KEY, procedure_binding

    if body.implKind != "source_procedure":
        return
    keep_kind = stored is not None and "kind" in body.model_fields_set
    if stored is not None and _calls_the_stored_routine(body, stored):
        if BINDING_KEY in (stored["binding"] or {}):
            types = [(a["name"], a["type"]) for a in stored["arguments"]]
            _take_procedure(body, stored["binding"], types, keep_kind=keep_kind)
        return
    source_type = (getattr(state, "source_types", None) or {}).get(body.sourceId)
    routines = None
    if source_type is not None:
        routines = await native_routines(
            body.sourceId,
            source_type,
            body.schemaName,
            state.source_pools.now("registration reads a procedure's parameters"),
        )
    named = [r for r in routines or [] if r.routine_name == body.functionName]
    if not named:
        if BINDING_KEY in body.binding:
            raise ApiError(
                422,
                "actions.procedure_not_listed",
                f"command {body.name!r}: source {body.sourceId!r} lists no stored procedure "
                f"{body.schemaName}.{body.functionName} that a command may call",
                name=body.name,
                source=body.sourceId,
                function=body.functionName,
            )
        return
    if not any(r.procedure is not None for r in named):
        body.binding = {k: v for k, v in body.binding.items() if k != BINDING_KEY}
        return
    if len(named) > 1:
        sent = {a["name"] for a in body.arguments}
        named = [r for r in named if {a.name for a in r.arguments} == sent]
    if len(named) != 1:
        raise ApiError(
            422,
            "actions.procedure_ambiguous",
            f"command {body.name!r}: source {body.sourceId!r} has more than one routine named "
            f"{body.functionName!r}; give the argument names of the one it calls",
            name=body.name,
            function=body.functionName,
        )
    (found,) = named
    if found.procedure is None:
        body.binding = {k: v for k, v in body.binding.items() if k != BINDING_KEY}
        return
    types = [(a.name, a.type) for a in found.arguments]
    _take_procedure(body, procedure_binding(found.procedure), types, keep_kind=keep_kind)


def _check_native_sql(body: FunctionInput) -> None:  # REQ-1988
    """A source_query command holding native SQL is on a relational source that runs it, and its
    text, split in that source's dialect, names exactly its arguments. Refused naming what is
    wrong, on create and on update alike."""
    from provisa.api.app import state
    from provisa.core.native_sql import BINDING_KEY, NativeSqlRefused, check_on_source

    if body.implKind != "source_query" or BINDING_KEY not in body.binding:
        return
    source_type = (getattr(state, "source_types", None) or {}).get(body.sourceId)
    if source_type is None:
        raise ApiError(
            422,
            "actions.source_not_registered",
            f"command {body.name!r}: its source {body.sourceId!r} is not registered",
            name=body.name,
            source_id=body.sourceId,
        )
    try:
        check_on_source(
            body.name,
            body.sourceId,
            source_type,
            body.binding,
            [a["name"] for a in body.arguments],
        )
    except NativeSqlRefused as exc:
        raise ApiError(422, exc.code, str(exc), name=body.name, reason=exc.reason) from exc
    body.functionName = body.functionName or body.name


def _check_command_bindings(body: FunctionInput) -> None:  # REQ-2168
    """The command's bindings and, for a SQL expression function, its template, as they will be
    served: no binding another command or a built-in holds in its language (refused naming both),
    and the template written for every engine of the deployment (refused naming the engine)."""
    from provisa.api.app import state
    from provisa.core.builtin_commands import BuiltinRefused, check as check_builtin
    from provisa.core.command_bindings import CommandBindingRefused, check_declared, check_names
    from provisa.api.mcp.tool_groups import check_command_names
    from provisa.core.sql_expression import (
        SqlExpressionRefused,
        check_for_engines,
        deployment_dialects,
    )

    saved = {
        "name": body.name,
        "impl_kind": body.implKind,
        "language_bindings": body.languageBindings,
    }
    served = {
        c["name"]: c
        for pool in (state.tracked_functions, state.tracked_webhooks)
        for c in pool.values()
        if c["name"] != body.name
    }
    from pydantic import ValidationError

    from provisa.core.models import FunctionArgument

    try:
        # REQ-2168: each argument's default is a value of its type (the update path writes the
        # arguments as sent, so they are read through the model here).
        for a in _args_from_ui(body.arguments):
            FunctionArgument(**a)
    except ValidationError as exc:
        raise ApiError(
            422, "actions.argument_default_refused", str(exc.errors()[0]["msg"]), name=body.name
        ) from exc
    try:
        check_declared(body.name, body.languageBindings)
        check_names([*served.values(), saved])
        check_command_names([*served.values(), saved])  # REQ-2246
        if body.implKind == "builtin":
            check_builtin(body.name, body.binding)
        if body.implKind == "sql_expression":
            if body.kind != "query":
                raise SqlExpressionRefused(
                    f"function {body.name!r}: a sql_expression function is a query"
                )
            check_for_engines(
                body.name,
                body.binding,
                [a["name"] for a in body.arguments],
                deployment_dialects(state),
            )
    except (CommandBindingRefused, SqlExpressionRefused, BuiltinRefused) as exc:
        raise ApiError(422, "actions.command_binding_refused", str(exc), name=body.name) from exc


def _check_written_table(body: FunctionInput) -> None:
    """REQ-1924, REQ-871: the table a command is registered as writing is a registered table of
    the command's own source. A statement command's is the table its statement writes, through
    the pipeline (REQ-2001)."""
    from provisa.api.app import state
    from provisa.executor.source_operation import written_table

    if body.writesTable is None or body.implKind == "statement":
        return
    if written_table(state, body.sourceId, body.writesTable) is None:
        raise ApiError(
            422,
            "actions.written_table_not_registered",
            f"{body.writesTable!r} is not a registered table of source {body.sourceId!r}",
            source_id=body.sourceId,
            table=body.writesTable,
        )


def _check_freshness_contract(
    request: Request, name: str, body: "FunctionInput | WebhookInput"
) -> None:  # REQ-858
    """A command that declares the freshness contract can keep it, and its role is one the caller
    may have a command run as, as a scheduled trigger's is."""
    from provisa.api.admin.contract_right import request_contract_right

    contract = body.freshnessContract
    if contract is None:
        return
    function = isinstance(body, FunctionInput)
    refused = freshness_contract.unkept(
        name,
        contract,
        {
            "kind": body.kind,
            "arguments": _args_from_ui(body.arguments),
            "impl_kind": body.implKind if function else None,
            "output_columns": body.outputColumns if function else None,
        },
    )
    if refused is not None:
        raise ApiError(422, "actions.freshness_contract_unkept", refused, name=name, reason=refused)
    request_contract_right(request)(name, contract.role)


def _saved_domain(request: Request, name: str, domain_id: str) -> str:  # REQ-1531
    """The domain a command or webhook is being saved into: it must name one, and the caller
    must reach it."""
    from provisa.api.admin.capabilities import require_domain_request
    from provisa.core import domain_policy

    try:
        resolved = domain_policy.command_domain_id(domain_id, name)
    except ValueError as refused:
        raise ApiError(422, "actions.domain_required", str(refused), name=name) from refused
    require_domain_request(request, resolved)
    return resolved


async def _require_reclassification(  # REQ-870, REQ-1944
    request: Request,
    conn,
    table,
    name: str,
    kind: str,
    domain_id: str,
    *,
    explicit: bool = False,
) -> None:
    """Declaring a stored WRITE command read-safe is reclassification: governance, not the
    command's editor, decides it. It needs ``access_config`` in the command's domain -- the one it
    sits in and the one it is saved into. A new command, or one keeping its kind, is not a
    reclassification. An editor saving a command as a write is never a demotion and is not asked
    here; the reclassification endpoint (``explicit``) refuses promotion."""
    from provisa.api.admin.capabilities import require_right_in_domains_request
    from provisa.security.mutation_authz import MutationKind, classify_kind

    if not explicit and classify_kind(kind) is MutationKind.WRITE:
        return
    row = (
        await conn.execute_core(select(table.c.kind, table.c.domain_id).where(table.c.name == name))
    ).fetchone()
    if row is None:
        return
    current, target = classify_kind(row[0]), classify_kind(kind)
    if current is target:
        return
    if current is MutationKind.READ:
        raise ApiError(
            422,
            "actions.promotion_refused",
            f"{name!r} is read-safe; a read cannot be promoted to a write",
            name=name,
        )
    require_right_in_domains_request(
        request, "access_config", {d for d in (row[1], domain_id) if d}
    )


def _model_fields(row: dict[str, Any]) -> dict[str, Any]:
    """A command's row as startup hands it to the model: a NULL is the field's own default."""
    from provisa.core.models import Function

    return {k: v for k, v in row.items() if k in Function.model_fields and v is not None}


def _checked_function(name: str, fields: dict[str, Any]) -> "Function":
    """The command ``name`` of ``fields`` as the model reads it. One it cannot read is refused
    (422) before it is written: startup reads every stored command through the model, and one it
    could not read would keep the server from starting."""
    from pydantic import ValidationError

    from provisa.core.models import Function

    reason = None
    if fields["kind"] not in ("mutation", "query"):
        reason = f"command {name!r}: a command is a mutation or a query, not {fields['kind']!r}"
    else:
        try:
            return Function.model_validate(fields)
        except ValidationError as exc:
            reason = str(exc.errors()[0]["msg"]).removeprefix("Value error, ")
    raise ApiError(422, "actions.definition_refused", reason, name=name, reason=reason)


class KindInput(BaseModel):  # REQ-870
    kind: str


async def _reclassify(request: Request, table, name: str, kind: str) -> dict:  # REQ-870, REQ-1944
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")
    async with state.model_db.acquire() as conn:
        row = (
            await conn.execute_core(select(table.c.domain_id).where(table.c.name == name))
        ).fetchone()
        if row is None:
            raise ApiError(404, "actions.not_found", f"{name!r} not found", name=name)
        await _require_reclassification(
            request, conn, table, name, kind, row[0] or "", explicit=True
        )
        from provisa.core.repositories import function as function_repo

        if table is tracked_functions:
            stored = await function_repo.get_function(conn, name)
            assert stored is not None  # its row was read above, on this connection
            _checked_function(name, {**_model_fields(stored), "kind": kind})
        await function_repo.set_kind(conn, table, name, kind)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name, "kind": kind}


@router.put("/functions/{name}/kind")
async def reclassify_function(request: Request, name: str, body: KindInput):  # REQ-870, REQ-1944
    """Declare a tracked function read-safe: ``access_config`` in its domain, nothing else."""
    _refuse_system_definition(name)  # REQ-1008
    return await _reclassify(request, tracked_functions, name, body.kind)


@router.put("/webhooks/{name}/kind")
async def reclassify_webhook(request: Request, name: str, body: KindInput):  # REQ-870, REQ-1944
    """Declare a tracked webhook read-safe: ``access_config`` in its domain, nothing else."""
    return await _reclassify(request, tracked_webhooks, name, body.kind)


def _created_grant(request: Request, named: list[str]) -> list[str]:  # REQ-2154
    """Who a command being created reaches: the roles it names, or, naming none, the role
    registering it and the org's default read roles (REQ-2365) -- the registration grant a table
    or a metric is created with."""
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.security.default_grant import default_read_grant

    return list(named) if named else default_read_grant(acting_role_of_request(request))


def _refuse_system_definition(name: str) -> None:  # REQ-1008 (amended 2026-12-02)
    """A system command's definition is Provisa's: a create, edit or delete of one is refused
    (409) by name. Only the roles it is granted to change, through its grant."""
    from provisa.core.builtin_commands import shipped

    if shipped(name) is not None:
        raise ApiError(
            409,
            "actions.system_command_read_only",
            f"'{name}' is a system command: its definition cannot be edited",
            name=name,
        )


class GrantInput(BaseModel):  # REQ-1008 (amended 2026-12-02)
    """The roles a system command is granted to in this org."""

    visibleTo: list[str]


def _require_system_command(name: str) -> dict:  # REQ-1008
    from provisa.core.builtin_commands import shipped

    command = shipped(name)
    if command is None:
        raise ApiError(
            404, "actions.system_command_not_found", f"'{name}' is not a system command", name=name
        )
    return command


@router.put("/functions/{name}/grant")
async def set_system_grant(
    request: Request, name: str, body: GrantInput
):  # REQ-1008 (amended 2026-12-02)
    """Grant the system command ``name`` to the roles named, in place of its shipped grant. The
    command-management right (table_registration) changes it, as it changes any command's."""
    require_capability_request(request, "table_registration")
    _require_system_command(name)
    from provisa.api.app import state
    from provisa.core.repositories import function as function_repo

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")
    async with state.model_db.acquire() as conn:
        await function_repo.set_system_grant(conn, name, body.visibleTo)
    log.info("Granted system command %s to %s", name, body.visibleTo)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


@router.delete("/functions/{name}/grant")
async def remove_system_grant(request: Request, name: str):  # REQ-1008 (amended 2026-12-02)
    """Drop the org's grant of the system command ``name``: its shipped grant applies again."""
    require_capability_request(request, "table_registration")
    _require_system_command(name)
    from provisa.api.app import state
    from provisa.core.repositories import function as function_repo

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")
    async with state.model_db.acquire() as conn:
        await function_repo.remove_system_grant(conn, name)
    log.info("Reverted system command %s to its shipped grant", name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


@router.post("/functions")
async def create_function(
    request: Request,
    body: FunctionInput,
):  # REQ-205, REQ-206, REQ-207, REQ-208, REQ-253, REQ-304
    """Create a tracked DB function."""
    return await register_function(request, body)


async def register_function(
    request: Request, body: FunctionInput, sent: "TableInput | None" = None
) -> dict:  # REQ-205, REQ-1986
    """Register the command ``body``. ``sent`` is the Register Table form when the command is an
    operation's read registered from it (REQ-1986): its derived table carries the form's aliases
    and descriptions."""
    require_capability_request(request, "table_registration")
    _refuse_system_definition(body.name)  # REQ-1008
    body.domainId = _saved_domain(request, body.name, body.domainId)
    operation = await _as_source_operation(body)
    _refuse_second_name(body, operation)  # REQ-1986
    await _as_code_command(body)  # REQ-2226
    await _as_column_transform(body)  # REQ-2131
    _as_statement(body)  # REQ-2001
    await _as_stored_procedure(body)  # REQ-205
    _check_native_sql(body)  # REQ-1988
    _check_command_bindings(body)  # REQ-2168
    _check_written_table(body)
    _check_freshness_contract(request, body.name, body)
    from provisa.api.app import state
    from provisa.core.repositories import function as function_repo
    from provisa.core.repositories.command_template import TemplateColumnNotReturned

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")
    async with state.model_db.acquire() as _conn:
        await _refuse_taken_name(_conn, tracked_functions, body.name, "function")
    await _settle_table(request, body, operation, None, sent)  # REQ-1986

    fields = dict(
        name=body.name,
        source_id=body.sourceId,
        schema_name=body.schemaName,
        function_name=body.functionName,
        returns=body.returns,
        arguments=_args_from_ui(body.arguments),
        visible_to=_created_grant(request, body.visibleTo),
        domain_id=body.domainId,
        description=body.description,
        kind=body.kind,
        impl_kind=body.implKind,
        binding=body.binding,
        materialize=body.materialize,
        requires_approval=body.requiresApproval,  # REQ-1924
        writes_table=body.writesTable,  # REQ-1924, REQ-871
        source_type=_source_type_of(body),  # REQ-1986
        exposed_as_table=body.exposedAsTable,  # REQ-1986
        hints=body.hints,  # REQ-2478
        freshness_contract=body.freshnessContract,  # REQ-858
        language_bindings=_command_bindings(body),  # REQ-2168
        # REQ-1159: the wire model carries the raw [{name,type}] the UI posts (the update path
        # below writes it straight into a JSON column); the domain model wants the typed contract.
        output_columns=body.outputColumns,
        return_schema=body.returnSchema,
    )
    func = _checked_function(body.name, fields)
    # return_schema is a JSON column — pass the Python object directly (no double-encoding).
    async with state.model_db.acquire() as _conn:
        await _refuse_unreachable_mask(_conn, body.outputColumns)
        # REQ-870: re-registering a stored command read-safe is a reclassification.
        await _require_reclassification(
            request, _conn, tracked_functions, body.name, body.kind, body.domainId
        )
        try:
            await function_repo.upsert_function(_conn, func, return_schema=body.returnSchema)
        except TemplateColumnNotReturned as refused:
            raise _template_refused(refused) from refused

    log.info("Saved tracked function %s", body.name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": body.name}


@router.put("/functions/{name}")
async def update_function(
    request: Request, name: str, body: FunctionInput
):  # REQ-205, REQ-253, REQ-304
    """Update a tracked DB function by name."""
    require_capability_request(request, "table_registration")
    _refuse_system_definition(name)  # REQ-1008
    refuse_host_code(name, body.implKind)  # REQ-2134
    body.domainId = _saved_domain(request, name, body.domainId)
    operation = await _as_source_operation(body)
    await _as_code_command(body)  # REQ-2226
    await _as_column_transform(body)  # REQ-2131
    _as_statement(body)  # REQ-2001
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import function as function_repo
    from provisa.core.repositories.command_template import TemplateColumnNotReturned

    async with state.model_db.acquire() as conn:
        await _refuse_unreachable_mask(conn, body.outputColumns)
        stored = await function_repo.get_function(conn, name)
    if stored is None:
        raise ApiError(404, "actions.function_not_found", f"Function '{name}' not found", name=name)
    await _as_stored_procedure(body, stored)  # REQ-205
    _check_native_sql(body)  # REQ-1988
    _check_command_bindings(body)  # REQ-2168
    _check_written_table(body)
    _check_freshness_contract(request, name, body)
    bindings = _command_bindings(body)  # REQ-2168
    body.name = name
    hidden = await _settle_table(request, body, operation, stored)  # REQ-1986

    async with state.model_db.acquire() as conn:
        # REQ-1531: moving it needs the domain it is moved out of as well.
        await _require_its_domain(request, conn, tracked_functions, name)
        await _require_reclassification(
            request, conn, tracked_functions, name, body.kind, body.domainId
        )
        await _refuse_unreachable_mask(conn, body.outputColumns)
        try:
            # REQ-1634: same gate as function_repo.upsert_function -- the update path
            # (function_repo.update_function) must not bypass it: a member keeps to the domain
            # of every product it is a member of.
            await data_product_repo.require_domain_of_products(
                conn,
                await data_product_repo.products_of_command(conn, name),
                body.domainId,
                f"command {name}",
            )
        except data_product_repo.MembershipRefused as refused:
            raise ApiError(422, "actions.data_product_domain_mismatch", str(refused)) from refused
        values = dict(
            source_id=body.sourceId,
            schema_name=body.schemaName,
            function_name=body.functionName,
            returns=body.returns,
            arguments=_args_from_ui(body.arguments),
            visible_to=body.visibleTo,
            domain_id=body.domainId,
            description=body.description,
            kind=body.kind,
            return_schema=body.returnSchema,
            output_columns=body.outputColumns,  # REQ-1159
            impl_kind=body.implKind,
            binding=body.binding,
            materialize=body.materialize,
            requires_approval=body.requiresApproval,  # REQ-1924
            writes_table=body.writesTable,  # REQ-1924, REQ-871
            language_bindings=function_repo.stored_bindings(bindings),  # REQ-2168
            source_type=_source_type_of(body),  # REQ-1986
            exposed_as_table=body.exposedAsTable,  # REQ-1986
            hints=body.hints.model_dump(),  # REQ-2478
            freshness_contract=function_repo.stored_contract(body.freshnessContract),
        )
        _checked_function(name, _model_fields({**stored, **values}))
        try:
            rowcount = await function_repo.update_function(conn, name, values)
        except TemplateColumnNotReturned as refused:
            raise _template_refused(refused) from refused

    if rowcount == 0:
        raise ApiError(404, "actions.function_not_found", f"Function '{name}' not found", name=name)
    if hidden is not None:  # REQ-1986: its table, no longer exposed, goes once nothing returns it
        from provisa.api.admin._function_table import remove_table

        await remove_table(hidden)

    log.info("Updated tracked function %s", name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


async def _refuse_unreachable_mask(conn, columns: list[dict] | None) -> None:  # REQ-2059, REQ-2131
    """A contract column's mask list holding an entry no reader can reach, or a constant other
    than NULL on a non-text column, is not saved (422)."""
    from provisa.core.repositories.mask_lists import refuse_unreachable_masks
    from provisa.security.masking import (
        MaskConstantNotText,
        MaskUnreachable,
        refuse_non_text_constant,
    )

    lists = {c["name"]: c.get("masks") or [] for c in columns or []}
    try:
        await refuse_unreachable_masks(conn, lists)
    except MaskUnreachable as refused:
        raise ApiError(
            422,
            "actions.mask_unreachable",
            str(refused),
            entries=refused.entries,
            column=refused.column,
        ) from None
    try:
        for c in columns or []:
            refuse_non_text_constant(c["name"], lists[c["name"]], c["type"])
    except MaskConstantNotText as refused:
        raise ApiError(
            422,
            "actions.mask_constant_not_text",
            str(refused),
            column=refused.column,
            type=refused.data_type,
        ) from None


def _command_bindings(body: FunctionInput) -> "dict[str, CommandBinding]":  # REQ-2168
    """The command's bindings as the model reads them; one it cannot read is refused (422)."""
    from pydantic import ValidationError

    from provisa.core.models import CommandBinding

    try:
        return {k: CommandBinding(**v) for k, v in body.languageBindings.items()}
    except ValidationError as exc:
        raise ApiError(
            422,
            "actions.command_binding_refused",
            f"command {body.name!r}: {exc.errors()[0]['msg']}",
            name=body.name,
        ) from exc


def _template_refused(refused: "TemplateColumnNotReturned") -> ApiError:  # REQ-2466
    return ApiError(
        422,
        "actions.template_column_not_returned",
        str(refused),
        name=refused.command,
        template=refused.template,
        column=refused.column,
    )


async def _refuse_taken_name(conn, table, name: str, kind: str) -> None:
    """A create makes a new command or webhook: a name one already holds is refused by name
    (409), before anything is written. Changing one is its PUT."""
    taken = (await conn.execute_core(select(table.c.name).where(table.c.name == name))).fetchone()
    if taken is not None:
        raise ApiError(
            409, f"actions.{kind}_exists", f"{kind.capitalize()} '{name}' already exists", name=name
        )
    held = select(agents.c.name).where(agents.c.name == name)
    if (await conn.execute_core(held)).fetchone() is not None:  # REQ-2478: an agent is a command
        raise ApiError(
            409, "actions.agent_exists", f"An agent, a command too, is named '{name}'", name=name
        )


async def _require_its_domain(request: Request, conn, table, name: str) -> None:  # REQ-1531
    """Gate an act on a command or webhook named by ``name`` on the domain it sits in.

    Every command and webhook is saved into a domain. A stored row that names none predates
    that rule: no role is shown it (``actions_schema``), and there is no domain to hold for it.
    A name with no row is the caller's not-found, answered by the act itself.
    """
    from provisa.api.admin.capabilities import require_domain_request

    row = (
        await conn.execute_core(select(table.c.domain_id).where(table.c.name == name))
    ).fetchone()
    if row is not None and row[0]:
        require_domain_request(request, row[0])


@router.delete("/functions/{name}")
async def delete_function(request: Request, name: str):  # REQ-205, REQ-253
    """Delete a tracked DB function by name."""
    require_capability_request(request, "table_registration")
    _refuse_system_definition(name)  # REQ-1008
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    async with state.model_db.acquire() as conn:
        await _require_its_domain(request, conn, tracked_functions, name)
        from provisa.core.repositories import function as function_repo

        stored = await function_repo.get_function(conn, name)
        derived = None
        if stored is not None and stored.get("exposed_as_table"):
            # REQ-1986: its derived table goes with it, refused as turning it off is.
            from provisa.api.admin._function_table import refuse_hiding

            derived = await refuse_hiding(request, conn, name, stored["returns"])
        deleted = await function_repo.delete_function(conn, name)

    if not deleted:
        raise ApiError(404, "actions.function_not_found", f"Function '{name}' not found", name=name)
    if derived is not None:
        from provisa.api.admin._function_table import remove_table

        await remove_table(derived)

    log.info("Deleted tracked function %s", name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


@router.post("/webhooks")
async def create_webhook(
    request: Request, body: WebhookInput
):  # REQ-209, REQ-210, REQ-211, REQ-253, REQ-434
    """Create a tracked webhook."""
    require_capability_request(request, "table_registration")
    # REQ-2006: a held org's webhook reaches public destinations only; refused by name.
    sandbox_egress.require_endpoint_url_allowed(body.url)
    body.domainId = _saved_domain(request, body.name, body.domainId)
    _check_freshness_contract(request, body.name, body)
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    from provisa.api.admin.request_queue import raise_request

    async with state.model_db.acquire() as conn:
        await _refuse_taken_name(conn, tracked_webhooks, body.name, "webhook")
        await _refuse_unreachable_mask(conn, body.inlineReturnType)
        # REQ-870: re-registering a stored webhook read-safe is a reclassification.
        await _require_reclassification(
            request, conn, tracked_webhooks, body.name, body.kind, body.domainId
        )
        from provisa.core.repositories import function as function_repo

        await function_repo.save_webhook(
            conn,
            {
                "name": body.name,
                "url": body.url,
                "method": body.method,
                "timeout_ms": body.timeoutMs,
                "returns": body.returns,
                "inline_return_type": body.inlineReturnType,
                "arguments": body.arguments,
                "visible_to": _created_grant(request, body.visibleTo),
                "domain_id": body.domainId,
                "description": body.description,
                "kind": body.kind,
                "requires_approval": body.requiresApproval,  # REQ-209, REQ-1924
                "hints": body.hints.model_dump(),  # REQ-2478
                "freshness_contract": function_repo.stored_contract(body.freshnessContract),
            },
        )
        # REQ-209: a webhook is exposed only after a steward approves it. Approval is tracked
        # via the creation_requests queue — a webhook is approved when its most recent
        # "webhook" request is executed. Registering or editing enqueues a fresh pending
        # request, so any edit resets approval until re-approved.
        request_id = await raise_request(
            conn,
            "webhook",
            {"name": body.name},
            # The user who registered or edited it, so the request is not theirs to approve.
            getattr(getattr(request.state, "identity", None), "user_id", None),
            state=state,
        )

    log.info("Saved tracked webhook %s (pending approval, request #%s)", body.name, request_id)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {
        "success": True,
        "name": body.name,
        "approved": False,
        "creationRequestId": request_id,
        "message": (
            client_text(
                f"Webhook {body.name!r} registered — awaiting a steward holding "
                "'webhook_registration' to approve it before it is exposed."
            )
        ),
    }


@router.put("/webhooks/{name}")
async def update_webhook(request: Request, name: str, body: WebhookInput):  # REQ-209, REQ-253
    """Update a tracked webhook by name."""
    require_capability_request(request, "table_registration")
    # REQ-2006: a held org's webhook reaches public destinations only; refused by name.
    sandbox_egress.require_endpoint_url_allowed(body.url)
    body.domainId = _saved_domain(request, name, body.domainId)
    _check_freshness_contract(request, name, body)
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    async with state.model_db.acquire() as conn:
        # REQ-1531: moving it needs the domain it is moved out of as well.
        await _require_its_domain(request, conn, tracked_webhooks, name)
        await _require_reclassification(
            request, conn, tracked_webhooks, name, body.kind, body.domainId
        )
        await _refuse_unreachable_mask(conn, body.inlineReturnType)
        from provisa.core.repositories import function as function_repo

        rowcount = await function_repo.update_webhook(
            conn,
            name,
            dict(
                url=body.url,
                method=body.method,
                timeout_ms=body.timeoutMs,
                returns=body.returns,
                inline_return_type=body.inlineReturnType,
                arguments=body.arguments,
                visible_to=body.visibleTo,
                domain_id=body.domainId,
                description=body.description,
                kind=body.kind,
                requires_approval=body.requiresApproval,  # REQ-209, REQ-1924
                hints=body.hints.model_dump(),  # REQ-2478
                freshness_contract=function_repo.stored_contract(body.freshnessContract),
            ),
        )

    if rowcount == 0:
        raise ApiError(404, "actions.webhook_not_found", f"Webhook '{name}' not found", name=name)

    log.info("Updated tracked webhook %s", name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


@router.delete("/webhooks/{name}")
async def delete_webhook(request: Request, name: str):  # REQ-209, REQ-253
    """Delete a tracked webhook by name."""
    require_capability_request(request, "table_registration")
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    async with state.model_db.acquire() as conn:
        await _require_its_domain(request, conn, tracked_webhooks, name)
        from provisa.core.repositories import function as function_repo

        deleted = await function_repo.delete_webhook(conn, name)

    if not deleted:
        raise ApiError(404, "actions.webhook_not_found", f"Webhook '{name}' not found", name=name)

    log.info("Deleted tracked webhook %s", name)
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    return {"success": True, "name": name}


class TestActionInput(BaseModel):  # REQ-004, REQ-062, REQ-245
    actionType: str  # "function" or "webhook"
    name: str
    role_id: str | None = None  # REQ-245: governance role selector


def _test_endpoints_enabled() -> bool:
    """REQ-004: developer test endpoints are opt-in and MUST NOT be exposed in production.

    Disabled unless ``PROVISA_ENABLE_TEST_ENDPOINTS`` is explicitly truthy, mirroring the
    opt-in pattern used for other non-production features (e.g. ``allow_simple_auth``).
    """
    import os

    return os.environ.get("PROVISA_ENABLE_TEST_ENDPOINTS", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


@router.post("/test")
async def test_action(request: Request, body: TestActionInput):  # REQ-004, REQ-062, REQ-245
    """Run a no-arg test invocation of a tracked function or webhook, as a role.

    The role is required and is one the caller holds, or the caller holds ``access_config`` (the
    rule compileQuery follows). The call is then the real one: the same command admission,
    approval, record, dispatch and governed rows every surface gets (``invoke_command``), with
    what governance applied reported beside the rows.
    """
    require_capability_request(request, "table_registration")
    if not _test_endpoints_enabled():
        raise ApiError(
            404,
            "actions.test_endpoint_disabled",
            "Test endpoint is disabled (set PROVISA_ENABLE_TEST_ENDPOINTS to enable in non-production).",
        )

    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "actions.database_not_connected", "Database not connected")

    if body.actionType not in ("function", "webhook"):
        raise ApiError(
            400,
            "actions.unknown_action_type",
            f"Unknown actionType '{body.actionType}'",
            action_type=body.actionType,
        )
    if not body.role_id:
        raise ApiError(
            422,
            "actions.test_role_required",
            "role_id is required: a test call runs as a role, governed as that role's own call",
            field="role_id",
        )
    from provisa.api.admin.capabilities import require_inspectable_role_request

    require_inspectable_role_request(request, body.role_id)

    registry = state.tracked_functions if body.actionType == "function" else state.tracked_webhooks
    if body.name not in registry:
        kind = "Function" if body.actionType == "function" else "Webhook"
        raise ApiError(
            404,
            f"actions.{body.actionType}_not_found",
            f"{kind} '{body.name}' not found",
            name=body.name,
        )

    from provisa.api.data.action_exec import invoke_command

    rows, enforcement = await invoke_command(body.name, {}, state, body.role_id)
    return {
        "rows": rows,
        "enforcement": (
            enforcement.as_dict()
            if enforcement is not None
            else {
                "role_used": body.role_id,
                "note": "The command declares no output columns; nothing to govern.",
            }
        ),
    }
