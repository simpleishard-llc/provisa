# Copyright (c) 2027 Kenneth Stott
# Canary: 3b9e51c7-60d4-4a8f-9127-c8f4e0a2d653
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the tests of a removed entity ask and check, on Trino and off it alike (REQ-2281)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def successor_term(entity: str, domain: str) -> dict[str, Any]:
    """The body of ``POST /admin/glossary/terms`` for the term that replaces ``entity``'s."""
    return {
        "name": f"{entity} successor",
        "definition": "What replaces it",
        "domains": [domain],
    }


def retirement(successor: int) -> dict[str, Any]:
    """The body of ``POST /admin/glossary/terms/{id}/retire`` for a term ``successor`` replaces."""
    return {"reason": "replaced", "successor": successor}


def views_reading(held: Mapping[str, Mapping[str, Any]], table: str) -> list[str]:
    """The entity views of ``held`` (``views.registered``) that read source table ``table``, under
    its source's id or the one a retired source is kept under. A view of ``held`` may be named for
    the table, as an entity of the table's own Class is: a read of that view, by its stored or its
    model name, is no read of the table."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
    from provisa.mv.view_inputs import table_refs

    own = {(row["schema_name"], name) for name, row in held.items()} | {
        (domain_to_sql_name(row["domain_id"]), apply_sql_name(row["alias"]))
        for row in held.values()
    }
    return [
        name
        for name, row in held.items()
        if any(table in ".".join(r) and r[-2:] not in own for r in table_refs(row["view_sql"]))
    ]
