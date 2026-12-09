# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9b7c21-8d4f-4a6e-b05c-1f7a2d9e6c83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The describe-parity harness hands every engine runtime it wraps the statement written from its
tree, never its text and values (``NativeEngineBackend.runtime_reads_tree``, REQ-913)."""

# Requirements: REQ-913

from __future__ import annotations

from typing import Any

import pytest
import sqlglot

from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.transpiler.bind_style import BoundStatement
from tests.pgwire_describe_parity import RuntimeEngine, assert_runtime_parity


class _Shape:
    def __init__(self, rows: list) -> None:
        self.rows = rows
        self.column_names = ["i"]
        self.column_types = ["int4"]

    def close(self) -> None:
        pass


def _recording(cls: type) -> tuple[Any, list]:
    """An instance of the runtime class ``cls`` (its own type, unconstructed) whose run_sync and
    describe_sync record what they are handed."""
    runtime = object.__new__(cls)
    handed: list = []

    def run_sync(*args: Any) -> _Shape:
        handed.append(("run_sync", args))
        return _Shape([(1,)])

    def describe_sync(*args: Any) -> _Shape:
        handed.append(("describe_sync", args))
        return _Shape([])

    runtime.run_sync = run_sync
    runtime.describe_sync = describe_sync
    return runtime, handed


def _only_statements(handed: list) -> None:
    assert handed
    for _method, args in handed:
        assert len(args) == 1
        assert isinstance(args[0], BoundStatement)


@pytest.mark.parametrize(
    "cls", [PgFederationRuntime, ClickHouseFederationRuntime, DuckDBFederationRuntime]
)
def test_the_engine_adapter_hands_each_runtime_a_bound_statement(cls):
    runtime, handed = _recording(cls)
    engine = RuntimeEngine(runtime, "postgres")
    statement = engine.bound(sqlglot.parse_one("SELECT 1 AS i", read="postgres"), [])
    engine.execute_engine_sync(statement)
    engine.describe_engine_sync(statement)
    assert [m for m, _ in handed] == ["run_sync", "describe_sync"]
    _only_statements(handed)
    assert all(args[0] is statement for _, args in handed)


@pytest.mark.parametrize("cls", [PgFederationRuntime, DuckDBFederationRuntime])
def test_runtime_parity_hands_the_runtime_a_bound_statement(cls):
    runtime, handed = _recording(cls)
    assert assert_runtime_parity(runtime, "SELECT 1 AS i") == ["int4"]
    assert [m for m, _ in handed] == ["describe_sync", "run_sync"]
    _only_statements(handed)
