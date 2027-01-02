# Copyright (c) 2026 Kenneth Stott
# Canary: 80a3efc3-0a1c-4900-95db-f97efed1d885
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A list's column may have the name of the outer column its rows read: the statement is written on
every dialect as it is under any other name, and in bounded time."""

# Requirements: REQ-039, REQ-913, REQ-2236

from __future__ import annotations

import asyncio
import signal

import pytest
import sqlglot
from sqlglot import exp

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.pg_literals import values_cast
from provisa.transpiler.polyfill.grid import DIALECTS
from provisa.transpiler.transpile import SUPPORTED_DIALECTS, transpile
from tests.unit import test_governed_relation_source_name as source

#: The list's column in each shape, written as "w" (the outer column's name) or another name.
_OTHER = "zzother"
_Z = "FROM (SELECT 1 AS w) z"
_LONG = " || ".join(["z.w"] * 30)

_SHAPES = {
    "values": f"SELECT (SELECT q.{{0}} FROM (VALUES (CAST(z.w AS text))) q({{0}})) AS a {_Z}",
    "values_long": f"SELECT (SELECT q.{{0}} FROM (VALUES (CAST({_LONG} AS text))) q({{0}})) AS a {_Z}",
    "values_beside_a_search": (  # the call each dialect's text search forms are read for
        f"SELECT (SELECT q.{{0}} FROM (VALUES (CAST({_LONG} AS text))) q({{0}})) AS a,"
        f" ts_rank(to_tsvector('simple', 'a b'), to_tsquery('simple', 'a')) AS r {_Z}"
    ),
    "values_read_beside": (
        "SELECT (SELECT CAST(z.w AS text) || q.{0} FROM (VALUES (CAST(z.w AS text))) q({0}))"
        f" AS a {_Z}"
    ),
    "values_nested": (
        "SELECT (SELECT CAST(r.{0} AS text) FROM (VALUES (CAST((SELECT CAST(q.{0} AS text) FROM"
        f" (VALUES (CAST(z.w AS text))) q({{0}})) AS text))) r({{0}})) AS a {_Z}"
    ),
    "values_in_a_row": (
        "SELECT (SELECT q.{0} FROM (VALUES (CAST(z.w IN (VALUES (z.w), (2)) AS text))) q({0}))"
        f" AS a {_Z}"
    ),
    "lateral_values": f"SELECT q.{{0}} {_Z}, LATERAL (VALUES (CAST(z.w AS text))) q({{0}})",
    "lateral_select": f"SELECT q.{{0}} {_Z}, LATERAL (SELECT CAST(z.w AS text)) q({{0}})",
    "unnest": f"SELECT (SELECT q.{{0}} FROM unnest(ARRAY[CAST(z.w AS text)]) q({{0}})) AS a {_Z}",
    "unnest_lateral": f"SELECT q.{{0}} {_Z}, unnest(ARRAY[CAST(z.w AS text)]) q({{0}})",
    "cte": f"SELECT (WITH q({{0}}) AS (SELECT CAST(z.w AS text)) SELECT q.{{0}} FROM q) AS a {_Z}",
    "cte_values": (
        f"SELECT (WITH q({{0}}) AS (VALUES (CAST(z.w AS text))) SELECT q.{{0}} FROM q) AS a {_Z}"
    ),
}


@pytest.fixture(autouse=True)
def bounded():
    """Fails the test after 20 seconds: the writer never awaits, so nothing else can stop it."""

    def _stop(*_args):
        raise TimeoutError("still writing the statement after 20 s")

    previous = signal.signal(signal.SIGALRM, _stop)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def _written(sql: str, dialect: str) -> str:
    """``sql`` written for ``dialect``, or the refusal it ends in."""
    try:
        return transpile(sql, dialect, generated=False)
    except FunctionRefused as refused:
        return f"{type(refused).__name__}: {refused}"


@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS | set(DIALECTS)))
@pytest.mark.parametrize("shape", _SHAPES)
def test_it_is_written_as_under_another_name(shape, dialect):
    same = _written(_SHAPES[shape].format("w"), dialect)
    other = _written(_SHAPES[shape].format(_OTHER), dialect)
    assert same.lower() == other.lower().replace(_OTHER, "w")


@pytest.mark.parametrize("shape", ["values", "values_long", "values_read_beside", "values_nested"])
def test_a_role_s_statement_is_governed_and_written_for_clickhouse(monkeypatch, shape):
    monkeypatch.setattr(app_mod, "state", source._served(None, None), raising=False)
    governed = asyncio.run(_pipeline.govern_statement(_SHAPES[shape].format("w"), "analyst"))
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    assert "z.w" in transpile(physical, "clickhouse", generated=False).replace('"', "")


def test_a_column_written_in_the_list_is_not_one_of_its_columns():
    tree = sqlglot.parse_one(_SHAPES["values"].format("w"), read="postgres")
    casts = {column.table: values_cast(column) for column in tree.find_all(exp.Column)}
    assert casts["z"] is None
    assert casts["q"] is not None and casts["q"].sql("postgres") == "CAST(z.w AS TEXT)"
