# Copyright (c) 2026 Kenneth Stott
# Canary: b1f5c4ca-ba08-483a-9238-c0fa5bad2fa5
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The built-in OData code source's entry module (REQ-2192, REQ-2267).

:func:`provisa.odata_source.code_source.write_code` copies this file into a code source's code
directory beside its configuration (``odata_source.json``); it is not imported from here. It runs
under Provisa's own Python, so the reads it serves are Provisa's (provisa/odata_source), never a
second implementation.
"""

# Requirements: REQ-2192, REQ-2267
from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from pydantic import Field, create_model

from provisa_services import (
    Discovered,
    DiscoveredCommand,
    DiscoveredRelationship,
    DiscoveredTable,
    ReadContext,
)

__all__ = ["discover", "serve_command", "serve_table"]


@cache
def _plan() -> Any:  # a provisa.odata_source.code_source.Plan
    from provisa.odata_source.code_source import load_config, plan

    return plan(load_config(Path(__file__).parent))


def _field(name: str, edm: str, nullable: bool) -> tuple[Any, Any]:
    from provisa.odata_source.code_source import PYTHON_TYPE

    python = PYTHON_TYPE.get(edm, Any)  # a complex, enum or collection value is json
    if nullable or python is Any:
        return (python | None, Field(None, alias=name))
    return (python, Field(..., alias=name))


@cache
def _row(table_name: str) -> type:
    table = _plan().tables[table_name]
    fields: dict[str, Any] = {
        f"f{i}": _field(name, edm, nullable)
        for i, ((name, edm), nullable) in enumerate(zip(table.columns, table.nullable, strict=True))
    }
    return create_model(f"{table.name}_row", **fields)


@cache
def _key(table_name: str) -> type:
    """A row's key: its key columns, typed as the row types them."""
    table = _plan().tables[table_name]
    nullable = dict(zip((n for n, _ in table.columns), table.nullable, strict=True))
    edm = dict(table.columns)
    fields: dict[str, Any] = {
        f"k{i}": _field(k, edm[k], nullable[k]) for i, k in enumerate(table.key)
    }
    return create_model(f"{table.name}_key", **fields)


def _changes(table_name: str) -> type:
    """An update's changes: every column but the key, each optional."""
    table = _plan().tables[table_name]
    edm = dict(table.columns)
    fields: dict[str, Any] = {
        f"c{i}": _field(name, edm[name], True)
        for i, (name, _) in enumerate(table.columns)
        if name not in table.key
    }
    return create_model(f"{table.name}_changes", **fields)


def _commands(table: Any) -> list[DiscoveredCommand]:
    """The table's ticked writes, each a command bound to it (REQ-2100's binding by input type,
    its tag naming the table)."""
    from provisa.odata_source.code_source import command_name

    parameters = {
        "insert": lambda: create_model(
            f"insert_{table.name}_parameters", rows=(list[_row(table.name)], ...)
        ),
        "update": lambda: create_model(
            f"update_{table.name}_parameters",
            keys=(list[_key(table.name)], ...),
            changes=(_changes(table.name), ...),
        ),
        "delete": lambda: create_model(
            f"delete_{table.name}_parameters", keys=(list[_key(table.name)], ...)
        ),
    }
    return [
        DiscoveredCommand(
            command_name(op, table.name),
            parameters=parameters[op](),
            returns=int,
            description=f"OData {op} on {table.path}",
            binds=((op, table.name),),
        )
        for op in table.writes
    ]


def discover() -> Discovered:
    """The tables the source's URI offers, with their keys, the writes each takes as its
    commands, and the relationships its navigation properties state.

    @discover
    """
    plan = _plan()
    tables = [
        DiscoveredTable(t.name, row=_row(t.name), description=f"OData {t.path}", key=t.key)
        for t in plan.tables.values()
    ]
    commands = [c for t in plan.tables.values() for c in _commands(t)]
    relationships = [
        DiscoveredRelationship(
            r["name"],
            source_table=r["source_table"],
            source_column=r["source_column"],
            target_table=r["target_table"],
            target_column=r["target_column"],
            cardinality=r["cardinality"],
        )
        for r in plan.config["relationships"]
    ]
    return Discovered(
        tables=tables,
        commands=commands,
        relationships=relationships,
        table_handler=serve_table,
        command_handler=serve_command if commands else None,
    )


async def serve_table(name: str, inputs: dict, context: ReadContext) -> list[dict]:
    from provisa.odata_source.code_source import read_table

    return await read_table(_plan(), name, context)


async def serve_command(name: str, arguments: dict) -> int:
    from provisa.odata_source.code_source import write_rows

    return await write_rows(_plan(), name, arguments)
