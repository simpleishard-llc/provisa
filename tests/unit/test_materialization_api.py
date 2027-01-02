# Copyright (c) 2026 Kenneth Stott
# Canary: 4a7e698e-32b4-4945-bf4a-62b069334f9d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa/api/data/materialization.py — API-source materialization
helpers used by the engine-routed /data/sql and /data/query paths.

These are pure-function / mocked-dependency unit tests (not full-stack e2e): the
materialization module's own dependencies (engine_cache, land_api_cache,
handle_api_query, execute_remote) are patched so branches are reachable without a
running federation engine or PG.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from provisa.graphql_remote.executor import RemoteAnswer
from provisa.api.data.materialization import (
    _statement_endpoints,
    _lookup_gql_remote_table,
    _mat_api_ep_table,
    _mat_fetch_rows_from_fills,
    _mat_fetch_rows_from_rest,
    _mat_gql_remote_table,
    _mat_store_rows,
    _normalize_mat_value,
    _promote_joined_from_fills,
)
from provisa.api_source.engine_cache import CacheLocation
from provisa.api_source.models import ApiColumn, ApiColumnType, ParamType
from provisa.federation.replica_address import ReplicaRoutes
from tests.sql_text import materialize_api_to_engine_cache as _materialize_api_to_engine_cache
from tests.bound_statements import held_remote

# asyncio_mode = "auto" (pyproject.toml) picks up async defs automatically;
# no module-level pytest.mark.asyncio needed (and it would warn on sync tests).


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


PETS = 7  # the registered id of the ``pets`` table these statements read


def _pets_row(source_id: str, **table) -> dict:
    """The registered ``pets`` row a statement reads (``table_ids=[PETS]``): no parameter, kept
    for its own TTL (REQ-1986)."""
    return {
        "id": PETS,
        "source_id": source_id,
        "table_name": "pets",
        "columns": [
            {
                "column_name": "id",
                "data_type": "integer",
                "gql_selection": None,
                "missing_at_source": False,
            }
        ],
        "cache_ttl": 300,
        **table,
    }


def _hot_manager() -> SimpleNamespace:
    """A stand-in hot-table manager: ``hold`` keeps the entry under its table id, as the real
    one does; nothing is hot yet."""
    held: dict = {}

    def hold(entry, _reading) -> None:
        held[entry.table_id] = entry

    async def reading(_table_id):
        return "taken"

    return SimpleNamespace(
        _hot_tables=held, hold=hold, reading=reading, entries_for=lambda table_ids: {}
    )


def _statement_hot(manager=None):
    """The hot tier as a statement reading ``pets`` sees it."""
    from provisa.api.data.materialization import _StatementHot

    state = SimpleNamespace(tables=[{"id": PETS, "source_id": "src", "table_name": "pets"}])
    return _StatementHot(manager, state, [PETS], None if manager is None else "taken")


class TestStatementEndpoints:
    """A statement's API table names resolve to endpoints through the tables it reads: a table is
    named within its source, so two sources' ``pets`` are two endpoints."""

    def _state(self, endpoints, tables):
        return SimpleNamespace(
            api_endpoints=endpoints, tables=tables, replica_routes=ReplicaRoutes()
        )

    def test_found(self):
        ep = SimpleNamespace(source_id="src", table_name="pets")
        state = self._state(
            {("src", "pets"): ep}, [{"id": PETS, "source_id": "src", "table_name": "pets"}]
        )
        assert _statement_endpoints(state, [PETS])["pets"] is ep

    def test_missing(self):
        state = self._state({}, [{"id": PETS, "source_id": "src", "table_name": "pets"}])
        assert "pets" not in _statement_endpoints(state, [PETS])

    def test_no_attr_defaults_empty(self):
        assert _statement_endpoints(SimpleNamespace(), [PETS]) == {}

    def test_another_sources_table_of_the_name_is_not_the_statements(self):
        mine = SimpleNamespace(source_id="b", table_name="pets")
        other = SimpleNamespace(source_id="a", table_name="pets")
        state = self._state(
            {("a", "pets"): other, ("b", "pets"): mine},
            [
                {"id": 1, "source_id": "a", "table_name": "pets"},
                {"id": 2, "source_id": "b", "table_name": "pets"},
            ],
        )
        assert _statement_endpoints(state, [2])["pets"] is mine
        assert _statement_endpoints(state, [1])["pets"] is other

    def test_two_api_tables_of_one_name_in_a_statement_are_refused(self):
        from provisa.api_source.endpoints import AmbiguousApiTable

        state = self._state(
            {
                ("a", "pets"): SimpleNamespace(source_id="a", table_name="pets"),
                ("b", "pets"): SimpleNamespace(source_id="b", table_name="pets"),
            },
            [
                {"id": 1, "source_id": "a", "table_name": "pets"},
                {"id": 2, "source_id": "b", "table_name": "pets"},
            ],
        )
        with pytest.raises(AmbiguousApiTable):
            _statement_endpoints(state, [1, 2])


class TestLookupGqlRemoteTable:
    def test_match_sql_name(self):
        reg = {"tables": [{"sql_name": "pets", "name": "Pet"}]}
        state = SimpleNamespace(graphql_remote_sources=held_remote({"gh": reg}))
        found_reg, found_tbl = _lookup_gql_remote_table(state, "pets")
        assert found_reg is reg
        assert found_tbl is not None
        assert found_tbl["sql_name"] == "pets"

    def test_no_match(self):
        state = SimpleNamespace(graphql_remote_sources=held_remote({"gh": {"tables": []}}))
        found_reg, found_tbl = _lookup_gql_remote_table(state, "pets")
        assert found_reg is None
        assert found_tbl is None


class TestNormalizeMatValue:
    def test_dict_becomes_json(self):
        assert _normalize_mat_value({"a": 1}) == '{"a": 1}'

    def test_list_becomes_json(self):
        assert _normalize_mat_value([1, 2]) == "[1, 2]"

    def test_none_passthrough(self):
        assert _normalize_mat_value(None) is None

    def test_scalar_passthrough(self):
        assert _normalize_mat_value(42) == 42
        assert _normalize_mat_value(3.14) == 3.14
        assert _normalize_mat_value(True) is True

    def test_other_stringified(self):
        class Weird:
            def __str__(self):
                return "weird"

        assert _normalize_mat_value(Weird()) == "weird"


# ---------------------------------------------------------------------------
# _mat_fetch_rows_from_pg
# ---------------------------------------------------------------------------


class _FakeAcquireCtx:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *a):
        return False


def _store_state():
    """A state whose engine connection is a real DuckDB store, as every engine hands one out."""
    import duckdb

    from provisa.api_source import engine_cache, fill_cache
    from provisa.executor.session import EngineSession

    fill_cache._mem_fresh.clear()
    fill_cache._shapes.clear()
    engine_cache._SCHEMA_EXISTS_CACHE.clear()
    con = duckdb.connect()

    @contextmanager
    def isolated_sync():
        yield EngineSession(con, dialect="duckdb", placeholder="?")

    engine = SimpleNamespace(cache_catalog=lambda: "memory", isolated_sync=isolated_sync)
    return SimpleNamespace(
        org_id="o1",
        federation_engine=engine,
        source_catalogs={},
        source_federation_hints={},
        api_sources={},
    )


class TestMatFetchRowsFromFills:
    """The API step reads a table's fills from the store (``api_source.fill_cache``), never
    from the control plane."""

    def _ep(self):
        from provisa.api_source.models import ApiEndpoint

        return ApiEndpoint(
            source_id="src",
            path="/pets",
            table_name="pets",
            columns=[
                ApiColumn(name="id", type=ApiColumnType.integer),
                ApiColumn(name="name", type=ApiColumnType.string),
            ],
        )

    async def test_no_fill_yet_is_a_miss(self):
        assert await _mat_fetch_rows_from_fills(self._ep(), ["id"], set(), _store_state()) == []

    async def test_rows_are_read_and_the_fills_own_columns_are_not_projected(self):
        from provisa.api_source import fill_cache

        state, ep = _store_state(), self._ep()
        table = fill_cache.fill_table(state, ep, None)
        with state.federation_engine.isolated_sync() as conn:
            fill_cache.store(conn, table, {"h": [{"id": 1, "name": "Fido"}]}, ttl=60)
        meta = {"_params_hash", "_cached_at"}
        assert await _mat_fetch_rows_from_fills(ep, ["id", "name"], meta, state) == [
            {"id": 1, "name": "Fido"}
        ]
        assert await _mat_fetch_rows_from_fills(ep, ["name"], meta, state) == [{"name": "Fido"}]

    async def test_a_failed_read_raises(self):
        """REQ-1661 (amended 2026-09-30): a failed cache read raises -- never an empty result
        that sends the caller to a different source instead."""

        @contextmanager
        def down():
            raise RuntimeError("store down")
            yield

        state = _store_state()
        state.federation_engine.isolated_sync = down
        with pytest.raises(RuntimeError, match="store down"):
            await _mat_fetch_rows_from_fills(self._ep(), ["id"], set(), state)


# ---------------------------------------------------------------------------
# _mat_fetch_rows_from_rest
# ---------------------------------------------------------------------------


class TestMatFetchRowsFromRest:
    async def test_cache_hit_registers_rewrite_returns_none(self):
        rest_result = SimpleNamespace(from_cache=True, rows=[])
        cache_rewrites: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with patch(
            "provisa.api_source.router_integration.handle_api_query",
            new=AsyncMock(return_value=rest_result),
        ):
            out = await _mat_fetch_rows_from_rest(
                SimpleNamespace(table_name="pets"),
                ["id"],
                MagicMock(),
                None,
                loc,
                "r_abc",
                cache_rewrites,
                ttl=300,
            )
        assert out is None
        assert cache_rewrites["pets"] == (loc, "r_abc")

    async def test_cache_miss_returns_normalized_rows(self):
        rest_result = SimpleNamespace(
            from_cache=False, rows=[{"id": 1, "name": "Fido", "extra": "x"}]
        )
        cache_rewrites: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with patch(
            "provisa.api_source.router_integration.handle_api_query",
            new=AsyncMock(return_value=rest_result),
        ):
            out = await _mat_fetch_rows_from_rest(
                SimpleNamespace(table_name="pets"),
                ["id", "name"],
                MagicMock(),
                None,
                loc,
                "r_abc",
                cache_rewrites,
                ttl=300,
            )
        assert out == [{"id": 1, "name": "Fido"}]
        assert cache_rewrites == {}


# ---------------------------------------------------------------------------
# _mat_store_rows
# ---------------------------------------------------------------------------


@contextmanager
def _fake_isolated_sync():
    yield MagicMock()


class TestMatStoreRows:
    async def test_small_result_inlines_hot_entry(self):
        engine = MagicMock()
        engine.isolated_sync = _fake_isolated_sync
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        response_cols = [_col("id"), _col("name")]

        with (
            patch("provisa.api_source.engine_cache.create_and_insert") as mock_insert,
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            _mat_store_rows(
                "pets",
                [{"id": 1, "name": "Fido"}],
                ["id", "name"],
                loc,
                "r_abc",
                500,
                _statement_hot(),
                response_cols,
                engine,
                300,
                MagicMock(),
                cache_rewrites,
                values_cte_entries,
                column_types={"id": "integer", "name": "varchar"},
                whole=True,
            )
            mock_insert.assert_called_once()

        assert "pets" in values_cte_entries
        assert values_cte_entries["pets"].rows == [{"id": 1, "name": "Fido"}]
        assert cache_rewrites == {}

    async def test_inlined_row_keys_are_snake_cased_to_match_column_names(self):
        """The CTE reads row[c] for c in column_names, and those names are snake_case — raw
        camelCase keys would inline NULL for every camelCase field."""
        engine = MagicMock()
        engine.isolated_sync = _fake_isolated_sync
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")

        with (
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            _mat_store_rows(
                "pets",
                [{"id": 1, "photoUrls": '["a"]'}],
                ["id", "photoUrls"],
                loc,
                "r_abc",
                500,
                _statement_hot(),
                [_col("id"), _col("photoUrls")],
                engine,
                300,
                MagicMock(),
                {},
                values_cte_entries,
                all_ep_col_names=["id", "photo_urls"],
                column_types={"id": "integer", "name": "varchar"},
                whole=True,
            )

        entry = values_cte_entries["pets"]
        assert entry.column_names == ["id", "photo_urls"]
        assert entry.rows == [{"id": 1, "photo_urls": '["a"]'}]

    async def test_large_result_uses_cache_rewrite_not_inline(self):
        engine = MagicMock()
        engine.isolated_sync = _fake_isolated_sync
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        response_cols = [_col("id")]
        big_rows = [{"id": i} for i in range(5)]

        with (
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            _mat_store_rows(
                "pets",
                big_rows,
                ["id"],
                loc,
                "r_abc",
                2,  # hot threshold smaller than row count
                _statement_hot(),
                response_cols,
                engine,
                300,
                MagicMock(),
                cache_rewrites,
                values_cte_entries,
                column_types={"id": "integer", "name": "varchar"},
                whole=True,
            )

        assert values_cte_entries == {}
        assert cache_rewrites["pets"] == (loc, "r_abc")

    async def test_hot_mgr_updated_when_inlined(self):
        engine = MagicMock()
        engine.isolated_sync = _fake_isolated_sync
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        response_cols = [_col("id")]
        hot_mgr = _hot_manager()

        with (
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            _mat_store_rows(
                "pets",
                [{"id": 1}],
                ["id"],
                loc,
                "r_abc",
                500,
                _statement_hot(hot_mgr),
                response_cols,
                engine,
                300,
                MagicMock(),
                cache_rewrites,
                values_cte_entries,
                column_types={"id": "integer", "name": "varchar"},
                whole=True,
            )

        assert PETS in hot_mgr._hot_tables

    async def test_rows_of_a_parameterized_endpoint_are_not_held(self):
        """An endpoint with a parameter is a function of its arguments: its rows are inlined for
        this statement but never held as the table's hot rows."""
        engine = MagicMock()
        engine.isolated_sync = _fake_isolated_sync
        values_cte_entries: dict = {}
        hot_mgr = _hot_manager()
        with (
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            _mat_store_rows(
                "pets",
                [{"id": 1}],
                ["id"],
                CacheLocation("cat", "sch", "relational"),
                "r_abc",
                500,
                _statement_hot(hot_mgr),
                [_col("id")],
                engine,
                300,
                MagicMock(),
                {},
                values_cte_entries,
                column_types={"id": "integer", "name": "varchar"},
                whole=False,
            )
        assert values_cte_entries["pets"].rows == [{"id": 1}]
        assert hot_mgr._hot_tables == {}


# ---------------------------------------------------------------------------
# _promote_joined_from_pg
# ---------------------------------------------------------------------------


_FILLS = "provisa.api.data.materialization._mat_fetch_rows_from_fills"


class TestPromoteJoinedFromFills:
    async def test_promotes_within_threshold(self):
        hot_mgr = _hot_manager()
        loc = CacheLocation("cat", "sch", "relational")
        ep = SimpleNamespace(table_name="pets")
        with patch(_FILLS, new=AsyncMock(return_value=[{"id": 1, "name": "Fido"}])):
            await _promote_joined_from_fills(
                SimpleNamespace(),
                ep,
                "pets",
                _statement_hot(hot_mgr),
                ["id", "name"],
                set(),
                loc,
                500,
                {"id": "integer", "name": "varchar"},
            )
        assert hot_mgr._hot_tables[PETS].rows == [{"id": 1, "name": "Fido"}]
        assert hot_mgr._hot_tables[PETS].column_types == {"id": "integer", "name": "varchar"}

    async def test_over_threshold_not_promoted(self):
        hot_mgr = _hot_manager()
        loc = CacheLocation("cat", "sch", "relational")
        with patch(_FILLS, new=AsyncMock(return_value=[{"id": i} for i in range(5)])):
            await _promote_joined_from_fills(
                SimpleNamespace(),
                SimpleNamespace(table_name="pets"),
                "pets",
                _statement_hot(hot_mgr),
                ["id"],
                set(),
                loc,
                2,
                {"id": "integer", "name": "varchar"},
            )
        assert hot_mgr._hot_tables == {}

    async def test_fetch_failure_swallowed(self):
        hot_mgr = _hot_manager()
        loc = CacheLocation("cat", "sch", "relational")
        with patch(_FILLS, new=AsyncMock(side_effect=RuntimeError("down"))):
            # Must not raise — best-effort promotion for a later request.
            await _promote_joined_from_fills(
                SimpleNamespace(),
                SimpleNamespace(table_name="pets"),
                "pets",
                _statement_hot(hot_mgr),
                ["id"],
                set(),
                loc,
                500,
                {"id": "integer", "name": "varchar"},
            )
        assert hot_mgr._hot_tables == {}


def _ep(columns):
    return SimpleNamespace(
        source_id="src",
        table_name="pets",
        ttl=60,
        columns=columns,
        promotions=[],
        default_params={},
        response_normalizer=None,
        query_template=None,
    )


def _col(name, param_type=None, param_only=False):
    return ApiColumn(
        name=name, type=ApiColumnType.string, param_type=param_type, param_only=param_only
    )


class TestMatApiEpTable:
    async def test_no_response_columns_skips(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        # param_only: a path param that does NOT also appear in the response, so the endpoint
        # projects nothing and materialization has to skip it.
        ep = _ep([_col("id", param_type="path", param_only=True)])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        with (
            patch("provisa.api_source.engine_cache.cache_location") as m_loc,
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
        ):
            m_loc.return_value = CacheLocation("cat", "sch", "relational")
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert cache_rewrites == {}
        assert values_cte_entries == {}

    async def test_in_process_cache_hit(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=True),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert cache_rewrites["pets"] == (loc, "r_x")

    async def test_cache_miss_pg_hydrate_then_store(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch(_FILLS, new=AsyncMock(return_value=[{"id": 1}])),
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert "pets" in values_cte_entries
        assert values_cte_entries["pets"].rows == [{"id": 1}]

    async def test_merged_param_and_response_column_is_still_projected(self):
        """A query param whose name collides with a response field is merged into one column
        carrying both. It holds a response value, so it must be read from the fills."""
        fills = AsyncMock(return_value=[{"id": 1, "status": "sold"}])
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
        )
        ep = _ep([_col("id"), _col("status", param_type="query")])
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch(_FILLS, new=fills),
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                {},
                values_cte_entries,
                registration=_pets_row("src"),
            )

        # The projection is the col_set the step asks the fills for, which dropped `status` while
        # the response set was keyed on param_type.
        assert fills.await_args.args[1] == ["id", "status"]
        assert values_cte_entries["pets"].rows == [{"id": 1, "status": "sold"}]

    async def test_cache_hit_promotes_when_hot_mgr(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        hot_mgr = _hot_manager()
        with (
            patch(_FILLS, new=AsyncMock(return_value=[{"id": 1}])),
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=True),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(hot_mgr),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
            # REQ-1882: promotion is detached onto a background worker thread — wait (bounded)
            # for it, with the fills still standing in for the store.
            deadline = asyncio.get_running_loop().time() + 5
            while PETS not in hot_mgr._hot_tables and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.01)
        assert cache_rewrites["pets"] == (loc, "r_x")
        assert PETS in hot_mgr._hot_tables

    async def test_secondary_table_exists_cache_hit(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=True),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert cache_rewrites["pets"] == (loc, "r_x")

    async def test_a_path_param_not_given_is_refused_never_skipped(self):
        """REQ-1986: a read that reaches the endpoint without its path parameter is refused
        naming it. It was once logged and skipped, and the table answered as if it held no row."""
        from provisa.core.parameter_binding import ParameterRequired

        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id"), _col("owner_id", param_type=ParamType.path)])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
        ):
            with pytest.raises(ParameterRequired, match="owner_id"):
                await _mat_api_ep_table(
                    "pets",
                    ep,
                    state,
                    _statement_hot(),
                    500,
                    set(),
                    cache_rewrites,
                    values_cte_entries,
                    registration=_pets_row("src"),
                )
        assert cache_rewrites == {}
        assert values_cte_entries == {}

    async def test_path_param_resolved_from_nf_args_materializes(self):
        """A required-path-param endpoint (e.g. get_pet_by_id keyed by petId) must resolve
        the param from nf_args and call the REST fallback with it, instead of unconditionally
        skipping — mirrors the graphql_remote required_args resolution branch above."""
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id"), _col("petId", param_type=ParamType.path)])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        rest_result = SimpleNamespace(from_cache=False, rows=[{"id": 1}])
        m_handle = AsyncMock(return_value=rest_result)
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch("provisa.api_source.router_integration.handle_api_query", new=m_handle),
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                nf_args={"petId": "1"},
                registration=_pets_row("src"),
            )
        assert values_cte_entries["pets"].rows == [{"id": 1}]
        assert m_handle.await_args is not None
        assert m_handle.await_args.args[1] == {"petId": "1"}

    async def test_rest_already_cached_returns_without_storing(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        rest_result = SimpleNamespace(from_cache=True, rows=[])
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch(
                "provisa.api_source.router_integration.handle_api_query",
                new=AsyncMock(return_value=rest_result),
            ),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert cache_rewrites["pets"] == (loc, "r_x")
        assert values_cte_entries == {}

    async def test_pg_miss_then_rest_fallback(self):
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        rest_result = SimpleNamespace(from_cache=False, rows=[{"id": 7}])
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch(
                "provisa.api_source.router_integration.handle_api_query",
                new=AsyncMock(return_value=rest_result),
            ),
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert values_cte_entries["pets"].rows == [{"id": 7}]

    async def test_a_failed_fills_read_fails_the_query_without_a_rest_fetch(self):
        """REQ-1661 (amended 2026-09-30): the fills read failing is an error, not a cue to
        fetch the rows from REST instead."""
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
        )
        rest = AsyncMock()
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch(_FILLS, new=AsyncMock(side_effect=RuntimeError("store down"))),
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch("provisa.api.data.materialization._mat_fetch_rows_from_rest", new=rest),
            pytest.raises(RuntimeError, match="store down"),
        ):
            await _mat_api_ep_table(
                "pets",
                _ep([_col("id")]),
                state,
                _statement_hot(),
                500,
                set(),
                {},
                {},
                registration=_pets_row("src"),
            )
        rest.assert_not_awaited()

    async def test_a_failed_rest_fetch_fails_the_query(self):
        """REQ-1661 (amended 2026-09-30): an expired API cache whose live re-fetch fails raises
        the fetch's cause -- never logged and skipped, leaving the engine to answer from stale
        cached rows."""
        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            model_db=None,
            tenant_db=None,
        )
        ep = _ep([_col("id")])
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        loc = CacheLocation("cat", "sch", "relational")
        with (
            patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch(
                "provisa.api_source.router_integration.handle_api_query",
                new=AsyncMock(side_effect=RuntimeError("rest down")),
            ),
            pytest.raises(RuntimeError, match="rest down"),
        ):
            await _mat_api_ep_table(
                "pets",
                ep,
                state,
                _statement_hot(),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert cache_rewrites == {}
        assert values_cte_entries == {}


# ---------------------------------------------------------------------------
# _mat_gql_remote_table
# ---------------------------------------------------------------------------


def _gql_reg():
    return {"source_id": "ghsrc", "url": "https://example.test/graphql"}


def _gql_tbl():
    return {
        "name": "Pet",
        "field_name": "pets",
        "columns": [{"name": "id", "type": "integer"}, {"name": "name", "type": "text"}],
    }


def _gql_registration(**table):
    """The registered ``pets`` table: no parameter, so it keeps for the TTL chain (REQ-1986)."""
    return {
        "table_name": "pets",
        "source_id": "ghsrc",
        "columns": [
            {
                "column_name": "id",
                "data_type": "integer",
                "gql_selection": None,
                "missing_at_source": False,
            },
            {
                "column_name": "name",
                "data_type": "text",
                "gql_selection": None,
                "missing_at_source": False,
            },
        ],
        "cache_ttl": 300,
        **table,
    }


class TestMatGqlRemoteTable:
    async def test_sqlite_store_inlines_without_caching(self):
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "sqlite:///x.db",
                cache_catalog=lambda: "cat",
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        with patch(
            "provisa.graphql_remote.executor.execute_remote",
            new=AsyncMock(return_value=RemoteAnswer([{"id": 1, "name": "Fido"}])),
        ):
            await _mat_gql_remote_table(
                "pets",
                _gql_reg(),
                _gql_tbl(),
                state,
                _statement_hot(),
                500,
                cache_rewrites,
                values_cte_entries,
                registration=_gql_registration(),
            )
        assert cache_rewrites == {}
        assert values_cte_entries["pets"].rows == [{"id": 1, "name": "Fido"}]

    async def test_engine_cache_hit_registers_rewrite(self):
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=True),
        ):
            await _mat_gql_remote_table(
                "pets",
                _gql_reg(),
                _gql_tbl(),
                state,
                _statement_hot(),
                500,
                cache_rewrites,
                values_cte_entries,
                registration=_gql_registration(),
            )
        assert "pets" in cache_rewrites
        assert values_cte_entries == {}

    async def test_engine_cache_miss_fetches_and_lands(self):
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch(
                "provisa.graphql_remote.executor.execute_remote",
                new=AsyncMock(return_value=RemoteAnswer([{"id": 1, "name": "Fido"}])),
            ),
            patch("provisa.api_source.engine_cache.land_api_cache", new=AsyncMock()),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_gql_remote_table(
                "pets",
                _gql_reg(),
                _gql_tbl(),
                state,
                _statement_hot(),
                500,
                cache_rewrites,
                values_cte_entries,
                registration=_gql_registration(),
            )
        # Small result (1 row <= hot threshold) → inlined as VALUES CTE, not cache rewrite.
        assert values_cte_entries["pets"].rows == [{"id": 1, "name": "Fido"}]
        assert cache_rewrites == {}

    async def test_fetch_failure_raises_runtime_error(self):
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch(
                "provisa.graphql_remote.executor.execute_remote",
                new=AsyncMock(side_effect=RuntimeError("remote down")),
            ),
        ):
            with pytest.raises(RuntimeError, match="GQL remote fetch failed"):
                await _mat_gql_remote_table(
                    "pets",
                    _gql_reg(),
                    _gql_tbl(),
                    state,
                    _statement_hot(),
                    500,
                    {},
                    {},
                    registration=_gql_registration(),
                )

    async def test_landing_failure_fails_the_read(self):
        """A landing that fails is raised (REQ-1661), never logged and the statement rewritten to
        the cache table it did not write: no rewrite, no inline rows, no drop scheduled."""
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        cache_rewrites: dict = {}
        values_cte_entries: dict = {}
        drop = MagicMock()
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch(
                "provisa.graphql_remote.executor.execute_remote",
                new=AsyncMock(return_value=RemoteAnswer([{"id": 1, "name": "Fido"}])),
            ),
            patch(
                "provisa.api_source.engine_cache.land_api_cache",
                new=AsyncMock(side_effect=OSError("store refused")),
            ),
            patch("provisa.api_source.engine_cache.schedule_drop", new=drop),
        ):
            with pytest.raises(RuntimeError, match="GQL remote landing failed for 'pets'"):
                await _mat_gql_remote_table(
                    "pets",
                    _gql_reg(),
                    _gql_tbl(),
                    state,
                    _statement_hot(),
                    500,
                    cache_rewrites,
                    values_cte_entries,
                    registration=_gql_registration(),
                )
        assert cache_rewrites == {} and values_cte_entries == {}
        drop.assert_not_called()


# ---------------------------------------------------------------------------
# _materialize_api_to_engine_cache
# ---------------------------------------------------------------------------


class TestMaterializeApiToEngineCache:
    async def test_no_api_tables_returns_empty(self):
        state = SimpleNamespace(hot_manager=None)
        rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
            "SELECT 1", state, table_ids=[PETS]
        )
        assert rewrites == {}
        assert ctes == {}
        assert dropped == {}

    async def test_hot_table_short_circuits(self):
        from provisa.cache.hot_tables import HotTableEntry

        entry = HotTableEntry(
            table_id=PETS,
            table_name="pets",
            catalog="cat",
            schema="sch",
            pk_column="id",
            rows=[{"id": 1}],
            column_names=["id"],
        )
        hot_mgr = SimpleNamespace(
            entries_for=lambda table_ids: {PETS: entry} if PETS in table_ids else {},
            auto_threshold=500,
        )
        state = SimpleNamespace(
            hot_manager=hot_mgr,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({}),
            source_types={"src": "openapi"},
            tables=[{"id": PETS, "source_id": "src", "table_name": "pets", "columns": []}],
            # A manager-held entry (not is_api) is inlined only where the engine holds it
            # exactly (REQ-2171): the state carries the federation engine, as the app's does.
            federation_engine=SimpleNamespace(engine=SimpleNamespace(dialect="duckdb")),
        )
        rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
            "SELECT * FROM pets", state, table_ids=[PETS]
        )
        assert rewrites == {}
        assert ctes["pets"] is entry
        assert dropped == {}

    async def test_an_api_endpoint_table_needs_no_control_plane(self):
        """The fills are in the store: an API endpoint table is materialized whether or not a
        tenant plane is open."""
        ep = _ep([_col("id")])
        state = SimpleNamespace(
            hot_manager=None,
            api_endpoints={("src", "pets"): ep},
            replica_routes=ReplicaRoutes(),
            # The registered table the statement reads: its endpoint is keyed by source and name.
            source_types={"src": "openapi"},
            tables=[{"id": PETS, "source_id": "src", "table_name": "pets", "columns": []}],
            graphql_remote_sources=held_remote({}),
            model_db=None,
            tenant_db=None,
        )
        loc = CacheLocation("cat", "sch", "relational")

        async def materialized(tn, ep, state, hot_mgr, threshold, meta, rewrites, ctes, **kw):
            rewrites[tn] = (loc, "r_x")

        step = AsyncMock(side_effect=materialized)
        with patch("provisa.api.data.materialization._mat_api_ep_table", new=step):
            rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
                "SELECT * FROM pets", state, table_ids=[PETS]
            )
        assert step.await_args.args[:2] == ("pets", ep)
        assert (rewrites, ctes, dropped) == ({"pets": (loc, "r_x")}, {}, {})

    async def test_a_sparql_tables_call_carries_the_statements_narrowed_query(self):
        """REQ-2138: the conditions and LIMIT a statement puts on a SPARQL table are sent in its
        query, as an argument of the call, so its answer is kept apart from the whole table's."""
        from provisa.api_source.models import ApiEndpoint

        ep = ApiEndpoint(
            source_id="src",
            path="/sparql",
            method="POST",
            table_name="pets",
            columns=[_col("name")],
            body_encoding="form",
            query_template="SELECT ?name WHERE { ?p <urn:name> ?name }",
            response_normalizer="sparql_bindings",
        )
        state = SimpleNamespace(
            hot_manager=None,
            api_endpoints={("src", "pets"): ep},
            replica_routes=ReplicaRoutes(),
            source_types={"src": "openapi"},
            tables=[{"id": PETS, "source_id": "src", "table_name": "pets", "columns": []}],
            graphql_remote_sources=held_remote({}),
        )
        step = AsyncMock()
        with patch("provisa.api.data.materialization._mat_api_ep_table", new=step):
            await _materialize_api_to_engine_cache(
                "SELECT name FROM pets WHERE name = 'Rex' LIMIT 2", state, table_ids=[PETS]
            )
        assert step.await_args.kwargs["pushed"] == {
            "query": "SELECT * WHERE {\n"
            "  { SELECT ?name WHERE { ?p <urn:name> ?name } }\n"
            '  FILTER(STR(?name) = "Rex")\n'
            "}\nLIMIT 2"
        }

    async def test_gql_remote_missing_required_arg_drops_branch(self):
        # REQ-1986: in a sweep (a UNION) a table lacking a required parameter is left out; its
        # parameter is the registered table's column, required by the remote schema.
        reg = {
            "source_id": "ghsrc",
            "url": "https://example.test/graphql",
            "tables": [
                {
                    "sql_name": "pets",
                    "name": "Pet",
                    "field_name": "pets",
                    "required_args": [{"name": "name"}],
                    "columns": [{"name": "id", "type": "integer"}],
                }
            ],
        }
        name = {
            "column_name": "_nf_name",
            "data_type": "text",
            "native_filter_type": "graphql_arg",
            "native_filter_required": True,
            "required_by_steward": False,
        }
        state = SimpleNamespace(
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({"ghsrc": reg}),
            source_types={"ghsrc": "graphql_remote", "pg": "postgresql"},
            tables=[
                {"id": PETS, "source_id": "ghsrc", "table_name": "pets", "columns": [name]},
                {"id": 8, "source_id": "pg", "table_name": "owners", "columns": []},
            ],
        )
        rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
            "SELECT id FROM pets UNION ALL SELECT id FROM owners",
            state,
            nf_args={},
            table_ids=[PETS, 8],
        )
        assert dropped == {
            "pets": "requires the parameter(s) ['name']: give each a value (a WHERE condition on "
            "its column in SQL, an argument in GraphQL)"
        }
        assert rewrites == {}
        assert ctes == {}

    async def test_unmaterializable_api_table_dropped(self):
        state = SimpleNamespace(
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({}),
        )
        # 'pets' is not a known API endpoint nor a graphql_remote table → falls through
        # the `if ep is None:` branch's `continue`, never reaching dropped_tables — verify
        # a genuinely unknown table produces no rewrite/cte and no crash.
        rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
            "SELECT * FROM pets", state, table_ids=[PETS]
        )
        assert rewrites == {}
        assert ctes == {}
        assert dropped == {}

    async def test_gql_remote_required_arg_resolved_materializes(self):
        reg = {
            "source_id": "ghsrc",
            "url": "https://example.test/graphql",
            "tables": [
                {
                    "sql_name": "pets",
                    "name": "Pet",
                    "field_name": "pets",
                    "required_args": [{"name": "name"}],
                    "columns": [{"name": "id", "type": "integer"}],
                }
            ],
        }
        state = SimpleNamespace(
            source_types={"ghsrc": "graphql_remote"},
            tables=[_pets_row("ghsrc")],
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({"ghsrc": reg}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=True),
        ):
            rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
                "SELECT * FROM pets", state, nf_args={"name": "Fido"}, table_ids=[PETS]
            )
        assert dropped == {}
        assert "pets" in rewrites

    async def test_gql_remote_no_required_args_materializes(self):
        reg = {
            "source_id": "ghsrc",
            "url": "https://example.test/graphql",
            "tables": [
                {
                    "sql_name": "pets",
                    "name": "Pet",
                    "field_name": "pets",
                    "columns": [{"name": "id", "type": "integer"}],
                }
            ],
        }
        state = SimpleNamespace(
            source_types={"ghsrc": "graphql_remote"},
            tables=[_pets_row("ghsrc")],
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({"ghsrc": reg}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=True),
        ):
            rewrites, ctes, dropped = await _materialize_api_to_engine_cache(
                "SELECT * FROM pets", state, table_ids=[PETS]
            )
        assert dropped == {}
        assert "pets" in rewrites

    async def test_a_failed_gql_remote_branch_fails_the_query(self):
        """REQ-1661 (amended 2026-09-30): an unreachable remote fails the whole query -- its
        UNION branch is never dropped to return the other branches' rows as if complete."""
        reg = {
            "source_id": "ghsrc",
            "url": "https://example.test/graphql",
            "tables": [
                {
                    "sql_name": "pets",
                    "name": "Pet",
                    "field_name": "pets",
                    "columns": [{"name": "id", "type": "integer"}],
                }
            ],
        }
        state = SimpleNamespace(
            source_types={"ghsrc": "graphql_remote"},
            tables=[_pets_row("ghsrc")],
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({"ghsrc": reg}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(
                graphql_remote=SimpleNamespace(max_list_items=100, max_rows=10000)
            ),
        )
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch(
                "provisa.graphql_remote.executor.execute_remote",
                new=AsyncMock(side_effect=RuntimeError("remote down")),
            ),
            pytest.raises(RuntimeError, match="remote down"),
        ):
            await _materialize_api_to_engine_cache("SELECT * FROM pets", state, table_ids=[PETS])

    async def test_an_endpoint_read_without_its_path_param_is_refused_not_dropped(self):
        """REQ-1986: it was once dropped from the statement as "could not be materialized"."""
        from provisa.core.parameter_binding import ParameterRequired

        ep = _ep([_col("id"), _col("owner_id", param_type=ParamType.path)])
        state = SimpleNamespace(
            hot_manager=None,
            api_endpoints={("src", "pets"): ep},
            replica_routes=ReplicaRoutes(),
            # The registered table the statement reads: its endpoint is keyed by source and name.
            source_types={"src": "openapi"},
            tables=[{"id": PETS, "source_id": "src", "table_name": "pets", "columns": []}],
            graphql_remote_sources=held_remote({}),
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
            # Non-None so `_has_pg_pool` is True and execution reaches the
            # post-call drop-check branch instead of the earlier `continue`. The cache read
            # succeeds with no rows; the missing path param is what leaves it unmaterialized.
            tenant_db=SimpleNamespace(
                acquire=lambda: _FakeAcquireCtx(AsyncMock(fetch=AsyncMock(return_value=[])))
            ),
        )
        with (
            patch("provisa.api_source.engine_cache.cache_location") as m_loc,
            patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
        ):
            m_loc.return_value = CacheLocation("cat", "sch", "relational")
            with pytest.raises(ParameterRequired, match="owner_id"):
                await _materialize_api_to_engine_cache(
                    "SELECT * FROM pets", state, table_ids=[PETS]
                )

    async def test_a_failed_grpc_branch_fails_the_query(self):
        """REQ-1661 (amended 2026-09-30): a failed gRPC remote fetch fails the query instead of
        dropping its UNION branch. (An OpenAPI table is an API endpoint: the endpoint tests.)"""
        state = SimpleNamespace(
            source_types={"grpc_src": "grpc_remote"},
            tables=[_pets_row("grpc_src")],
            hot_manager=None,
            api_endpoints={},
            replica_routes=ReplicaRoutes(),
            graphql_remote_sources=held_remote({}),
        )
        m = "provisa.api.data.materialization"
        reg = ("grpcsrc", object(), object())
        with (
            patch(f"{m}._lookup_grpc_remote_table", return_value=reg),
            # REQ-1914: the read takes the registration for its model's version.
            patch(f"{m}._called_grpc_remote_table", return_value=reg[1:]),
            patch(
                f"{m}._mat_grpc_remote_table",
                new=AsyncMock(side_effect=ConnectionError("remote 500")),
            ),
            pytest.raises(ConnectionError, match="remote 500"),
        ):
            await _materialize_api_to_engine_cache(
                "SELECT id FROM pets UNION ALL SELECT id FROM pets", state, table_ids=[PETS]
            )


class TestMatGqlRemoteTableCut:
    """REQ-1350: a remote GraphQL answer cut at max_rows is this statement's alone."""

    async def test_a_cut_answer_lands_under_a_name_of_its_own_and_is_never_held_hot(self):
        state = SimpleNamespace(
            graphql_remote_sources=held_remote({}),
            org_id="default",
            federation_engine=SimpleNamespace(
                materialize_store_dsn=lambda: "postgresql://x/y",
                cache_catalog=lambda: "cat",
                isolated_sync=_fake_isolated_sync,
            ),
            config=SimpleNamespace(graphql_remote=SimpleNamespace(max_list_items=100, max_rows=1)),
        )
        landed: list[str] = []

        async def land(engine, loc, tbl, rows, cols):
            landed.append(tbl)

        hot_mgr = _hot_manager()
        first: dict = {}
        with (
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch(
                "provisa.graphql_remote.executor.execute_remote",
                new=AsyncMock(return_value=RemoteAnswer([{"id": 1, "name": "Fido"}], cut=True)),
            ),
            patch("provisa.api_source.engine_cache.land_api_cache", new=land),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            await _mat_gql_remote_table(
                "pets",
                _gql_reg(),
                _gql_tbl(),
                state,
                _statement_hot(hot_mgr),
                500,
                {},
                first,
                registration=_gql_registration(),
            )
            await _mat_gql_remote_table(
                "pets",
                _gql_reg(),
                _gql_tbl(),
                state,
                _statement_hot(hot_mgr),
                500,
                {},
                {},
                registration=_gql_registration(),
            )
        assert len(set(landed)) == 2  # each cut statement lands its own, found by no other
        assert hot_mgr._hot_tables == {}
        assert first["pets"].rows == [{"id": 1, "name": "Fido"}]  # this statement reads it


class TestMatApiEpTableCut:
    """REQ-1350: an API answer cut at max_pages, warned earlier in the statement, is landed under a
    name of the statement's own and never held hot -- on the pipeline's API stage, which every
    surface's statement reaches (Cypher over HTTP included, since its own API terminal is gone)."""

    async def test_a_cut_answer_lands_under_its_own_name_and_is_never_promoted(self):
        from provisa.core.statement_warnings import ServerWarning, collecting, warn

        state = SimpleNamespace(
            api_sources={},
            org_id="default",
            source_federation_hints={},
            federation_engine=MagicMock(),
            source_cache={},
            response_cache_default_ttl=300,
        )
        named: list[dict] = []

        def table_name(source_id, tn, args):
            named.append(dict(args))
            return f"pets_{len(named)}"

        hot_mgr = _hot_manager()
        values_cte_entries: dict = {}
        cache_rewrites: dict = {}
        with (
            collecting(),
            patch(_FILLS, new=AsyncMock(return_value=[{"id": 1}])),
            patch(
                "provisa.api_source.engine_cache.cache_location",
                return_value=CacheLocation("cat", "sch", "relational"),
            ),
            patch("provisa.api_source.engine_cache.cache_table_name", side_effect=table_name),
            patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
            patch("provisa.api_source.engine_cache.ensure_cache_schema"),
            patch("provisa.api_source.engine_cache.table_exists", return_value=False),
            patch("provisa.api_source.engine_cache.create_and_insert"),
            patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
        ):
            warn(
                ServerWarning(
                    code="api.answer_cut",
                    message="the answer for pets was cut at max_pages=1 (2 rows)",
                    params={"table": "pets", "max_pages": 1, "rows": 2},
                )
            )
            await _mat_api_ep_table(
                "pets",
                _ep([_col("id")]),
                state,
                _statement_hot(hot_mgr),
                500,
                set(),
                cache_rewrites,
                values_cte_entries,
                registration=_pets_row("src"),
            )
        assert any("__cut__" in args for args in named), named  # a name of this statement's own
        assert values_cte_entries["pets"].rows == [{"id": 1}]  # the statement reads its rows
        assert hot_mgr._hot_tables == {}  # never held as the table's rows


# --- a live fetch is stored once, under the columns the statement reads --------------------------


async def test_a_first_read_of_a_table_with_a_parameter_column_is_stored_once_and_read_back():
    """An endpoint with a parameter that is no response field (a list's ``limit``) and no default
    parameters. Its first read wrote the rows twice into one cache table -- once by the fetch
    with the parameter column, once by the statement without it -- and the second write failed
    on the column count (every Stripe list). The rows are stored once, and the next read is
    served from the table without calling the remote again."""
    import duckdb
    import httpx
    import respx

    from provisa.api_source import engine_cache
    from provisa.api_source.models import ApiEndpoint, ApiSource
    from provisa.executor.session import EngineSession

    engine_cache._SCHEMA_EXISTS_CACHE.clear()
    engine_cache._TABLE_EXISTS_CACHE.clear()
    con = duckdb.connect()

    @contextmanager
    def isolated_sync():
        yield EngineSession(con, dialect="duckdb", placeholder="?")

    async def landed_table_exists(*, schema: str, table: str) -> bool:
        # The store is this DuckDB connection: its own catalog says what is landed.
        return bool(
            con.execute(
                "SELECT 1 FROM duckdb_tables() WHERE schema_name = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )

    engine = SimpleNamespace(isolated_sync=isolated_sync, landed_table_exists=landed_table_exists)
    state = SimpleNamespace(
        api_sources={"src": ApiSource(id="src", type="openapi", base_url="https://pay.test")},
        org_id="default",
        source_federation_hints={},
        federation_engine=engine,
        source_cache={},
        response_cache_default_ttl=300,
    )
    ep = ApiEndpoint(
        source_id="src",
        path="/customers",
        table_name="customers",
        ttl=60,
        columns=[
            ApiColumn(name="id", type=ApiColumnType.string),
            ApiColumn(name="name", type=ApiColumnType.string),
            ApiColumn(
                name="limit",
                type=ApiColumnType.integer,
                param_type=ParamType.query,
                param_only=True,
            ),
        ],
    )
    customers = [{"id": f"cus_{n}", "name": f"n{n}"} for n in range(3)]
    loc = CacheLocation("memory", "api_cache", "relational")
    with (
        respx.mock,
        patch(_FILLS, new=AsyncMock(return_value=[])),
        patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
        patch("provisa.api_source.engine_cache._scope", lambda: "scope"),
        patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
    ):
        route = respx.get("https://pay.test/customers").mock(
            return_value=httpx.Response(200, json=customers)
        )
        first: dict = {}
        await _mat_api_ep_table(
            "customers",
            ep,
            state,
            _statement_hot(),
            1,
            set(),
            first,
            {},
            registration=_pets_row("src"),
        )
        (_loc, table) = first["customers"]  # above the hot threshold: read from the cache table
        stored = con.execute(f'SELECT id, name FROM memory.api_cache."{table}" ORDER BY id')
        assert stored.fetchall() == [(c["id"], c["name"]) for c in customers]  # once, not twice
        assert [d[0] for d in stored.description] == ["id", "name"]

        again: dict = {}
        await _mat_api_ep_table(
            "customers",
            ep,
            state,
            _statement_hot(),
            1,
            set(),
            again,
            {},
            registration=_pets_row("src"),
        )
        assert again == first and route.call_count == 1  # a hit: the remote is not called again
    engine_cache._SCHEMA_EXISTS_CACHE.clear()
    engine_cache._TABLE_EXISTS_CACHE.clear()
