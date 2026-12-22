# Copyright (c) 2026 Kenneth Stott
# Canary: 527b50a1-93a1-43b1-b198-abaa123e3a84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""First compile, fix 5 (REQ-2403): a new statement's tree is copied only before a change and
written once for each use of its text. A stage handed a tree it owns changes it in place, and a
stage with nothing to change copies nothing. The text that runs is the text that was governed:
no stage writes into a tree that is kept.

Counted on whole statements only (a root ``Query`` or DML node); a write's own copy inside
sqlglot's generator is not counted as a copy."""

# Requirements: REQ-2403

from __future__ import annotations

import collections
from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.compiled_query_cache import digest_held
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.transpiler import pg_syntax
from provisa.transpiler.transpile import transpile
from tests.sql_text import statement_tree
from tests.unit.test_governed_plan_stages import _built, _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_req_913_view_stage_trees import reader  # noqa: F401

# A view the statements below never read: a model with views, as the demo's is.
_UNREAD_VIEW = {"sales.unread_view": "SELECT o.id FROM sales.orders o"}


@pytest.fixture
def stages(pipeline):  # noqa: F811
    """The one pipeline (``test_governed_plan_stages.pipeline``) over a model with a view the
    statements below never read."""
    pipeline.state.view_sql_map = dict(_UNREAD_VIEW)
    return pipeline


@pytest.fixture
def whole_work(monkeypatch):
    """Counts each copy and each write of a whole statement, by the stage that made it."""
    counted = SimpleNamespace(copies=collections.Counter(), writes=collections.Counter())
    real_copy, real_sql = exp.Expression.copy, exp.Expression.sql
    writing = [False]

    def _whole(node) -> bool:
        return node.parent is None and isinstance(node, (exp.Query, exp.DML))

    def _copy(self, *args, **kwargs):
        if _whole(self) and not writing[0]:
            counted.copies["copy"] += 1
        return real_copy(self, *args, **kwargs)

    def _sql(self, *args, **kwargs):
        if _whole(self):
            counted.writes["write"] += 1
        writing[0] = True
        try:
            return real_sql(self, *args, **kwargs)
        finally:
            writing[0] = False

    def start():
        monkeypatch.setattr(exp.Expression, "copy", _copy)
        monkeypatch.setattr(exp.Expression, "sql", _sql)

    counted.start = start
    return counted


# -- the stages, one at a time --------------------------------------------------------------------


def test_a_statement_calling_no_overlaps_is_lowered_without_a_copy():
    tree = sqlglot.parse_one("SELECT o.id FROM sales.orders AS o WHERE o.id = 1", read="postgres")
    assert pg_syntax.overlaps_restored(tree) is tree


def test_overlaps_is_still_written_as_postgresql_s_own_in_place():
    call = exp.Anonymous(this=pg_syntax.OVERLAPS, expressions=[exp.column(name) for name in "abcd"])
    tree = exp.select(exp.alias_(call, "v")).from_("t")
    restored = pg_syntax.overlaps_restored(tree)
    assert restored is tree
    assert 'pg_catalog."overlaps"(a, b, c, d)' in restored.sql(dialect="postgres")
    statement = (
        "SELECT overlaps('10:00'::time, '1 hour'::interval, '10:30'::time, '11:00'::time) AS v"
    )
    assert 'pg_catalog."overlaps"(' in transpile(statement, "postgres", generated=False)


def test_a_statement_reading_no_view_is_neither_expanded_nor_copied(monkeypatch, reader):  # noqa: F811
    """A model with views, a statement reading none of them: the semantic stage hands it back
    (``None``) and copies nothing, where it copied it twice only to drop both."""
    from provisa.compiler.sql_validator import READ
    from provisa.mv.view_read import semantic_trees

    state, gov = reader
    assert state.view_sql_map, "the model has a view"
    tree = statement_tree('SELECT id FROM "sales"."orders" LIMIT 5', READ)
    copies = []
    real_copy = exp.Expression.copy

    def _copy(self, *args, **kwargs):
        if self is tree:
            copies.append(self)
        return real_copy(self, *args, **kwargs)

    monkeypatch.setattr(exp.Expression, "copy", _copy)
    assert semantic_trees(tree, state.view_sql_map, state, gov) is None
    assert copies == [], "a statement reading no view was copied only to be dropped"


# -- a new statement, whole -----------------------------------------------------------------------

# What a new statement still costs in whole-statement work, by stage, on the DIRECT route with a
# view model it does not read. The budget only falls: each row names the fix that removes what is
# left beside the work it needs.
#
# raw SQL (pgwire, /data/sql): copies -- governance's own (1), the catalog lowering (1), the
# route's of the kept lowering (1), the source lowering (1), the source text's write (1); the
# shape digests of the front end and the route key (2, fix 2), the validation key (1, fix 10),
# the validator's case fold (1, fix 8). Writes -- the governed text (1), the kept lowering's text
# (1), the route's unchanged check (1), the transpile's mention text (1), the source text (1);
# the shape digests (2, fix 2) and the validation key (1, fix 10).
_RAW = {"copies": 9, "writes": 8}
# compiled (Cypher, GraphQL over Flight, gRPC, REST): the surface's tree copied once (1), then as
# above, its physical text read by the transpile in place of a write of its own; the compiled
# statement's own rendering when it is built (1); no front-end digest and no validation key.
_COMPILED = {"copies": 8, "writes": 7}


async def _new(stages, stage: str, sql: str):
    if stage == "raw":
        return await stages.mod._govern_and_route(sql, "analyst")
    built = _built(sql + " AND o.id = $1", [1])
    return await stages.mod._govern_and_route_compiled(
        built.pipeline_statement(), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


@pytest.mark.parametrize(("stage", "budget"), [("raw", _RAW), ("compiled", _COMPILED)])
async def test_a_new_statement_is_copied_and_written_within_its_budget(
    stages, whole_work, stage, budget
):
    # The first statement warms what any statement reads once (imports, the role's context).
    await _new(stages, stage, "SELECT o.id FROM sales.orders o WHERE o.id = 7")
    # A text's shape digest is held for the process: the one counted is derived here.
    digest_held.cache_clear()
    whole_work.start()
    await _new(stages, stage, "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = 9")
    copies, writes = whole_work.copies["copy"], whole_work.writes["write"]
    assert copies <= budget["copies"], f"{stage}: {copies} copies of the whole statement"
    assert writes <= budget["writes"], f"{stage}: {writes} writes of the whole statement"


@pytest.mark.parametrize("stage", ["raw", "compiled"])
async def test_the_text_that_runs_is_the_kept_statement_s_and_no_stage_writes_into_it(
    stages, stage
):
    """The kept source statement and the governed tree it was lowered from are unchanged by the
    request that kept them and by a repeat: what runs is the text of what was governed."""
    sql = "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = 9"
    first = await _new(stages, stage, sql)
    governed = first.governed_tree.sql(dialect="postgres")
    kept = first.direct.tree.sql(dialect="postgres")
    assert first.sql == first.direct.text()
    again = await _new(stages, stage, sql)
    assert again.sql == first.sql
    assert again.governed_tree.sql(dialect="postgres") == governed
    assert again.direct.tree.sql(dialect="postgres") == kept
