# Copyright (c) 2026 Kenneth Stott
# Canary: 5e9a3d17-b82c-4f40-9c6e-0a4d7b1f28c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The built-in Power BI code source's entry module (REQ-2495, REQ-2267).

:func:`provisa.powerbi.code_source.write_code` copies this file into a code source's code
directory beside its configuration (``powerbi_source.json``); it is not imported from here. It runs
under Provisa's own Python, so the reads it serves are Provisa's (provisa/powerbi), never a second
implementation.
"""

# Requirements: REQ-2495, REQ-2267
from __future__ import annotations

import datetime
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import Field, create_model

from provisa_services import Discovered, DiscoveredRelationship, DiscoveredTable, ReadContext

__all__ = ["discover", "serve_table"]

_PYTHON = {"str": str, "bool": bool, "datetime": datetime.datetime}


@cache
def _config() -> dict:
    from provisa.powerbi.code_source import load_config

    return load_config(Path(__file__).parent)


@cache
def _row(table_name: str) -> type:
    from provisa.powerbi.scan import TABLES

    columns, _key = TABLES[table_name]
    fields: dict[str, Any] = {
        f"f{i}": (_PYTHON[kind] | None, Field(None, alias=name))
        for i, (name, kind) in enumerate(columns)
    }
    return create_model(f"{table_name}_row", **fields)


def discover() -> Discovered:
    """The Power BI tables, each with its key, and the relationships between them.

    @discover
    """
    from provisa.powerbi.scan import RELATIONSHIPS, TABLES

    tables = [
        DiscoveredTable(name, row=_row(name), description=f"Power BI {name}", key=key)
        for name, (_columns, key) in TABLES.items()
    ]
    relationships = [
        DiscoveredRelationship(
            name,
            source_table=source,
            source_column=source_column,
            target_table=target,
            target_column=target_column,
            cardinality="many-to-one",
        )
        for name, source, source_column, target, target_column in RELATIONSHIPS
    ]
    return Discovered(tables=tables, relationships=relationships, table_handler=serve_table)


async def serve_table(name: str, inputs: dict, context: ReadContext) -> list[dict]:
    from provisa.powerbi.code_source import read_table

    return await read_table(_config(), name)
