# Copyright (c) 2026 Kenneth Stott
# Canary: 8202f087-19f1-4337-aa23-67e3066920be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tables registered, changed and removed as system commands (REQ-1008, amended 2026-12-02).

``CALL provisa.register_table(source_id, schema_name, table_name, domain_id, columns, settings)``,
``provisa.update_table(source_id, schema_name, table_name, domain_id, columns, settings)`` and
``provisa.remove_table(source_id, schema_name, table_name)`` are model edits, not DDL. Each is a
built-in (core/system_commands.yaml) called on every protocol through the one command invocation,
which admits the caller by the command's grant first. Inside, the caller is asked
table_registration, the right the Register Table form asks, and the change is the admin mutation
the form sends (``registerTable``, ``updateTable``, ``deleteTable``), run as the caller
(:func:`provisa.api.data_change_commands.caller_request`). So every validation and schema build
check the form's save runs runs here, and a change it would refuse is refused by name before
anything is stored.

The arguments map onto ``TableInput``, the input those mutations take:

- ``columns``: a JSON list of ``ColumnInput`` objects by their GraphQL names: ``name``,
  ``visibleTo`` (the roles that see it), ``description``, ``alias``, and the rest of the input's
  fields (``masks``, ``dataType``, ``isPrimaryKey``, ...). On a registration each column names
  ``visibleTo``, as the form always sends it. On an update each object names a registered column
  and changes only the fields it gives.
- ``settings``: a JSON object of ``TableInput``'s other fields by their GraphQL names (``alias``,
  ``description``, ``rootFields``, ``rowMaterialize``, ``cacheTtl``, ``roleTtl``, ``writeGrants``,
  ``rowRules``, ``uniqueConstraints``, ``live``, ...). ``sourceId``, ``schemaName``,
  ``tableName``, ``domainId`` and ``columns`` are arguments, not settings.

Each object is read as the admin GraphQL endpoint reads the form's variables: coerced against the
schema's own input type, so a field it does not define or a value of the wrong type is refused by
name. An update starts from the table as stored, as the editor does (api/mcp/table_edit.py), and
changes only what the call names. Each answers one row: source_id, schema_name, table_name,
status (registered, updated or removed), and the build's own message and code.
"""

# Requirements: REQ-1008, REQ-013, REQ-016, REQ-1531, REQ-2109

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

from provisa.api.admin.materialize_right import REQUEST_QUEUED
from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError

#: The input fields a call names as arguments, never in settings.
_ARGUMENTS = {
    "sourceId": "source_id",
    "schemaName": "schema_name",
    "tableName": "table_name",
    "domainId": "domain_id",
    "columns": "columns",
}


def _refused(code: str, message: str, **params: Any) -> ApiError:
    return ApiError(400, code, message, **params)


def _json(argument: str, text: Any, shape: type) -> Any:
    """The JSON ``shape`` (dict or list) an argument holds."""
    try:
        value = json.loads(str(text))
    except json.JSONDecodeError as exc:
        raise _refused(
            "commands.table_argument_not_json",
            f"{argument} is not JSON: {exc.msg}",
            argument=argument,
        ) from None
    if not isinstance(value, shape):
        kind = "object" if shape is dict else "list"
        raise _refused(
            f"commands.table_argument_not_{kind}",
            f"{argument} must be a JSON {kind}, not {type(value).__name__}",
            argument=argument,
        )
    return value


def _settings(text: Any) -> dict[str, Any]:
    """The settings argument; null names none. An argument given as a setting is refused."""
    if text is None:
        return {}
    settings = _json("settings", text, dict)
    for key in settings:
        if key in _ARGUMENTS:
            raise _refused(
                "commands.table_not_a_setting",
                f"{key} is not a setting: it is the {_ARGUMENTS[key]} argument",
                setting=key,
            )
    return settings


def _columns(text: Any) -> list[Any]:
    columns = _json("columns", text, list)
    for i, column in enumerate(columns):
        if not isinstance(column, dict):
            raise _refused(
                "commands.table_argument_not_object",
                f"columns[{i}] must be a JSON object, not {type(column).__name__}",
                argument=f"columns[{i}]",
            )
    return columns


def _admin_input(type_name: str, value: dict[str, Any], argument: str) -> Any:
    """``value`` (fields by GraphQL name) as the admin input ``type_name``, read as the admin
    GraphQL endpoint reads a variable of that type: coerced against the schema's type, then
    converted to its input class. A field the type does not define, a required one missing or a
    value of the wrong type is refused by name."""
    from graphql import GraphQLNonNull, coerce_input_value
    from strawberry.types.arguments import convert_argument

    from provisa.api.admin.schema import admin_schema

    gql_type = admin_schema._schema.get_type(type_name)  # pyright: ignore[reportPrivateUsage]
    errors: list[str] = []

    def on_error(path: list, _invalid: Any, error: Any) -> None:
        at = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)
        errors.append(f"{argument}{at}: {error.message}")

    coerced = coerce_input_value(value, GraphQLNonNull(cast(Any, gql_type)), on_error)
    if errors:
        raise _refused("commands.table_settings_refused", "; ".join(errors), argument=argument)
    from provisa.api.admin import types as admin_types

    return convert_argument(
        coerced,
        getattr(admin_types, type_name),
        admin_schema.schema_converter.scalar_registry,
        admin_schema.config,
    )


def _python_names(type_name: str) -> dict[str, str]:
    """An admin input's fields, GraphQL name to Python name."""
    from provisa.api.admin import types as admin_types
    from provisa.api.admin.schema import admin_schema

    definition = getattr(admin_types, type_name).__strawberry_definition__
    convert = admin_schema.config.name_converter
    return {convert.from_field(f): f.python_name for f in definition.fields}


def _named(source_id: str, schema_name: str, table_name: str) -> str:
    return f"{source_id}.{schema_name}.{table_name}"


def _answered(result: Any, args: dict, status: str) -> list[dict]:
    """The mutation's result as the command's row; a refusal is refused by name, with the
    build's own message and code."""
    source_id, schema_name, table_name = _address(args)
    if not result.success:
        raise ApiError(
            409,
            "commands.table_change_refused",
            result.message,
            table=_named(source_id, schema_name, table_name),
            reason_code=result.code,
            reason=result.params,
        )
    return [
        {
            "source_id": source_id,
            "schema_name": schema_name,
            "table_name": table_name,
            # REQ-2516: a view it would materialize without the right is a request, not a change.
            "status": "queued" if result.code == REQUEST_QUEUED else status,
            "message": client_text(result.message),
            "code": result.code,
        }
    ]


def _address(args: dict) -> tuple[str, str, str]:
    return str(args["source_id"]), str(args["schema_name"]), str(args["table_name"])


async def _caller(state: Any, role: str) -> tuple[Any, Any]:
    """The caller's request, asked table_registration as the Register Table form is, and the
    admin resolver ``info`` that carries it."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request

    request = await caller_request(state, role)
    require_capability_request(request, "table_registration")
    return request, SimpleNamespace(context={"request": request})


async def _stored(
    request: Any, source_id: str, schema_name: str, table_name: str
) -> tuple[int, Any] | None:
    """The registered table's id and the ``TableInput`` the editor starts from: the table as the
    caller is shown it (api/mcp/table_edit.py editor_input)."""
    from provisa.api.admin._table_ops import _get_pool
    from provisa.api.mcp.table_edit import editor_input, read_table
    from provisa.core.repositories import table as table_repo

    async with (await _get_pool()).acquire() as conn:
        row = await table_repo.get_by_name(cast(Any, conn), source_id, schema_name, table_name)
    if row is None:
        return None
    return row["id"], editor_input(request, await read_table(row["id"]))


async def _stored_or_refused(request: Any, args: dict) -> tuple[int, Any]:
    held = await _stored(request, *_address(args))
    if held is None:
        name = _named(*_address(args))
        raise ApiError(404, "schema.table_not_found", f"Table {name!r} not found", table=name)
    return held


async def register_table(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.register_table(source_id, schema_name, table_name, domain_id,
    columns, settings)``: the admin ``registerTable``, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    source_id, schema_name, table_name = _address(args)
    value = {
        **_settings(args["settings"]),
        "sourceId": source_id,
        "schemaName": schema_name,
        "tableName": table_name,
        "domainId": str(args["domain_id"]),
        "columns": _columns(args["columns"]),
    }
    table_input = _admin_input("TableInput", value, "settings")
    result = await Mutation().register_table(info, table_input)  # pyright: ignore[reportCallIssue]
    return _answered(result, args, "registered")


def _changed_columns(edited: Any, given: list[dict]) -> None:
    """Each registered column ``given`` names, with the fields it gives changed."""
    held = {c.name: c for c in edited.columns}
    python = _python_names("ColumnInput")
    for i, column in enumerate(given):
        name = column.get("name")
        if name not in held:
            raise _refused(
                "commands.table_unknown_column",
                f"columns[{i}] names {name!r}, not a registered column of the table; its "
                f"columns are {sorted(held)}",
                column=name,
            )
        # read whole (the stored values under the given ones) so the type's checks apply
        stored = held[name]
        complete = {"name": name, "visibleTo": list(stored.visible_to), **column}
        read = _admin_input("ColumnInput", complete, f"columns[{i}]")
        for key in column:
            setattr(stored, python[key], getattr(read, python[key]))


async def update_table(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.update_table(source_id, schema_name, table_name, domain_id,
    columns, settings)``: the admin ``updateTable`` of the stored table with what the call names
    changed, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    request, info = await _caller(state, role)
    settings = _settings(args["settings"])
    columns = None if args["columns"] is None else _columns(args["columns"])
    _table_id, edited = await _stored_or_refused(request, args)
    if args["domain_id"] is not None:
        edited.domain_id = str(args["domain_id"])
    if settings:
        source_id, schema_name, table_name = _address(args)
        read = _admin_input(
            "TableInput",
            {
                **settings,
                "sourceId": source_id,
                "schemaName": schema_name,
                "tableName": table_name,
                "domainId": edited.domain_id,
                "columns": [],
            },
            "settings",
        )
        python = _python_names("TableInput")
        for key in settings:
            setattr(edited, python[key], getattr(read, python[key]))
    if columns is not None:
        _changed_columns(edited, columns)
    result = await Mutation().update_table(info, edited)  # pyright: ignore[reportCallIssue]
    return _answered(result, args, "updated")


async def remove_table(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.remove_table(source_id, schema_name, table_name)``: the admin
    ``deleteTable`` of the registered table, as the caller; a table others depend on is refused
    as the form refuses it."""
    from provisa.api.admin.schema_mutation import Mutation

    request, info = await _caller(state, role)
    table_id, _edited = await _stored_or_refused(request, args)
    result = await Mutation().delete_table(info, table_id)  # pyright: ignore[reportCallIssue]
    return _answered(result, args, "removed")
