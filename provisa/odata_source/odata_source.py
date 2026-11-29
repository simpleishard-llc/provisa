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

from provisa_services import Discovered, DiscoveredRelationship, DiscoveredTable, ReadContext

__all__ = ["discover", "serve_table"]


@cache
def _plan() -> Any:  # a provisa.odata_source.code_source.Plan
    from provisa.odata_source.code_source import load_config, plan

    return plan(load_config(Path(__file__).parent))


def _row(table: Any) -> type:
    from provisa.odata_source.code_source import PYTHON_TYPE

    fields = {}
    for i, ((name, edm), nullable) in enumerate(zip(table.columns, table.nullable, strict=True)):
        python = PYTHON_TYPE.get(edm, Any)  # a complex, enum or collection value is json
        if nullable or python is Any:
            fields[f"f{i}"] = (python | None, Field(None, alias=name))
        else:
            fields[f"f{i}"] = (python, Field(..., alias=name))
    return create_model(f"{table.name}_row", **fields)


def discover() -> Discovered:
    """The tables the source's URI offers, with their keys, and the relationships its
    navigation properties state.

    @discover
    """
    plan = _plan()
    tables = [
        DiscoveredTable(t.name, row=_row(t), description=f"OData {t.path}", key=t.key)
        for t in plan.tables.values()
    ]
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
    return Discovered(tables=tables, relationships=relationships, table_handler=serve_table)


async def serve_table(name: str, inputs: dict, context: ReadContext) -> list[dict]:
    from provisa.odata_source.code_source import read_table

    return await read_table(_plan(), name, context)
