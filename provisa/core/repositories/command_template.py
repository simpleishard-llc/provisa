# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0c8d37-e192-4b6f-93d4-7f1be82a640c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The output columns a command's template needs, held to those the command returns (REQ-2466)."""

# Requirements: REQ-2466

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.command_bindings import template_of
from provisa.core.models import queried_name
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables, table_columns
from provisa.core.void_command import is_void

if TYPE_CHECKING:
    from provisa.core.database import Connection


class TemplateColumnNotReturned(ValueError):
    """A command's template needs a column the command does not return."""

    def __init__(self, command: str, template: str, column: str) -> None:
        self.command = command
        self.template = template
        self.column = column
        super().__init__(
            f"command {command!r}: its template {template!r} needs the column {column!r}, which "
            "the command does not return"
        )


async def returned_columns(conn: "Connection", command: dict[str, Any]) -> set[str]:
    """The names the rows of ``command`` (its stored columns) carry, as it declares them: its
    output contract's, a statement's own, or those of the table whose rows it returns. Empty for a
    command that declares no columns."""
    from provisa.api.data.action_governance import contract_columns

    if is_void(command):
        return set()
    if command["impl_kind"] == "statement":
        from provisa.compiler.statement_contract import derive

        contract = derive(
            command["name"],
            command["binding"],
            command["arguments"],
            await table_repo.list_all(conn),
        )
        return {c["name"] for c in contract.outputs}
    declared = contract_columns(command)
    if declared is not None:
        return {queried_name(c) for c in declared}
    # ``schema.table``, or ``source.schema.table``.
    named = command["returns"].rsplit(".", 2)[-2:]
    if len(named) < 2:
        return set()
    schema, table = named
    held = await conn.execute_core(
        select(table_columns.c.column_name)
        .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
        .where(
            registered_tables.c.schema_name == schema,
            registered_tables.c.table_name == table,
            registered_tables.c.retired.is_(False),
            table_columns.c.retired.is_(False),
        )
    )
    return {row.column_name for row in held.fetchall()}


async def refuse_unreturned_column(conn: "Connection", command: dict[str, Any]) -> None:
    """Refuse ``command`` (its columns as they are being stored) when its template needs a column
    it does not return, naming the column."""
    template = template_of(command)
    if template is None:
        return
    returned = await returned_columns(conn, command)
    for column in template["columns"]:
        if column not in returned:
            raise TemplateColumnNotReturned(command["name"], template["name"], column)
