# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1f6be2-52a4-4a0e-b6f3-7d9e30a1c548
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An opted-in read whose rows Provisa computes once they are read (a column transform, REQ-2131;
an ``embed()`` of rows, REQ-2002) is kept by the response cache as its answer, never as what the
source gave (REQ-1897): a repeat answers what the first did, and no other statement is answered by
it. A plan the cache answers says what the full path's says (REQ-2404)."""

# Requirements: REQ-1897, REQ-2131, REQ-2002, REQ-2404

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.executor.result import QueryResult
from provisa.transpiler.router import Route
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_cache_before_route import _CACHED, _raw, pipe  # noqa: F401
from tests.unit.test_embed_fn import _Provider, _registry

pytestmark = pytest.mark.asyncio

_TEXTS = [(1, "east"), (2, "north")]


class _Rows(_Source):
    """The source: the texts, under the names the statement it was sent gives them."""

    async def execute_native(self, pools, source_id, statement, span_attrs=None):
        import sqlglot

        self.statements.append((source_id, statement.text, list(statement.values)))
        names = sqlglot.parse_one(statement.text, read="postgres").named_selects
        return QueryResult(rows=list(_TEXTS), column_names=names, column_types=["int4", "text"])


@pytest.fixture
def computed(pipe, monkeypatch):  # noqa: F811
    """The pipeline, with a model to embed with and two column transforms."""
    from provisa.codesource import columns

    pipe.state.tables[0]["columns"].append(
        {"column_name": "note", "data_type": "varchar", "visible_to": ["analyst"]}
    )
    pipe.state.federation_engine = _Rows(lambda _sql, _params: [])
    pipe.provider = _Provider()
    monkeypatch.setattr(pipe.mod, "vector_registry", AsyncMock(return_value=_registry()))
    monkeypatch.setattr(pipe.mod, "embedding_provider", lambda _m: pipe.provider)

    pipe.state.column_transforms = {
        name: {
            "name": name,
            "function_name": name,
            "source_id": "code",
            "arguments": [{"name": "v", "type": "text"}],
            "output_columns": [{"name": "made", "type": "text"}],
        }
        for name in ("louder", "quieter")
    }

    class _Worker:
        def columns(self, function, batch, names, *, schema):
            made = {"louder": str.upper, "quieter": lambda v: f"({v})"}[function]
            return [{"made": made(value)} for value in batch[0]]

    async def prepared(_state, _source_id, _versions):
        return SimpleNamespace(manifest=None, workers=2, worker=lambda _slot: _Worker())

    monkeypatch.setattr(columns, "_prepared", prepared)
    monkeypatch.setattr(
        columns,
        "_columns_export",
        lambda _manifest, _function: SimpleNamespace(parameters=[SimpleNamespace(name="v")]),
    )
    monkeypatch.setattr("provisa.codesource.arrow_rows.row_schema", lambda _m, _e: None)
    monkeypatch.setattr("provisa.codesource.arrow_rows.schema_text", lambda _s: "s")
    monkeypatch.setattr("provisa.api.data.action_exec.admit_command", lambda *_a: {})
    return pipe


def _asked(item: str) -> str:
    return f"-- @provisa cache=true\nSELECT o.id, {item} FROM sales.orders o"


_EMBED, _TEXT = _asked("embed('mini', o.note) AS vec"), _asked("o.note AS vec")
_LOUDER, _QUIETER = _asked("louder(o.note)"), _asked("quieter(o.note)")
_ANSWERS: dict[str, list[tuple[Any, ...]]] = {
    _EMBED: [(1, [4.0, 1.0, 0.0]), (2, [5.0, 1.0, 0.0])],
    _TEXT: _TEXTS,
    _LOUDER: [(1, "EAST"), (2, "NORTH")],
    _QUIETER: [(1, "(east)"), (2, "(north)")],
}


async def _ask(p, sql: str):
    plan, result = await _raw(p, sql, None)
    rows = [tuple(list(v) if isinstance(v, (list, tuple)) else v for v in r) for r in result.rows]
    return plan, (rows, result.column_names)


@pytest.mark.parametrize("sql", [_EMBED, _LOUDER], ids=["embed", "column transform"])
async def test_a_repeat_answers_what_the_first_did(computed, sql):
    plan, first = await _ask(computed, sql)
    assert plan.route == Route.DIRECT
    assert first[0] == _ANSWERS[sql]
    for _ in range(3):
        plan, again = await _ask(computed, sql)
        assert plan.route == Route.CACHE
        assert again == first
    assert len(computed.state.federation_engine.statements) == 1
    assert len(computed.provider.batches) <= 1


@pytest.mark.parametrize("sql", [_EMBED, _LOUDER], ids=["embed", "column transform"])
async def test_an_entry_found_as_the_plan_runs_is_the_answer_whole(computed, sql):
    """Another request kept it between this one's planning and its run: its rows are computed
    already."""
    late = await computed.mod._govern_and_route(sql, "analyst")
    _, first = await _ask(computed, sql)
    result = await computed.mod._execute_plan(late, computed.state)
    assert result.cache_entry is not None
    assert ([tuple(r) for r in result.rows], result.column_names) == first


@pytest.mark.parametrize(
    "pair",
    [(_EMBED, _TEXT), (_TEXT, _EMBED), (_LOUDER, _QUIETER)],
    ids=["embed, its text", "text, its embedding", "two transforms"],
)
async def test_no_other_statement_is_answered_by_it(computed, pair):
    """Both of a pair read the same texts under the same names from the source."""
    for _ in range(3):
        for sql in pair:
            assert (await _ask(computed, sql))[1][0] == _ANSWERS[sql]


@pytest.mark.parametrize("sql", [_EMBED, _LOUDER, _CACHED], ids=["embed", "transform", "bound"])
async def test_a_pre_keyed_plan_says_what_the_statements_own_does(computed, sql):
    params = [7] if sql == _CACHED else None
    governed = await computed.mod.govern_statement(sql, "analyst")
    await _raw(computed, sql, params)
    plan, _ = await _raw(computed, sql, params)
    assert plan.route == Route.CACHE
    assert plan.row_limit == governed.gov_ctx.row_limit
    assert plan.row_limit is not None
    assert plan.list_limit == governed.gov_ctx.list_limit
    assert (plan.embedded is not None) == (sql == _EMBED)
    assert (plan.columns is not None) == (sql == _LOUDER)
    assert plan.shared
