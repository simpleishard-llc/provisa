# Copyright (c) 2026 Kenneth Stott
# Canary: c04a1b8c-fd15-47ed-adb0-61bf225ce356
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled pipeline entry governs a built tree as it governs the same statement read (REQ-913).

The Cypher translator builds each FROM item with SQLGlot's ``alias_``, which holds a relation's
alias as a bare Identifier where a parse of the same text holds a TableAlias. Before REQ-913 the
translator's tree was written as text and the pipeline parsed it back, so governance only ever
saw the parsed shape; now the pipeline takes the tree itself. Governing a column qualified by
such an alias failed inside stage 2 (``'str' object has no attribute 'quoted'``), which refused
every Cypher read in a session -- the TCK's ``MATCH (n) RETURN id(n) AS id, n`` included.
"""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.compiler.params import entry_statement
from tests.unit.test_raw_sql_column_governance import _ORDERS_TABLE_DICT, _fake_pipeline_state


def _built() -> exp.Expr:
    """``SELECT o.id, o.region FROM orders AS o`` as the Cypher translator builds it."""
    relation = exp.alias_(exp.to_table("orders"), "o")
    assert isinstance(relation.args["alias"], exp.Identifier)  # the built shape, not a parse's
    statement = exp.select(exp.column("id", "o"), exp.column("region", "o")).from_(relation)
    return statement


async def test_a_column_qualified_by_a_built_relation_alias_is_governed(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    state = _fake_pipeline_state(tables=[_ORDERS_TABLE_DICT])
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline._govern_compiled(
        entry_statement(_built(), []),
        "analyst",
        state,
        state.surfaces["analyst"],
        {},
        sdl_joins=False,
    )
    assert "'***'" in governed.governed_sql  # the analyst's mask on region


async def test_the_surface_keeps_its_built_statement(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    state = _fake_pipeline_state(tables=[_ORDERS_TABLE_DICT])
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    statement = _built()
    await _pipeline._govern_compiled(
        entry_statement(statement, []),
        "analyst",
        state,
        state.surfaces["analyst"],
        {},
        sdl_joins=False,
    )
    # Governed on a copy: the surface's kept translation is not rewritten.
    assert isinstance(statement.find(exp.Table).args["alias"], exp.Identifier)
