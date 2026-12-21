# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3d9e1b74-6a2f-4c85-b0e7-91f4c2a8d5e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039, REQ-1942, REQ-2131: what a statement cut out of a governed one reads.

- A mutation kept in a Reversible environment's change log, led by WITH, reads its rows over the
  statement's own CTEs.
- A staged CTE joined to a registered table -- which governance reads as a derived relation -- is
  read restricted to the keys that relation yields; one joined to a relation that reads the
  statement's own CTE is read whole.
- A staged column read from a CTE is never typed from a registered table of the CTE's name."""

# Requirements: REQ-039, REQ-1942, REQ-2131

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import sqlglot.expressions as exp

from provisa.codesource.columns_stage import stage_columns
from provisa.core import env_changes, environments, request_context
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline, own_statement
from provisa.pgwire.kept_mutations import KeptMutation, keep
from tests.unit.test_split_read_governed import (  # noqa: F401  (fixtures)
    _NEAR,
    _answers,
    _stage_reads,
    model,
    routed,
)

# --- a kept mutation led by WITH ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "WITH c AS (SELECT 9 AS id, 'own' AS name) "
        "INSERT INTO s.near (id, name) SELECT c.id, c.name FROM c",
        "WITH c AS (SELECT 9 AS id, 'own' AS name), w AS (INSERT INTO s.near (id, name) "
        "SELECT c.id, c.name FROM c RETURNING id) SELECT id FROM w",
        "WITH w AS (WITH c AS (SELECT 9 AS id, 'own' AS name) INSERT INTO s.near (id, name) "
        "SELECT c.id, c.name FROM c RETURNING id) SELECT id FROM w",
    ],
)
async def test_a_kept_insert_led_by_with_reads_its_rows_over_the_statements_ctes(
    model,  # noqa: F811
    monkeypatch,
    sql,
):
    governed = await _pipeline.govern_statement(sql, "analyst")
    reads: list[exp.Expr] = []

    async def _govern(tree, role_id, *, params=None, approved=False):
        reads.append(tree.copy())
        return SimpleNamespace()

    async def _execute(plan, state):
        return QueryResult(rows=_answers(reads[-1].copy()), column_names=["id", "name"])

    kept: list[tuple[str, list]] = []

    async def _keep(conn, schema, table_id, types, op, rows, *, by):
        kept.append((op, rows))
        return len(rows)

    @asynccontextmanager
    async def _acquire():
        yield object()

    monkeypatch.setattr(own_statement, "govern_own_statement", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(environments, "org_schema", lambda org, env: "org_env")
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")
    model.tenant_db = SimpleNamespace(
        acquire=_acquire, capabilities=SimpleNamespace(dialect="postgresql")
    )
    model._active_runtime = lambda: SimpleNamespace(kept={_NEAR})
    tree = _pipeline._kept_write(governed)
    result = await keep(KeptMutation(tree, _NEAR, "analyst", None), model)
    assert kept == [("upsert", [{"id": 9, "name": "own"}])]
    assert result.rowcount == 1


# --- a staged CTE joined to a registered table ----------------------------------------------------

_STAGED = "WITH c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) SELECT c.id FROM c "


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "keys"),
    [
        # the key read is first: the governed relation's keys, its row filter applied
        (_STAGED + "JOIN s.people AS p ON p.id = c.id", [(1,)]),
        (_STAGED + "JOIN people AS p ON p.id = c.id", [(1,)]),
        (_STAGED + "JOIN s.zones AS p ON p.id = c.id AND p.name = 'b'", [(2,)]),
        (_STAGED + "WHERE EXISTS (SELECT 1 FROM people AS p WHERE p.id = c.id)", [(1,)]),
    ],
)
async def test_a_stage_joined_to_a_registered_table_is_read_by_its_keys(
    model,  # noqa: F811
    routed,  # noqa: F811
    sql,
    keys,
):
    plan = await _pipeline._govern_and_route(sql, "analyst")
    (stage,) = plan.staged.staged.stages
    assert stage.key_read_tree is not None, stage.classified
    assert _answers(await _stage_reads(sql, model, routed)) == keys


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "WITH people AS (SELECT 7 AS id), c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) "
        "SELECT c.id FROM c JOIN (SELECT id FROM people) AS p ON p.id = c.id",
        "WITH people AS (SELECT 7 AS id), c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) "
        "SELECT c.id FROM c WHERE EXISTS (SELECT 1 FROM (SELECT id FROM people) AS p "
        "WHERE p.id = c.id)",
        # a derived table correlated to the statement's CTE has no read of its own
        _STAGED + "WHERE EXISTS (SELECT 1 FROM (SELECT z2.id FROM s.zones AS z2 "
        "WHERE z2.id = c.id) AS p WHERE p.id = c.id)",
    ],
)
async def test_a_stage_joined_to_a_relation_reading_the_cte_is_read_whole(
    model,  # noqa: F811
    routed,  # noqa: F811
    sql,
):
    plan = await _pipeline._govern_and_route(sql, "analyst")
    (stage,) = plan.staged.staged.stages
    assert stage.key_read_tree is None
    assert _answers(await _stage_reads(sql, model, routed)) == [(1, 1), (2, 2)]


# --- a staged column read from a CTE --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "WITH zones AS (SELECT 'x' AS name UNION ALL SELECT 'y'), "
        "c AS (SELECT z.name, enrich(z.name) FROM zones AS z) SELECT * FROM c",
        "WITH zones AS (SELECT 'x' AS name UNION ALL SELECT 'y'), "
        "c AS (SELECT name, enrich(name) FROM zones) SELECT * FROM c",
    ],
)
async def test_a_union_ctes_column_is_never_typed_from_the_table_of_its_name(
    model,  # noqa: F811
    routed,  # noqa: F811
    sql,
):
    plan = await _pipeline._govern_and_route(sql, "analyst")
    (stage,) = plan.staged.staged.stages
    asked: list[str] = []

    def table_types(ref: str):
        asked.append(ref)
        return {"id": "integer", "name": "varchar"}

    with pytest.raises(ValueError, match="'name' .* no type the model declares"):
        stage_columns(stage.body_tree, table_types, model.column_transforms)
    assert asked == []
