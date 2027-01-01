# Copyright (c) 2026 Kenneth Stott
# Canary: 148cff33-40b6-4507-bfd0-2fe6068769d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The term relationship types a model is offered, by Polly's tools and the MCP server's alike: the
fixed list with what each type says, from the one place both are kept
(:data:`provisa.core.glossary.TERM_EDGE_MEANINGS`).
"""

# Requirements: REQ-1387, REQ-1835

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from provisa.core.glossary import TERM_EDGE_MEANINGS, TERM_EDGE_TYPES

_MEANING = (
    "With X the term_id and Y the to_term_id: "
    + "; ".join(f"{name}: {meaning}" for name, meaning in TERM_EDGE_MEANINGS.items())
    + ". RELATED_TO only when no other fits."
)

#: The type of an existing edge, to name it.
NAME: dict[str, Any] = {"type": "string", "enum": list(TERM_EDGE_TYPES)}
#: The type of an edge to add, to choose it.
CHOICE: dict[str, Any] = {**NAME, "description": _MEANING}

# The same on the MCP server, whose schemas are read from the tools' annotations. A name that is no
# type is refused by the repository, which names them all.
EdgeTypeName = Annotated[str, Field(json_schema_extra={"enum": list(TERM_EDGE_TYPES)})]
EdgeType = Annotated[
    str, Field(description=_MEANING, json_schema_extra={"enum": list(TERM_EDGE_TYPES)})
]
