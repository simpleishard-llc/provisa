# Copyright (c) 2026 Kenneth Stott
# Canary: a2eff3ee-9db9-445e-9a63-e3c00f2f2b04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-066: a statement's DuckDB form is derived once, whatever repeats it."""

# Requirements: REQ-066

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlglot import exp

from provisa.transpiler import pg_money, transpile
from provisa.transpiler.transpile import transpile_to_duckdb


@pytest.fixture(autouse=True)
def nothing_kept() -> Iterator[None]:
    transpile._duckdb_form.cache_clear()
    yield
    transpile._duckdb_form.cache_clear()


def _counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    lowered = pg_money.lowered_tree

    def counted(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
        seen.append(said)
        return lowered(said, tree, dialect)

    monkeypatch.setattr(transpile.pg_money, "lowered_tree", counted)
    return seen


def test_a_repeated_statement_is_derived_once(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _counted(monkeypatch)
    first = transpile_to_duckdb("SELECT 1 AS a", generated=False)
    derived = len(seen)
    assert transpile_to_duckdb("SELECT 1 AS a", generated=False) == first
    assert len(seen) == derived


def test_another_statement_is_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _counted(monkeypatch)
    assert transpile_to_duckdb("SELECT 1 AS a", generated=False) != transpile_to_duckdb(
        "SELECT 2 AS a", generated=False
    )
    assert set(seen) == {"SELECT 1 AS a", "SELECT 2 AS a"}


def test_a_refusal_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    lowered = pg_money.lowered_tree

    def refused_once(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
        calls.append(said)
        if len(calls) == 1:
            raise ValueError("refused")
        return lowered(said, tree, dialect)

    monkeypatch.setattr(transpile.pg_money, "lowered_tree", refused_once)
    with pytest.raises(ValueError, match="refused"):
        transpile_to_duckdb("SELECT 3 AS a", generated=False)
    assert "3" in transpile_to_duckdb("SELECT 3 AS a", generated=False)


def test_the_stage_is_traced_on_a_kept_statement_too(monkeypatch: pytest.MonkeyPatch) -> None:
    from provisa.observability import stage_trace

    traced: list[tuple[str, str]] = []
    monkeypatch.setattr(stage_trace, "trace_stage", lambda stage, sql: traced.append((stage, sql)))
    kept = transpile_to_duckdb("SELECT 4 AS a", generated=False)
    traced.clear()
    assert transpile_to_duckdb("SELECT 4 AS a", generated=False) == kept
    assert traced == [("transpile.duckdb", kept)]
