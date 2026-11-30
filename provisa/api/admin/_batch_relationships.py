# Copyright (c) 2026 Kenneth Stott
# Canary: f137ab13-fcba-49fe-8e28-9d3bc098697c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Several relationships created in one action (REQ-1914: a batch of writes builds once).

Each relationship is created by createRelationship's own body, with the same rights, checks,
queued requests, refusals and owners as creating it alone, in a transaction of its own: there is
no second way to create a relationship. A relationship one of those checks refuses is answered by
its id, with what refused it, and the others are created. The schema is built once, after the last.
"""

# Requirements: REQ-019, REQ-1914

from __future__ import annotations

from typing import Any

from provisa.api.admin.types import MutationResult, RelationshipInput, RelationshipOutcome


async def create_relationships(
    info: Any, inputs: list[RelationshipInput]
) -> list[RelationshipOutcome]:
    """Each of ``inputs`` created by createRelationship's body, in order, and what each one
    answered. A refusal raised by its rights check is that relationship's answer, as a refusal
    returned is."""
    from provisa.api.admin.schema_mutation import (
        _save_relationship_as_caller,
        relationships_built_once,
    )

    outcomes: list[RelationshipOutcome] = []
    async with relationships_built_once():
        for input in inputs:
            try:
                result = await _save_relationship_as_caller(info, input, creating=True)
            except PermissionError as refused:
                result = MutationResult(success=False, message=str(refused))
            outcomes.append(RelationshipOutcome(id=input.id, result=result))
    return outcomes
