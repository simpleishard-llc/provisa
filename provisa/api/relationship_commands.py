# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 84cc8f26-bc8a-4533-bb74-56e981e0f86d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships created, changed and removed as system commands (REQ-1008, amended 2026-12-02).

``CALL provisa.create_relationship(name, source_table, source_column, target_table,
target_column, kind, settings, target_function)``, ``provisa.update_relationship(...)`` with the
same arguments, and ``provisa.remove_relationship(name, settings)`` are model edits, not DDL. Each
is a built-in (core/system_commands.yaml) called on every protocol through the one command
invocation, which admits the caller by the command's grant first. Inside, the caller is asked
create_relationship, the right the Relationships page's createRelationship asks, and the change is
the admin mutation the page sends (``createRelationship``, ``updateRelationship``,
``deleteRelationship``), run as the caller (:func:`provisa.api.data_change_commands.caller_request`).
So every validation and schema build check the page's save runs runs here, and a change it would
refuse is refused by name before anything is stored.

The arguments map onto ``RelationshipInput``, the input those mutations take:

- ``name``: the relationship's name, the input's ``id``;
- ``source_table`` and ``target_table``: each table's address ``source_id.schema.table``, handed
  to the mutation as the page hands it, by the table's virtual name (its alias when it has one,
  else its table name: REQ-014); ``source_column`` and ``target_column`` its join columns (a
  composite key comma-separated, REQ-1586);
- ``target_function``: instead of a target table, the code resolver function a computed
  relationship calls (``targetFunctionName``);
- ``kind``: identity, lookup, hierarchical or related (REQ-2371). Given, it confirms the kind;
  null takes the suggested kind on a create and keeps the stored kind on an update;
- ``settings``: a JSON object of ``RelationshipInput``'s other fields by their GraphQL names
  (``cardinality``, ``alias``, ``graphqlAlias``, ``materialize``, ``refreshInterval``,
  ``functionArg``, ``disableCypher``, ``sameEntity``, ``viaTable``, ``parameters``, ``owners``,
  ``confirmTagLoss``, ...). On a remove, the delete's own inputs (``confirmTagLoss``,
  ``carryTags``).

Each object is read as the admin GraphQL endpoint reads the page's variables: coerced against the
schema's own input type, so a field it does not define or a value of the wrong type is refused by
name. An update starts from the relationship as stored, as the page's edit form does, and changes
only what the call names. Each answers one row: id, name (the Cypher type it is served as), kind,
status (created, updated, queued or removed), and the build's own message and code.
"""

# Requirements: REQ-1008, REQ-019, REQ-020, REQ-2371, REQ-1531

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError

#: The input fields a call names as arguments, never in settings.
_ARGUMENTS = {
    "id": "name",
    "sourceTableId": "source_table",
    "sourceColumn": "source_column",
    "targetTableId": "target_table",
    "targetColumn": "target_column",
    "targetFunctionName": "target_function",
    "relationKind": "kind",
}

#: The answer a relationship the caller may not create directly gets (REQ-434/1531): a request.
_QUEUED = "schema.relationship_request_queued"


def _refused(code: str, message: str, **params: Any) -> ApiError:
    return ApiError(400, code, message, **params)


def _settings(text: Any) -> dict[str, Any]:
    """The settings argument; null names none. An argument given as a setting is refused."""
    if text is None:
        return {}
    try:
        settings = json.loads(str(text))
    except json.JSONDecodeError as exc:
        raise _refused(
            "commands.relationship_argument_not_json",
            f"settings is not JSON: {exc.msg}",
            argument="settings",
        ) from None
    if not isinstance(settings, dict):
        raise _refused(
            "commands.relationship_argument_not_object",
            f"settings must be a JSON object, not {type(settings).__name__}",
            argument="settings",
        )
    for key in settings:
        if key in _ARGUMENTS:
            raise _refused(
                "commands.relationship_not_a_setting",
                f"{key} is not a setting: it is the {_ARGUMENTS[key]} argument",
                setting=key,
            )
    return settings


def _coerced(gql_type: Any, value: Any, argument: str) -> Any:
    """``value`` coerced against ``gql_type`` as the admin GraphQL endpoint coerces a variable;
    each problem refused by name."""
    from graphql import coerce_input_value

    errors: list[str] = []

    def on_error(path: list, _invalid: Any, error: Any) -> None:
        at = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)
        errors.append(f"{argument}{at}: {error.message}")

    coerced = coerce_input_value(value, gql_type, on_error)
    if errors:
        raise _refused(
            "commands.relationship_settings_refused", "; ".join(errors), argument=argument
        )
    return coerced


def _relationship_input(value: dict[str, Any]) -> Any:
    """``value`` (fields by GraphQL name) as the admin ``RelationshipInput``, read as the admin
    GraphQL endpoint reads the page's ``$input``."""
    from graphql import GraphQLNonNull
    from strawberry.types.arguments import convert_argument

    from provisa.api.admin.schema import admin_schema
    from provisa.api.admin.types import RelationshipInput

    gql_type = admin_schema._schema.get_type("RelationshipInput")  # pyright: ignore[reportPrivateUsage]
    coerced = _coerced(GraphQLNonNull(cast(Any, gql_type)), value, "settings")
    return convert_argument(
        coerced,
        RelationshipInput,
        admin_schema.schema_converter.scalar_registry,
        admin_schema.config,
    )


def _delete_inputs(settings: dict[str, Any]) -> dict[str, Any]:
    """A remove's settings as deleteRelationship's own arguments by Python name, each coerced
    against the mutation's argument type; an argument it does not take is refused by name."""
    from provisa.api.admin.schema import admin_schema

    schema = admin_schema._schema  # pyright: ignore[reportPrivateUsage]
    assert schema.mutation_type is not None
    args = schema.mutation_type.fields["deleteRelationship"].args
    taken = {k: v for k, v in args.items() if k != "id"}
    named: dict[str, Any] = {}
    for key, value in settings.items():
        if key not in taken:
            raise _refused(
                "commands.relationship_settings_refused",
                f"settings.{key}: deleteRelationship takes no input {key!r}; it takes "
                f"{sorted(taken)}",
                argument="settings",
            )
        named[_python_name(key)] = _coerced(taken[key].type, value, f"settings.{key}")
    return named


def _python_name(graphql_name: str) -> str:
    """A camelCase GraphQL argument name as the resolver's snake_case parameter."""
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in graphql_name)


def _virtual_name(row: dict) -> str:
    """A table's virtual name, as a relationship's save names it: its alias when it has one,
    else its table name (REQ-014, repositories/table.find_by_table_name)."""
    return row["table_name"] if row["alias"] is None else row["alias"]


async def _table_row(source_id: str, schema_name: str, table_name: str) -> dict | None:
    """The registered table at that address, or None."""
    from provisa.api.admin._table_ops import _get_pool
    from provisa.core.repositories import table as table_repo

    async with (await _get_pool()).acquire() as conn:
        return await table_repo.get_by_name(cast(Any, conn), source_id, schema_name, table_name)


async def _table_name(ref: str, argument: str) -> str:
    """The virtual name of the registered table at ``ref``, ``source_id.schema.table``."""
    parts = str(ref).split(".")
    if len(parts) != 3 or not all(parts):
        raise _refused(
            "commands.relationship_table_ref",
            f"{argument} {ref!r} is not a table address source_id.schema.table",
            argument=argument,
        )
    row = await _table_row(*parts)
    if row is None:
        raise ApiError(404, "schema.table_not_found", f"Table {ref!r} not found", table=ref)
    return _virtual_name(row)


def _text(value: str | None) -> str:
    """A stored optional text as the page's form holds it: absent is the empty string."""
    return "" if value is None else value


async def _stored(info: Any, rel_id: str) -> dict | None:
    """The relationship ``rel_id`` as the caller is shown it, or None when there is none or it
    joins a column the caller is not served (REQ-2152): ``values``, the input the page's edit form
    sends for it (RelationshipsPage formOf), and ``name`` and ``kind`` as stored."""
    from sqlalchemy import select

    from provisa.api.admin._table_ops import _get_pool
    from provisa.api.admin.read_rights import reader_for, relationship_readable
    from provisa.core.repositories import relationship as rel_repo
    from provisa.core.schema_org import registered_tables

    async with (await _get_pool()).acquire() as _conn:
        conn = cast(Any, _conn)
        if not await relationship_readable(conn, reader_for(info), rel_id):
            return None
        row = await rel_repo.get(conn, rel_id)
        assert row is not None  # relationship_readable is False for one that does not exist
        ids = {row[k] for k in ("source_table_id", "target_table_id", "via_table_id")} - {None}
        tables = (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.alias,
                    registered_tables.c.table_name,
                ).where(registered_tables.c.id.in_(ids))
            )
        ).fetchall()
    named = {t.id: _virtual_name(dict(t._mapping)) for t in tables}
    computed = row["target_function_name"] is not None
    values = {
        "id": row["id"],
        "sourceTableId": named[row["source_table_id"]],
        "targetTableId": "" if computed else named[row["target_table_id"]],
        "sourceColumn": row["source_column"],
        "targetColumn": "" if computed else row["target_column"],
        "cardinality": row["cardinality"],
        "materialize": row["materialize"],
        "refreshInterval": row["refresh_interval"],
        "targetFunctionName": row["target_function_name"],
        "functionArg": row["function_arg"] if computed else None,
        "alias": row["alias"],
        "graphqlAlias": row["graphql_alias"],
        "disableCypher": row["disable_cypher"],
        "sameEntity": row["same_entity"],
        # REQ-2371: a suggested kind is not the steward's pick; the form sends none until one is.
        "relationKind": row["relation_kind"] if row["relation_kind_confirmed"] else None,
        "viaTable": "" if row["via_table_id"] is None else named[row["via_table_id"]],
        # the page's form holds a junction's absent columns and label source as ""
        "viaSourceColumn": _text(row["via_source_column"]),
        "viaTargetColumn": _text(row["via_target_column"]),
        "viaTypeColumn": row["via_type_column"],
        "viaTypeValue": row["via_type_value"],
        "viaLabelSource": _text(row["via_label_source"]),
        "parameters": [{"parameter": p, "sourceColumn": c} for p, c in row["parameters"].items()],
    }
    return {"values": values, "name": row["cypher_type"], "kind": row["relation_kind"]}


async def _stored_or_refused(info: Any, rel_id: str) -> dict:
    held = await _stored(info, rel_id)
    if held is None:
        raise ApiError(
            404,
            "schema.relationship_not_found",
            f"Relationship {rel_id!r} not found",
            relationship=rel_id,
        )
    return held


async def _caller(state: Any, role: str) -> tuple[Any, Any]:
    """The caller's request, asked create_relationship as the Relationships page's create is,
    and the admin resolver ``info`` that carries it. A caller without the right is refused here:
    a command changes the model or says why not, and never queues a request in its place."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request

    request = await caller_request(state, role)
    require_capability_request(request, "create_relationship")
    return request, SimpleNamespace(context={"request": request})


async def _answered(info: Any, result: Any, rel_id: str, status: str, held: dict | None) -> list:
    """The mutation's result as the command's row; a refusal is refused by name, with the
    build's own message and code. ``held`` is the relationship as it stood before a remove; a
    create or update reads it back as stored, and a queued request has stored none."""
    if not result.success:
        raise ApiError(
            409,
            "commands.relationship_change_refused",
            result.message,
            relationship=rel_id,
            reason_code=result.code,
            reason=result.params,
        )
    if result.code == _QUEUED:
        status, held = "queued", {"name": None, "kind": None}
    elif held is None:
        held = await _stored_or_refused(info, rel_id)
    return [
        {
            "id": rel_id,
            "name": held["name"],
            "kind": held["kind"],
            "status": status,
            "message": client_text(result.message),
            "code": result.code,
        }
    ]


async def _named_ends(args: dict) -> dict[str, Any]:
    """The input fields the call's own arguments name, by GraphQL name; an argument given null
    names nothing."""
    given: dict[str, Any] = {}
    if args["source_table"] is not None:
        given["sourceTableId"] = await _table_name(args["source_table"], "source_table")
    if args["source_column"] is not None:
        given["sourceColumn"] = str(args["source_column"])
    if args["target_table"] is not None and args["target_function"] is not None:
        raise _refused(
            "commands.relationship_two_targets",
            "a relationship targets a table or a code resolver function, not both: give "
            "target_table or target_function",
        )
    if args["target_table"] is not None:
        given["targetTableId"] = await _table_name(args["target_table"], "target_table")
        given["targetFunctionName"] = None
        given["functionArg"] = None
    if args["target_column"] is not None:
        given["targetColumn"] = str(args["target_column"])
    if args["target_function"] is not None:
        given["targetFunctionName"] = str(args["target_function"])
        given["targetTableId"] = ""
        given["targetColumn"] = ""
    if args["kind"] is not None:
        given["relationKind"] = str(args["kind"])
    return given


async def create_relationship(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.create_relationship(name, source_table, source_column,
    target_table, target_column, kind, settings, target_function)``: the admin
    ``createRelationship``, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    settings = _settings(args["settings"])
    rel_id = str(args["name"])
    value = {**settings, "id": rel_id, **await _named_ends(args)}
    input = _relationship_input(value)
    result = await Mutation().create_relationship(info, input)  # pyright: ignore[reportCallIssue]
    return await _answered(info, result, rel_id, "created", None)


async def update_relationship(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.update_relationship(name, ...)``, the arguments as for
    ``create_relationship``: the admin ``updateRelationship`` of the stored relationship with
    what the call names changed, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    settings = _settings(args["settings"])
    rel_id = str(args["name"])
    held = await _stored_or_refused(info, rel_id)
    value = {**held["values"], **settings, **await _named_ends(args)}
    input = _relationship_input(value)
    result = await Mutation().update_relationship(info, input)  # pyright: ignore[reportCallIssue]
    return await _answered(info, result, rel_id, "updated", None)


async def remove_relationship(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.remove_relationship(name, settings)``: the admin
    ``deleteRelationship``, as the caller; one other objects rely on is refused as the page
    refuses it."""
    from provisa.api.admin.schema_mutation import Mutation

    _request, info = await _caller(state, role)
    inputs = _delete_inputs(_settings(args["settings"]))
    rel_id = str(args["name"])
    held = await _stored_or_refused(info, rel_id)
    result = await Mutation().delete_relationship(info, rel_id, **inputs)  # pyright: ignore[reportCallIssue]
    return await _answered(info, result, rel_id, "removed", held)
