# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e4b81f2c-9a63-4d07-b5c8-2f71d0a9c356
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2426: the views whose definition a role is not shown, for the surfaces that answer a role
rather than a request's catalog scope -- lineage, and EXPLAIN on every protocol. The decision is
:class:`provisa.compiler.view_definition.DefinitionJudge`'s; this reads the role's served columns
(the compiled surface every schema read narrows to) and asks it."""

# Requirements: REQ-2426

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.compiler.view_definition import DefinitionJudge


def model_judge(state: Any) -> "DefinitionJudge":
    """The decision over this build's model: its registered tables, and the names the model-wide
    context gives them (``state.view_context``)."""
    from provisa.compiler.view_definition import DefinitionJudge

    model = state.view_context
    metas = {m.table_id: m for m in model.tables.values()}.values() if model is not None else ()
    return DefinitionJudge(state.tables, metas)


def withheld_views(state: Any, role_id: str | None) -> dict[int, str]:
    """Each view (by table id) of the model whose definition ``role_id`` is not shown, with why.
    No role reads nothing, so every view's definition is withheld from it."""
    from provisa.api.admin.served import served_columns_for

    served = served_columns_for(state, role_id)
    judge = model_judge(state)
    out: dict[int, str] = {}
    for table in state.tables:
        if not table.get("view_sql"):
            continue
        reason = judge.withheld(table["view_sql"], lambda i: served.get(i, set()))
        if reason is not None:
            out[int(table["id"])] = reason
    return out


def refuse_withheld_explain(state: Any, role_id: str | None, table_ids: Iterable[int]) -> None:
    """Refuse an EXPLAIN of a statement reading a view whose definition ``role_id`` is not shown:
    the plan of a view's read is its definition, expanded (REQ-2426). The statement itself still
    runs; only its plan is not described."""
    read = set(table_ids)
    if not read:
        return
    withheld = withheld_views(state, role_id)
    for table_id in sorted(read & set(withheld)):
        raise PermissionError(withheld[table_id])
