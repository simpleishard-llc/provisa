# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2c4f17-9a6d-4b33-b1e8-7d05c2a9f361
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Snowflake source's Dynamic Tables and Tasks (REQ-2230).

A schema's Dynamic Tables are read with SHOW, which also gives the statement that created each
one. What can be run on them is offered object by object, so a command is one operation on one
object and a role holding it holds nothing else: refreshing, suspending and resuming a Dynamic
Table, executing, suspending and resuming a Task. An operation is named ``<verb>.<object>``.

Each statement names its object as an identifier, and only an object SHOW has just listed is run.
"""

# Requirements: REQ-2230

from __future__ import annotations

from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.executor.result import QueryResult
from provisa.transpiler.catalog_writers import OBJECT_OPERATIONS, ObjectOperation

SNOWFLAKE = "snowflake"

_DYNAMIC_TABLE_STATEMENTS = (
    "refresh_dynamic_table",
    "suspend_dynamic_table",
    "resume_dynamic_table",
)
_TASK_STATEMENTS = ("execute_task", "suspend_task", "resume_task")
_STATEMENTS = OBJECT_OPERATIONS


@dataclass(frozen=True)
class DynamicTable:
    name: str
    comment: str | None
    #: The statement that created it, as Snowflake reports it.
    definition: str | None


def names_operation(function_name: str) -> bool:
    """Whether ``function_name`` is written as an operation of this module, not a routine."""
    verb, dot, _ = function_name.partition(".")
    return bool(dot) and verb in _STATEMENTS


def _operation(schema_name: str, operation: str) -> ObjectOperation:
    verb, _, name = operation.partition(".")
    if verb not in _STATEMENTS:
        raise KeyError(verb)  # an operation this module does not offer
    table = exp.Table(
        this=exp.to_identifier(name, quoted=True),
        db=exp.to_identifier(schema_name, quoted=True),
    )
    return ObjectOperation(this=table, verb=exp.Literal.string(verb))


def _statement(schema_name: str, operation: str) -> str:
    """The statement ``operation`` runs, as the one render writes it (what a command shows)."""
    from provisa.transpiler.transpile import Lowered

    return Lowered(_operation(schema_name, operation), SNOWFLAKE, dictionary=True).text()


async def _execute(pool, source_id: str, statement: exp.Expr, operation: str) -> QueryResult:
    """Run ``statement`` (a node written by the one render, ``catalog_read``); a statement
    Snowflake refuses comes back as it stated it."""
    from provisa.executor.drivers.snowflake import connector_error
    from provisa.executor.source_operation import _refused
    from provisa.transpiler.catalog_read import catalog_read

    try:
        return await pool.execute(source_id, catalog_read(pool, source_id, statement))
    except connector_error() as exc:
        raise _refused(source_id, operation, None, str(exc)) from exc


async def _show(pool, source_id: str, what: str, schema_name: str) -> list[dict]:
    """Each object of a SHOW statement, its columns by lower-case name."""
    show = exp.Show(
        this=what, scope_kind="SCHEMA", scope=exp.to_identifier(schema_name, quoted=True)
    )
    result = await _execute(pool, source_id, show, f"SHOW {what}")
    names = [c.lower() for c in result.column_names]
    return [dict(zip(names, row, strict=True)) for row in result.rows]


async def dynamic_tables(pool, source_id: str, schema_name: str) -> list[DynamicTable]:
    """The Dynamic Tables of ``schema_name``."""
    return [
        DynamicTable(name=row["name"], comment=row.get("comment") or None, definition=row["text"])
        for row in await _show(pool, source_id, "DYNAMIC TABLES", schema_name)
    ]


async def operations(pool, source_id: str, schema_name: str) -> list[tuple[str, str]]:
    """Every operation ``schema_name`` offers, as (operation name, the statement it runs)."""
    tables = await dynamic_tables(pool, source_id, schema_name)
    tasks = await _show(pool, source_id, "TASKS", schema_name)
    names = [
        *(f"{verb}.{t.name}" for t in tables for verb in _DYNAMIC_TABLE_STATEMENTS),
        *(f"{verb}.{t['name']}" for t in tasks for verb in _TASK_STATEMENTS),
    ]
    return [(name, _statement(schema_name, name)) for name in names]


async def run(pool, source_id: str, schema_name: str, operation: str) -> list[dict]:
    """Run ``operation`` on the source's connection, its answer as the rows a command returns."""
    from provisa.executor.serialize import result_records

    statement = _operation(schema_name, operation)
    return result_records(await _execute(pool, source_id, statement, operation))
