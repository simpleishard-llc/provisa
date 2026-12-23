# Copyright (c) 2026 Kenneth Stott
# Canary: 8f3b2c61-4d7e-4a19-b5c2-9e6d0a7f1b34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a DIRECT plan built to EXPLAIN its statement (REQ-1519) writes the source's EXPLAIN
as a tree around the lowered statement, never as text prefixed to its render: the bound
statement's tree is the EXPLAIN, and a decision read from it (``BoundStatement.writes``) sees an
EXPLAIN, not the statement it explains."""

# Requirements: REQ-913, REQ-1519

from __future__ import annotations

import pytest

from provisa.executor.explain import explain_prefix
from provisa.pgwire._pipeline import _Plan
from provisa.transpiler import bind_style
from provisa.transpiler.router import Route
from provisa.transpiler.sqlglot_nodes import Explained
from provisa.transpiler.transpile import lowered_statement


class _Pools:
    def bind_style(self, source_id: str) -> bind_style.BindStyle:
        assert source_id == "pg"
        return bind_style.PYFORMAT


def _plan(sql: str, *, analyze: bool | None) -> _Plan:
    return _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.DIRECT,
        sql=sql,
        source_id="pg",
        dialect="postgres",
        direct=lowered_statement(sql, "postgres", generated=False),
        direct_explain=analyze,
    )


@pytest.mark.parametrize("analyze", [False, True], ids=["explain", "explain-analyze"])
def test_a_direct_explain_is_bound_as_an_explain_tree(analyze: bool) -> None:
    plan = _plan("SELECT a FROM t WHERE a = $1", analyze=analyze)
    bound = plan.bound_statement(_Pools(), [7])
    assert isinstance(bound.lowered, Explained)
    assert bound.lowered.args["analyze"] is analyze
    prefix = explain_prefix("postgres", analyze=analyze)
    assert bound.text == prefix + plan.direct.bound(bind_style.PYFORMAT, [7]).text
    assert bound.values == (7,)


def test_a_plain_direct_explain_is_a_read_even_of_a_write() -> None:
    bound = _plan("DELETE FROM t WHERE a = 1", analyze=False).bound_statement(_Pools())
    assert isinstance(bound.lowered, Explained)
    assert not bound.writes


def test_an_explain_analyze_writes_what_its_statement_writes() -> None:
    """EXPLAIN ANALYZE runs the statement: of a query it reads, of a DELETE it writes."""
    assert not _plan("SELECT 1 AS n", analyze=True).bound_statement(_Pools()).writes
    assert _plan("DELETE FROM t WHERE a = 1", analyze=True).bound_statement(_Pools()).writes


def test_a_direct_explain_is_rewritten_from_its_tree() -> None:
    """The EXPLAIN is part of the tree, so a driver's tree wrapper (``BoundStatement.wrapped``)
    writes the statement again with the EXPLAIN still around it."""
    bound = _plan("SELECT a FROM t", analyze=False).bound_statement(_Pools())
    again = bound.wrapped(lambda tree: tree)
    assert again.text == bound.text
    assert isinstance(again.lowered, Explained)
