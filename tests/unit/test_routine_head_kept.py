# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c8e2a-7b41-4d96-a3e8-c21b9f6d04e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino statement holding a geometric form defines its routines at its head (REQ-2171): each
step that rewrites the statement, or wraps it in parentheses, keeps that head in front of the
statement Trino reads, for Trino takes no routine definition inside parentheses."""

# Requirements: REQ-2171

from __future__ import annotations

from types import SimpleNamespace

import re

import pytest
import sqlglot

from datetime import datetime

import sqlglot.expressions as exp

from provisa.mv.bitemporal import (
    MODE_DELTA,
    BitemporalSpec,
    append_trees,
    create_tree,
    timestamp_node,
)
from provisa.mv.refresh import _probe_source_count
from provisa.mv.store_shape import output_columns, shape_probe
from provisa.transpiler import pg_forms_geometric as geometric
from provisa.transpiler.pg_forms_geometric import RoutinesHead, around, routines_apart
from provisa.transpiler.transpile import transpile, transpile_to_trino, trino_lowered, written
from tests.helpers import RendersTrees

_CLOSE_SB = "SELECT close_sb('[(1,2),(3,4)]'::lseg, '(5,5),(0,0)'::box) AS v"
_SQL = transpile(_CLOSE_SB, "trino", generated=False)
_HEAD, _STATEMENT = routines_apart(_SQL)
#: The same statement as the Trino backend's physical tree, headed by its writer node (REQ-913).
_TREE = RoutinesHead(this=trino_lowered(_CLOSE_SB, generated=False, utc_wall={}))
_TREE_HEAD, _TREE_STATEMENT = routines_apart(written(_TREE.copy(), "trino"))
_LOG = exp.to_table("mv_t")
_NOW = timestamp_node(datetime(2026, 1, 1))


def _tree_kept(statement: str, before: str = "") -> str:
    """What follows the tree's head in ``statement``, which holds it once, right after
    ``before``."""
    assert statement.startswith(before + _TREE_HEAD), statement[:300]
    rest = statement[len(before + _TREE_HEAD) :]
    assert "FUNCTION pg_geo_" not in rest, rest[:300]
    return rest


def _kept(written: str, before: str = "") -> str:
    """What follows the head in ``written``, which holds it once, right after ``before``."""
    assert written.startswith(before + _HEAD), written[:300]
    rest = written[len(before + _HEAD) :]
    assert "FUNCTION pg_geo_" not in rest, rest[:300]
    return rest


def test_the_head_is_each_routine_and_the_statement_follows():
    assert _HEAD.startswith("WITH FUNCTION pg_geo_") and _HEAD + _STATEMENT == _SQL
    assert _STATEMENT.startswith("SELECT CASE WHEN ")
    assert "FUNCTION pg_geo_" not in _STATEMENT


def test_the_head_is_found_once_the_statement_is_written_again():
    written = sqlglot.parse_one(_SQL, read="trino").sql(dialect="trino")
    head, statement = routines_apart(written)
    assert head.startswith("WITH FUNCTION") and statement.startswith("SELECT CASE WHEN ")


def test_a_statement_after_the_head_may_have_its_own_with():
    sql = f"{_HEAD}WITH t AS (SELECT 1 AS x) SELECT x FROM t"
    assert routines_apart(sql) == (_HEAD, "WITH t AS (SELECT 1 AS x) SELECT x FROM t")


@pytest.mark.parametrize("sql", ["SELECT 1 AS v", "WITH t AS (SELECT 1 AS x) SELECT x FROM t"])
def test_a_statement_of_no_routine_is_wrapped_as_it_is(sql: str):
    assert routines_apart(sql) == ("", sql)
    assert around(sql, lambda s: f"SELECT * FROM ({s}) w") == f"SELECT * FROM ({sql}) w"


def test_transpile_to_trino_keeps_each_routine_as_written():
    written = transpile_to_trino(_CLOSE_SB, generated=False)
    _kept(written)
    for name in re.findall(r"\b(pg_geo_\w+)\s*\(", _HEAD):
        assert geometric.ROUTINES[name.lower()][0] in written, name


def test_the_trino_backend_keeps_the_head(monkeypatch):
    from provisa.federation import trino_connectors
    from provisa.federation.backend import TrinoBackend
    from provisa.federation.engine import build_trino_engine

    monkeypatch.setattr(trino_connectors, "trino_utc_wall_columns", lambda _state: {})
    _kept(TrinoBackend(build_trino_engine()).transpile_physical(_CLOSE_SB, generated=False))


def test_the_physical_tree_heads_its_statement_with_its_routines():
    assert _TREE_HEAD == _HEAD and _TREE_STATEMENT.startswith("SELECT CASE WHEN ")


def test_a_zero_row_probe_keeps_the_head():
    probe = written(shape_probe(_TREE), "trino")
    assert _tree_kept(probe) == f"SELECT * FROM ({_TREE_STATEMENT}) AS _shape WHERE FALSE LIMIT 0"


class _Engine(RendersTrees):
    """An engine that records what it is asked to run, each tree written once in Trino's SQL."""

    dialect = "trino"

    def __init__(self) -> None:
        self.runs: list[str] = []
        self.engine = SimpleNamespace(dialect="trino")

    def render(self, tree) -> str:
        return written(tree, "trino")

    async def execute_engine(self, statement, authorization=None):
        sql = self.ran(statement)
        self.runs.append(sql)
        return SimpleNamespace(rows=[[2]], column_names=["v"], column_types=["varchar"])


@pytest.mark.asyncio
async def test_the_count_probe_keeps_the_head():
    engine = _Engine()
    assert await _probe_source_count(engine, _TREE, "test") == 2
    assert _tree_kept(engine.runs[0]) == f"SELECT COUNT(*) FROM ({_TREE_STATEMENT}) AS _probe"


@pytest.mark.asyncio
async def test_the_store_shape_probe_keeps_the_head():
    engine = _Engine()
    await output_columns(engine, _TREE, reason="test")
    probe = f"SELECT * FROM ({_TREE_STATEMENT}) AS _mv_probe WHERE FALSE LIMIT 0"
    assert _tree_kept(engine.runs[0]) == probe


def test_a_bitemporal_create_keeps_the_head_after_as():
    created = written(create_tree(_LOG, _TREE, BitemporalSpec(key=("v",)), _NOW), "trino")
    assert f"FROM ({_TREE_STATEMENT}) AS _s" in _tree_kept(created, "CREATE TABLE mv_t AS ")


def test_a_snapshot_append_keeps_the_head_after_its_columns():
    [appended] = append_trees(_LOG, _TREE, BitemporalSpec(key=("v",)), ["v"], _NOW)
    statement = written(appended, "trino")
    assert _TREE_STATEMENT in _tree_kept(statement, 'INSERT INTO mv_t ("v", "sys_recorded_at") ')


def test_each_delta_append_keeps_the_head_after_its_columns():
    spec = BitemporalSpec(key=("v",), mode=MODE_DELTA)
    upserts, tombstones = (
        written(s, "trino") for s in append_trees(_LOG, _TREE, spec, ["v"], _NOW)
    )
    columns = 'INSERT INTO mv_t ("v", "sys_recorded_at", "sys_op") '
    assert _TREE_STATEMENT in _tree_kept(upserts, columns)
    assert _TREE_STATEMENT in _tree_kept(tombstones, columns)


def test_a_built_tree_is_never_changed_by_a_statement_over_it():
    """REQ-913: a writer embeds a copy of the build's tree (``store_sql.beneath_head``)."""
    before = _TREE.sql(dialect="trino")
    create_tree(_LOG, _TREE, BitemporalSpec(key=("v",)), _NOW)
    append_trees(_LOG, _TREE, BitemporalSpec(key=("v",), mode=MODE_DELTA), ["v"], _NOW)
    assert _TREE.parent is None and _TREE.sql(dialect="trino") == before
