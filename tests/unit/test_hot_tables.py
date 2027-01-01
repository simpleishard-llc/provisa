# Copyright (c) 2026 Kenneth Stott
# Canary: 0ac6ab9b-b620-4896-876b-0ab19affcbb2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for hot tables (Phase AD6)."""

from __future__ import annotations

from unittest.mock import ANY, AsyncMock, MagicMock

import pytest

from provisa.transpiler.bind_style import BoundStatement
from provisa.cache.hot_tables import (
    HotTableEntry,
    HotTableManager,
    detect_hot_tables,
)
from provisa.compiler.sql_gen import (
    ColumnRef,
    CompiledQuery,
    rewrite_hot_joins,
)
from provisa.compiler.sql_literals import sql_literal
from provisa.executor.result import QueryResult
from tests.hot_rows import ProcessMarks, hold


def _built(sql: str, **fields) -> CompiledQuery:
    """A compiled query of ``sql`` as the compiler hands one over: its statement tree with it
    (REQ-913, rewrite_hot_joins rewrites the tree)."""
    import sqlglot

    from provisa.compiler.sql_gen import compiled_statement

    return compiled_statement(sqlglot.parse_one(sql, read="postgres"), **fields)


class _FakeEngine:
    """Minimal EngineRuntime stand-in: load_table/count go through execute_engine."""

    def __init__(self, rows, column_names=None):
        self._rows = rows
        self._cols = column_names or []

    def engine_physical(self, tree) -> str:
        return tree.sql(
            dialect="postgres"
        )  # an engine that addresses catalog.schema.table as written

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *args, **kwargs):
        return QueryResult(rows=self._rows, column_names=self._cols)


class _CountEngine:
    """execute_engine returns COUNT(*) keyed by which quoted table name is in the SQL."""

    def __init__(self, counts):
        self._counts = counts

    def engine_physical(self, tree) -> str:
        return tree.sql(
            dialect="postgres"
        )  # an engine that addresses catalog.schema.table as written

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *args, **kwargs):
        sql = statement.text
        for t, c in self._counts.items():
            if f'"{t}"' in sql:
                return QueryResult(rows=[(c,)], column_names=["_c"])
        return QueryResult(rows=[(0,)], column_names=["_c"])


# --- detect_hot_tables ---


class TestDetectHotTables:
    def test_auto_detect_many_to_one_target(self):
        tables = [
            {"table_name": "orders"},
            {"table_name": "countries"},
        ]
        relationships = [
            {
                "source_table_id": "orders",
                "target_table_id": "countries",
                "cardinality": "many-to-one",
            },
        ]
        result = detect_hot_tables(tables, relationships, {})
        assert "countries" in result
        assert "orders" not in result

    def test_hot_false_opts_out(self):
        tables = [
            {"table_name": "countries"},
        ]
        relationships = [
            {
                "source_table_id": "orders",
                "target_table_id": "countries",
                "cardinality": "many-to-one",
            },
        ]
        result = detect_hot_tables(tables, relationships, {"countries": False})
        assert result == []

    def test_hot_true_forces_in(self):
        tables = [
            {"table_name": "big_table"},
        ]
        # No relationships — would not auto-detect
        relationships = []
        result = detect_hot_tables(tables, relationships, {"big_table": True})
        assert "big_table" in result

    def test_hot_none_auto_detects(self):
        tables = [
            {"table_name": "statuses"},
        ]
        relationships = [
            {
                "source_table_id": "tickets",
                "target_table_id": "statuses",
                "cardinality": "many-to-one",
            },
        ]
        result = detect_hot_tables(tables, relationships, {"statuses": None})
        assert "statuses" in result

    def test_no_relationship_not_auto_detected(self):
        tables = [
            {"table_name": "standalone"},
        ]
        relationships = []
        result = detect_hot_tables(tables, relationships, {})
        assert result == []

    def test_one_to_many_not_auto_detected(self):
        """One-to-many targets are not auto-detected (only many-to-one)."""
        tables = [
            {"table_name": "orders"},
            {"table_name": "line_items"},
        ]
        relationships = [
            {
                "source_table_id": "orders",
                "target_table_id": "line_items",
                "cardinality": "one-to-many",
            },
        ]
        result = detect_hot_tables(tables, relationships, {})
        assert result == []


# --- HotTableManager ---


class TestHotTableManager:
    @pytest.fixture
    def manager(self):
        return HotTableManager(
            redis_url="redis://localhost:6379",
            auto_threshold=1_000,
            max_rows=1_000,
            marks=ProcessMarks(),
        )

    @pytest.mark.asyncio
    async def test_load_table_stores_rows(self, manager):
        # Mock Redis — pipeline() is synchronous, returns object with async execute
        mock_redis = MagicMock()
        mock_pipe = MagicMock()
        mock_pipe.execute = AsyncMock(return_value=[])
        mock_redis.pipeline.return_value = mock_pipe
        manager._redis = mock_redis

        engine = _FakeEngine(
            [(1, "US", "United States"), (2, "UK", "United Kingdom")],
            ["id", "code", "name"],
        )
        count = await manager.load_table(
            engine,
            1,
            "countries",
            "public",
            "pg",
            "id",
            {},
        )
        assert count == 2
        assert manager.is_hot(1)
        entry = manager.get_entry(1)
        assert entry is not None
        assert len(entry.rows) == 2
        assert entry.column_names == ["id", "code", "name"]

    @pytest.mark.asyncio
    async def test_rows_made_hot_say_when_they_were_read(self, manager):
        """REQ-1920 (amended 2026-12-14): a read answered from them names the time they were read,
        which each load of the table moves."""
        from datetime import UTC, datetime

        mock_redis = MagicMock()
        mock_pipe = MagicMock()
        mock_pipe.execute = AsyncMock(return_value=[])
        mock_redis.pipeline.return_value = mock_pipe
        manager._redis = mock_redis
        engine = _FakeEngine([(1, "US")], ["id", "code"])

        before = datetime.now(UTC)
        await manager.load_table(engine, 1, "countries", "public", "pg", "id", {})
        first = manager.get_entry(1)
        assert first is not None and before <= first.read_at <= datetime.now(UTC)
        await manager.load_table(engine, 1, "countries", "public", "pg", "id", {})
        again = manager.get_entry(1)
        assert again is not None and again is not first and again.read_at >= first.read_at

    @pytest.mark.asyncio
    async def test_max_rows_guard_skips_large_table(self, manager):
        mock_redis = AsyncMock()
        mock_pipe = AsyncMock()
        mock_redis.pipeline.return_value = mock_pipe
        mock_pipe.execute = AsyncMock(return_value=[])
        manager._redis = mock_redis

        # Return more rows than max_rows
        rows = [(i, f"code_{i}") for i in range(10_001)]
        engine = _FakeEngine(rows, ["id", "code"])

        count = await manager.load_table(
            engine,
            2,
            "big_countries",
            "public",
            "pg",
            "id",
            {},
        )
        assert count == 10_001
        assert not manager.is_hot(2)

    @pytest.mark.asyncio
    async def test_invalidate_removes_table(self, manager):
        # Pre-populate
        manager._hot_tables[1] = HotTableEntry(
            table_id=1,
            table_name="countries",
            catalog="pg",
            schema="public",
            pk_column="id",
            rows=[{"id": 1, "code": "US"}],
            column_names=["id", "code"],
        )

        mock_redis = AsyncMock()
        mock_redis.delete = AsyncMock(return_value=1)

        async def _empty_scan(*args, **kwargs):
            return
            yield  # (unreachable) — presence of yield makes this an async generator

        mock_redis.scan_iter = _empty_scan
        manager._redis = mock_redis

        await manager.invalidate(1)
        assert not manager.is_hot(1)

    @pytest.mark.asyncio
    async def test_get_rows_from_redis(self, manager):
        import base64
        import json

        rows = [{"id": 1, "name": "US"}, {"id": 2, "name": "UK"}]
        # REQ-688: the stored blob is base64(encrypt(json)); the default manager uses
        # NullEncryption passthrough, so this is base64 of the JSON.
        stored = base64.b64encode(json.dumps(rows).encode()).decode()
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=stored)
        manager._redis = mock_redis
        # The name is hot here (its rows are not held in this process), so its blob is read.
        manager._hot_tables[1] = HotTableEntry(
            table_id=1, table_name="countries", catalog="pg", schema="public", pk_column="id"
        )

        result = await manager.get_rows(1)
        assert len(result) == 2
        assert result[0]["name"] == "US"

    @pytest.mark.asyncio
    async def test_get_rows_falls_back_to_memory(self, manager):
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        manager._redis = mock_redis

        manager._hot_tables[1] = HotTableEntry(
            table_id=1,
            table_name="countries",
            catalog="pg",
            schema="public",
            pk_column="id",
            rows=[{"id": 1, "name": "US"}],
            column_names=["id", "name"],
        )
        result = await manager.get_rows(1)
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_get_rows_returns_empty_when_not_found(self, manager):
        # REQ-231: a cache miss returns no rows (caller falls back to live), not a KeyError.
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        manager._redis = mock_redis

        assert await manager.get_rows(4) == []

    @pytest.mark.asyncio
    async def test_max_bytes_guard_skips_wide_table(self):
        # REQ-230: a table within max_rows but over the byte ceiling is not cached.
        mgr = HotTableManager(
            redis_url="redis://localhost:6379",
            auto_threshold=1_000,
            max_rows=1_000,
            max_bytes=200,  # tiny ceiling
            marks=ProcessMarks(),
        )
        mock_redis = MagicMock()
        mock_pipe = MagicMock()
        mock_pipe.execute = AsyncMock(return_value=[])
        mock_redis.pipeline.return_value = mock_pipe
        mgr._redis = mock_redis

        wide = [{"id": i, "blob": "x" * 100} for i in range(10)]
        count = await mgr._store_rows(
            3, "wide", wide, "id", "pg", "public", {}, await mgr.reading(3)
        )
        assert count == 10
        assert not mgr.is_hot(3)  # over byte ceiling → not stored
        mock_redis.pipeline.assert_not_called()


# --- VALUES CTE rewrite ---


class TestRewriteHotJoins:
    def _make_manager(self, hot_entries: dict[str, HotTableEntry]) -> HotTableManager:
        mgr = HotTableManager.__new__(HotTableManager)
        mgr._places = {}
        mgr._redis_url = ""
        mgr._marks = ProcessMarks()
        mgr._auto_threshold = 1_000
        mgr._max_rows = 1_000
        mgr._redis = None
        for entry in hot_entries.values():
            hold(mgr, entry)
        return mgr

    def test_rewrites_hot_join_to_values_cte(self):
        entry = HotTableEntry(
            table_id=1,
            table_name="countries",
            catalog="pg",
            schema="public",
            pk_column="id",
            rows=[
                {"id": 1, "code": "US"},
                {"id": 2, "code": "UK"},
            ],
            column_names=["id", "code"],
        )
        mgr = self._make_manager({"countries": entry})

        compiled = _built(
            sql=(
                'SELECT "t0"."order_id", "t1"."code" '
                'FROM "public"."orders" "t0" '
                'LEFT JOIN "public"."countries" "t1" '
                'ON "t0"."country_id" = "t1"."id"'
            ),
            params=[],
            root_field="orders",
            columns=[
                ColumnRef(alias="t0", column="order_id", field_name="order_id", nested_in=None),
                ColumnRef(alias="t1", column="code", field_name="code", nested_in="countries"),
            ],
            sources={"pg"},
            table_ids=frozenset({1, 9}),  # orders (9) and countries (1)
        )

        result = rewrite_hot_joins(compiled, mgr)
        assert 'WITH "_hot_countries"' in result.sql
        assert "VALUES" in result.sql
        assert "(1, 'US')" in result.sql
        assert "(2, 'UK')" in result.sql
        assert 'LEFT JOIN "_hot_countries"' in result.sql

    def test_no_rewrite_when_not_hot(self):
        mgr = self._make_manager({})

        compiled = _built(
            sql=(
                'SELECT "t0"."id" FROM "public"."orders" "t0" '
                'LEFT JOIN "public"."countries" "t1" '
                'ON "t0"."country_id" = "t1"."id"'
            ),
            params=[],
            root_field="orders",
            columns=[],
            sources={"pg"},
            table_ids=frozenset({1, 9}),  # orders (9) and countries (1)
        )

        result = rewrite_hot_joins(compiled, mgr)
        assert result.sql == compiled.sql  # unchanged

    def test_a_hot_table_the_query_does_not_read_is_not_substituted(self):
        """``countries`` (id 1) is hot; the query reads another source's ``countries`` (id 7),
        so its reference is left to that table."""
        entry = HotTableEntry(
            table_id=1,
            table_name="countries",
            catalog="pg",
            schema="public",
            pk_column="id",
            rows=[{"id": 1, "code": "US"}],
            column_names=["id", "code"],
        )
        mgr = self._make_manager({"countries": entry})
        compiled = _built(
            sql=(
                'SELECT "t0"."id" FROM "public"."orders" "t0" '
                'LEFT JOIN "public"."countries" "t1" ON "t0"."country_id" = "t1"."id"'
            ),
            params=[],
            root_field="orders",
            columns=[],
            sources={"wh"},
            table_ids=frozenset({9, 7}),
        )
        assert rewrite_hot_joins(compiled, mgr).sql == compiled.sql

    def test_no_rewrite_when_no_joins(self):
        entry = HotTableEntry(
            table_id=1,
            table_name="countries",
            catalog="pg",
            schema="public",
            pk_column="id",
            rows=[{"id": 1, "code": "US"}],
            column_names=["id", "code"],
        )
        mgr = self._make_manager({"countries": entry})

        compiled = _built(
            sql='SELECT "id", "name" FROM "public"."orders"',
            params=[],
            root_field="orders",
            columns=[],
            sources={"pg"},
            table_ids=frozenset({1, 9}),  # orders (9) and countries (1)
        )

        result = rewrite_hot_joins(compiled, mgr)
        assert result.sql == compiled.sql  # no joins to rewrite


# --- the literal a hot row's value takes in the VALUES CTE ---


def _sql_literal(value):
    """A hot row's value as the VALUES CTE writes it: a PostgreSQL literal (the query is
    transpiled to the engine's dialect afterwards)."""
    return sql_literal(value, "postgres")


class TestSqlLiteral:
    def test_none(self):
        assert _sql_literal(None) == "NULL"

    def test_bool_true(self):
        assert _sql_literal(True) == "TRUE"

    def test_bool_false(self):
        assert _sql_literal(False) == "FALSE"

    def test_int(self):
        assert _sql_literal(42) == "42"

    def test_float(self):
        assert _sql_literal(3.14) == "3.14"

    def test_string(self):
        assert _sql_literal("hello") == "'hello'"

    def test_string_with_quotes(self):
        assert _sql_literal("it's") == "'it''s'"


# --- Model config ---


class TestHotTableModelField:
    def test_table_hot_field_default_none(self):
        from provisa.core.models import Table

        t = Table(
            source_id="pg",
            domain_id="test",
            schema_name="public",
            table_name="orders",
            columns=[],
        )
        assert t.hot is None

    def test_table_hot_true(self):
        from provisa.core.models import Table

        t = Table(
            source_id="pg",
            domain_id="test",
            schema_name="public",
            table_name="countries",
            columns=[],
            hot=True,
        )
        assert t.hot is True

    def test_table_hot_false(self):
        from provisa.core.models import Table

        t = Table(
            source_id="pg",
            domain_id="test",
            schema_name="public",
            table_name="big_table",
            columns=[],
            hot=False,
        )
        assert t.hot is False


class TestHotTablesConfig:
    def test_defaults(self):
        from provisa.core.models import HotTablesConfig

        cfg = HotTablesConfig()
        assert cfg.auto_threshold == 1_000
        assert cfg.refresh_interval == 300

    def test_custom(self):
        from provisa.core.models import HotTablesConfig

        cfg = HotTablesConfig(auto_threshold=5_000, refresh_interval=60)
        assert cfg.auto_threshold == 5_000
        assert cfg.refresh_interval == 60


# --- Mutation invalidation (integration-style mock test) ---


class TestMutationInvalidation:
    @pytest.mark.asyncio
    async def test_invalidate_called_on_mutation(self):
        mgr = HotTableManager.__new__(HotTableManager)
        mgr._places = {}
        mgr._redis_url = ""
        mgr._marks = ProcessMarks()
        mgr._auto_threshold = 1_000
        mgr._max_rows = 1_000
        mgr._redis = AsyncMock()
        hold(
            mgr,
            HotTableEntry(
                table_id=1,
                table_name="countries",
                catalog="pg",
                schema="public",
                pk_column="id",
                rows=[{"id": 1, "code": "US"}],
                column_names=["id", "code"],
            ),
        )

        assert mgr.is_hot(1)

        # Simulate invalidation
        mgr._redis.delete = AsyncMock(return_value=1)

        async def _empty_scan(*args, **kwargs):
            return
            yield

        mgr._redis.scan_iter = _empty_scan

        await mgr.invalidate(1)
        assert not mgr.is_hot(1)


# --- REQ-236: COUNT(*) auto-detection ---


class TestDetectHotTablesByCount:
    @pytest.mark.asyncio
    async def test_small_table_qualifies(self):
        from provisa.cache.hot_tables import detect_hot_tables_by_count

        engine = _CountEngine({"small": 50, "big": 5000})
        cands = [("small", "public", "pg"), ("big", "public", "pg")]
        result = await detect_hot_tables_by_count(engine, cands, 1_000, {})
        assert result == ["small"]

    @pytest.mark.asyncio
    async def test_empty_table_excluded(self):
        from provisa.cache.hot_tables import detect_hot_tables_by_count

        engine = _CountEngine({"empty": 0})
        result = await detect_hot_tables_by_count(engine, [("empty", "public", "pg")], 1_000, {})
        assert result == []

    @pytest.mark.asyncio
    async def test_opt_out_skipped(self):
        from provisa.cache.hot_tables import detect_hot_tables_by_count

        engine = _CountEngine({"small": 50})
        result = await detect_hot_tables_by_count(
            engine, [("small", "public", "pg")], 1_000, {"small": False}
        )
        assert result == []

    @pytest.mark.asyncio
    async def test_count_failure_tolerated(self):
        from provisa.cache.hot_tables import detect_hot_tables_by_count

        class _BoomEngine:
            def engine_physical(self, tree) -> str:
                return tree.sql(dialect="postgres")

            def address_replicas(self, sql):
                return sql  # this stand-in's tables are all read where the statement names them

            def bound(self, physical: str, values) -> BoundStatement:
                return BoundStatement(physical, tuple(values), None)

            async def execute_engine(self, statement, *args, **kwargs):
                raise RuntimeError("connector has no COUNT")

        result = await detect_hot_tables_by_count(_BoomEngine(), [("t", "public", "pg")], 1_000, {})
        assert result == []


# --- The engine's own table addressing (per engine) ---


def _recording_runtime(engine_key: str, rows=((1, "a"),), columns=("id", "name")):
    """The real engine runtime for ``engine_key`` with its terminal replaced by a recorder."""
    from types import SimpleNamespace

    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    # A state with no registered table: no read is made exact at its source (exact_numeric).
    runtime = EngineRuntime(
        build_engine(engine_key),
        SimpleNamespace(schema_build_cache={"tables": []}, view_sql_map={}),
    )
    sent: list[str] = []

    async def _execute_engine(statement, *_a, **_k):
        # What the engine terminal runs: the tree it was handed, written for its driver.
        sql = runtime._statement(statement).text
        sent.append(sql)
        if "COUNT(*)" in sql:
            return QueryResult(rows=[(len(rows),)], column_names=["_c"])
        return QueryResult(rows=list(rows), column_names=list(columns))

    runtime.execute_engine = _execute_engine  # type: ignore[method-assign]
    return runtime, sent


# A source table is registered as catalog.schema.table. An engine with a catalog level takes that
# name; Postgres has none (no cross-database references), so the catalog folds into the schema.
_HOT_ADDRESSING = {
    "trino": '"bench_postgresql"."public"."regions"',
    "duckdb": '"bench_postgresql"."public"."regions"',
    "pg": '"bench_postgresql_public"."regions"',
}


def _sized(engine_key: str, rows: int) -> str:
    """The sizing read in the engine's own naming: it counts no further than ``rows``."""
    return (
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {_HOT_ADDRESSING[engine_key]} LIMIT {rows}) AS sized"
    )


class TestEngineAddressing:
    @pytest.mark.parametrize("engine_key", sorted(_HOT_ADDRESSING))
    @pytest.mark.asyncio
    async def test_sizing_addresses_the_table_in_the_engines_own_naming(self, engine_key):
        from provisa.cache.hot_tables import count_table_rows

        runtime, sent = _recording_runtime(engine_key)
        assert await count_table_rows(runtime, "regions", "public", "bench_postgresql", 1_000) == 1
        assert sent == [_sized(engine_key, 1_001)]

    @pytest.mark.parametrize("engine_key", sorted(_HOT_ADDRESSING))
    @pytest.mark.asyncio
    async def test_loading_addresses_the_table_in_the_engines_own_naming(self, engine_key):
        from unittest.mock import AsyncMock

        runtime, sent = _recording_runtime(engine_key)
        mgr = HotTableManager(None, auto_threshold=100, max_rows=100, marks=ProcessMarks())
        mgr._store_rows = AsyncMock(return_value=1)  # type: ignore[method-assign]
        assert (
            await mgr.load_table(runtime, 5, "regions", "public", "bench_postgresql", "id", {}) == 1
        )
        assert sent == [f"SELECT * FROM {_HOT_ADDRESSING[engine_key]}"]
        # The cache entry is still filed under the registered catalog and schema.
        mgr._store_rows.assert_awaited_once_with(
            5,
            "regions",
            [{"id": 1, "name": "a"}],
            "id",
            "bench_postgresql",
            "public",
            {},
            ANY,
            None,
        )

    @pytest.mark.parametrize("engine_key", sorted(_HOT_ADDRESSING))
    @pytest.mark.asyncio
    async def test_detection_by_count_sizes_through_the_engines_own_naming(self, engine_key):
        from provisa.cache.hot_tables import detect_hot_tables_by_count

        runtime, sent = _recording_runtime(engine_key)
        hot = await detect_hot_tables_by_count(
            runtime, [("regions", "public", "bench_postgresql")], 1_000, {}
        )
        assert hot == ["regions"]
        assert sent == [_sized(engine_key, 1_001)]
