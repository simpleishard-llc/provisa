# Copyright (c) 2026 Kenneth Stott
# Canary: 6c2f9e41-8b7d-4a35-9e0c-d41a7b52f8e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The two ClickHouse products share one engine builder and one dialect, and differ in how lower()
and upper() are written (REQ-2236, amended 2026-12-05, CASE FOLDING ON CLICKHOUSE). A ClickHouse
engine names the product it was selected as, so the server's statements are written in
lowerUTF8/upperUTF8 and chDB's in the bounded translateUTF8 fold; a statement sent straight to a
ClickHouse source (a server) is written in the server's fold."""

# Requirements: REQ-2236

from __future__ import annotations

from typing import Any

import pytest

from provisa.core.source_registry import engine_dialect
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.engine import build_engine
from provisa.federation.typed_transpile import direct_engine_kind
from provisa.transpiler import clickhouse_case_fold
from provisa.transpiler.bind_style import BoundStatement

_STATEMENT = "SELECT lower(name), upper(name) FROM t"


def test_server_engine_names_its_product_and_writes_lower_utf8() -> None:
    backend = build_engine("clickhouse-server").backend
    assert backend.engine_kind == "clickhouse-server"
    sql = backend.transpile_physical(_STATEMENT, generated=False)
    assert "lowerUTF8(name)" in sql and "upperUTF8(name)" in sql
    assert "translateUTF8(" not in sql


def test_chdb_engine_names_its_product_and_writes_translate() -> None:
    backend = build_engine("clickhouse").backend
    assert backend.engine_kind == "clickhouse"
    sql = backend.transpile_physical(_STATEMENT, generated=False)
    assert "translateUTF8(name, " in sql
    assert "lowerUTF8(" not in sql and "upperUTF8(" not in sql


@pytest.mark.parametrize("key", ["clickhouse", "clickhouse-server"])
def test_both_products_speak_the_clickhouse_dialect(key: str) -> None:
    assert engine_dialect(key) == "clickhouse"
    assert build_engine(key).dialect == "clickhouse"


def test_embedded_runtime_names_chdb() -> None:
    runtime = ClickHouseFederationRuntime.embedded()
    try:
        assert runtime.engine_kind == clickhouse_case_fold.EMBEDDED
    finally:
        runtime.close()


class _ServerStandIn:
    """A server backend's surface the runtime's constructor touches (no server is reached)."""

    def command(self, sql: str, params: Any = None) -> None:
        del sql, params


@pytest.mark.asyncio
async def test_server_runtime_execute_writes_lower_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = ClickHouseFederationRuntime(_ServerStandIn())  # type: ignore[arg-type]
    assert runtime.engine_kind == clickhouse_case_fold.SERVER
    ran: list[str] = []

    async def _run(statement: BoundStatement) -> Any:
        ran.append(statement.text)

    monkeypatch.setattr(runtime, "run", _run)
    await runtime.execute(_STATEMENT, generated=False)
    (sql,) = ran
    assert "lowerUTF8(name)" in sql and "upperUTF8(name)" in sql


@pytest.mark.asyncio
async def test_embedded_runtime_execute_writes_translate(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = ClickHouseFederationRuntime.embedded()
    ran: list[str] = []

    async def _run(statement: BoundStatement) -> Any:
        ran.append(statement.text)

    monkeypatch.setattr(runtime, "run", _run)
    try:
        await runtime.execute(_STATEMENT, generated=False)
    finally:
        runtime.close()
    (sql,) = ran
    assert "translateUTF8(name, " in sql and "lowerUTF8(" not in sql


def test_direct_statement_to_a_clickhouse_source_is_a_server() -> None:
    assert direct_engine_kind("clickhouse") == clickhouse_case_fold.SERVER


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "mysql", "db2"])
def test_direct_statement_to_another_source_names_no_product(dialect: str) -> None:
    assert direct_engine_kind(dialect) is None


@pytest.mark.parametrize("product", ["cockroachdb", "yugabytedb", "greenplum"])
def test_a_product_that_is_not_postgresql_is_named(product: str) -> None:
    """REQ-2404: PostgreSQL's per-row nested read is not written for it."""
    assert direct_engine_kind("postgres", product) == product
    assert direct_engine_kind("postgres", "postgresql") is None
