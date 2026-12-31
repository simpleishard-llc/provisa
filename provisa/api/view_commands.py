# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1c0e-9a7d-4e25-b8c4-5d2e71a09f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Views created, changed and removed as system commands (REQ-2447).

``CALL provisa.create_view(name, domain, sql, description, columns)``,
``provisa.update_view(name, domain, sql, description, columns)`` and ``provisa.remove_view(name)``
are model edits, not DDL. Each is a built-in (core/system_commands.yaml) called on every protocol
through the one command invocation, which admits the caller by the command's grant first. Inside,
the caller is asked create_view, and the change is the admin mutation the Views page's save sends
(``registerTable``, ``updateTable``, ``deleteTable``), run as the caller
(:func:`provisa.api.data_change_commands.caller_request`). So every check the page's save runs
runs here -- the SQL refused for a write in its definition, a table read outside the caller's
domains, a column whose type cannot be settled, a name another table holds -- and a change it
would refuse is refused by name before anything is stored.

A view is addressed as the page registers it: source ``__derived__``, schema ``views``, table and
alias ``name``. ``sql`` is its SELECT over the semantic tables; ``columns``, a JSON list of
``ColumnInput`` objects by their GraphQL names (``name``, ``visibleTo``, ``description``,
``alias``, ``masks``, ...), is optional: none given, the save reads them from the SQL as the page
does. A command offers no materialized-view option: a view it makes is computed on read, and
materializing one is a choice on the Views page. An update starts from the view as stored, as the
page's editor does, and changes only what the call names. Each answers one row: name, domain,
status (created, updated, removed or queued), and the build's own message and code.
"""

# Requirements: REQ-2447, REQ-1008, REQ-1327, REQ-1531

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from provisa.api import table_commands
from provisa.api.admin.materialize_right import REQUEST_QUEUED
from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID

#: The schema the Views page registers a view in (SqlPage handleSaveView, ViewDefinitionForm).
VIEWS_SCHEMA = "views"

#: The answer a view the caller may not create directly gets (REQ-434/1531): a request.
_QUEUED = REQUEST_QUEUED


def _address(name: Any) -> dict[str, str]:
    """The table-command address of the view ``name``."""
    return {"source_id": DERIVED_SOURCE_ID, "schema_name": VIEWS_SCHEMA, "table_name": str(name)}


async def _caller(state: Any, role: str) -> Any:
    """The caller's request, asked create_view, and the admin resolver ``info`` that carries it.
    A caller without the right is refused here: a command changes the model or says why not, and
    never queues a request in its place."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request

    request = await caller_request(state, role)
    require_capability_request(request, "create_view")
    return request, SimpleNamespace(context={"request": request})


def _answered(result: Any, name: str, domain: str | None, status: str) -> list[dict]:
    """The mutation's result as the command's row; a refusal is refused by name, with the
    build's own message and code."""
    if not result.success:
        raise ApiError(
            409,
            "commands.view_change_refused",
            result.message,
            view=name,
            reason_code=result.code,
            reason=result.params,
        )
    return [
        {
            "name": name,
            "domain": domain,
            "status": "queued" if result.code == _QUEUED else status,
            "message": client_text(result.message),
            "code": result.code,
        }
    ]


def _columns(text: Any) -> list[Any]:
    return [] if text is None else table_commands._columns(text)  # pyright: ignore[reportPrivateUsage]


async def register_view(
    info: Any,
    name: str,
    domain: str,
    sql: str,
    *,
    description: str | None = None,
    columns: list[Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> list[dict]:
    """The one save that creates a view: the admin ``registerTable`` the Views page's save sends,
    as the caller ``info`` carries. ``settings``: other settings the same save gives it, by their
    ``TableInput`` names (REQ-2371: the MDM mapping mark)."""
    from provisa.api.admin.schema_mutation import Mutation

    value: dict[str, Any] = {
        "sourceId": DERIVED_SOURCE_ID,
        "schemaName": VIEWS_SCHEMA,
        "tableName": name,
        "alias": name,
        "domainId": domain,
        "viewSql": sql,
        "columns": columns or [],
        **(settings or {}),
    }
    if description is not None:
        value["description"] = description
    table_input = table_commands._admin_input("TableInput", value, "columns")  # pyright: ignore[reportPrivateUsage]
    result = await Mutation().register_table(info, table_input)  # pyright: ignore[reportCallIssue]
    return _answered(result, name, domain, "created")


async def create_view(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.create_view(name, domain, sql, description, columns)``: the admin
    ``registerTable`` the Views page's save sends, as the caller."""
    _request, info = await _caller(state, role)
    return await register_view(
        info,
        str(args["name"]),
        str(args["domain"]),
        str(args["sql"]),
        description=None if args["description"] is None else str(args["description"]),
        columns=_columns(args["columns"]),
    )


async def _stored_view(request: Any, name: str) -> tuple[int, Any]:
    """The view's id and the ``TableInput`` the page's editor starts from; refused by name when
    no view of that name is registered."""
    address = _address(name)
    held = await table_commands._stored(  # pyright: ignore[reportPrivateUsage]
        request, address["source_id"], address["schema_name"], address["table_name"]
    )
    if held is None:
        raise ApiError(404, "schema.view_not_found", f"View {name!r} not found", view=name)
    return held


async def update_view(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.update_view(name, domain, sql, description, columns)``: the admin
    ``updateTable`` of the stored view with what the call names changed, as the caller."""
    from provisa.api.admin.schema_mutation import Mutation

    request, info = await _caller(state, role)
    name = str(args["name"])
    columns = None if args["columns"] is None else _columns(args["columns"])
    _view_id, edited = await _stored_view(request, name)
    if args["domain"] is not None:
        edited.domain_id = str(args["domain"])
    if args["sql"] is not None:
        edited.view_sql = str(args["sql"])
    if args["description"] is not None:
        edited.description = str(args["description"])
    if columns is not None:
        table_commands._changed_columns(edited, columns)  # pyright: ignore[reportPrivateUsage]
    result = await Mutation().update_table(info, edited)  # pyright: ignore[reportCallIssue]
    return _answered(result, name, edited.domain_id, "updated")


async def remove_view(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.remove_view(name)``: the admin ``deleteTable`` of the view, as the
    caller; a view others depend on is refused as the page refuses it."""
    from provisa.api.admin.schema_mutation import Mutation

    request, info = await _caller(state, role)
    name = str(args["name"])
    view_id, edited = await _stored_view(request, name)
    result = await Mutation().delete_table(info, view_id)  # pyright: ignore[reportCallIssue]
    return _answered(result, name, edited.domain_id, "removed")
