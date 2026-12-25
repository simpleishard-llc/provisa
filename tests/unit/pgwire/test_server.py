# Copyright (c) 2026 Kenneth Stott
# Canary: f6a7b8c9-d0e1-2345-f012-567890123456
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Phase 1 pgwire server unit tests.

Tests the ProvisaQueryResult adapter and the ProvisaSession catalog path
without starting a real TCP server or touching the full app stack.
"""

from __future__ import annotations

import datetime
import decimal

import pytest
import sqlglot

from provisa.executor.result import QueryResult as EngineResult
from provisa.executor.result import StreamingQueryResult
from provisa.pgwire.server import ProvisaQueryResult, _infer_bvtype, _tag_from_sql
from provisa.core.ir_arrow import row_batch
from tests.bound_statements import engine_args, physical_bound
from tests.unit.pgwire.result_rows import rows_of
from buenavista.core import BVType
from provisa.pgwire.client_statement import ClientStatement


class TestTagFromSql:
    def test_set(self):
        assert _tag_from_sql("SET search_path TO public") == "SET"

    def test_begin(self):
        assert _tag_from_sql("BEGIN") == "BEGIN"

    def test_commit(self):
        assert _tag_from_sql("COMMIT") == "COMMIT"

    def test_rollback(self):
        assert _tag_from_sql("ROLLBACK") == "ROLLBACK"

    def test_start_transaction(self):
        assert _tag_from_sql("START TRANSACTION") == "START"

    def test_select_returns_empty(self):
        assert _tag_from_sql("SELECT 1") == ""

    def test_empty_returns_empty(self):
        assert _tag_from_sql("") == ""


class TestInferBvtype:
    def test_int(self):
        rows = [(42,)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.BIGINT

    def test_bool_before_int(self):
        rows = [(True,)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.BOOL

    def test_float(self):
        rows = [(3.14,)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.FLOAT

    def test_decimal(self):
        rows = [(decimal.Decimal("1.5"),)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.DECIMAL

    def test_datetime(self):
        rows = [(datetime.datetime(2024, 1, 1),)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.TIMESTAMP

    def test_date(self):
        rows = [(datetime.date(2024, 1, 1),)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.DATE

    def test_time(self):
        rows = [(datetime.time(12, 0),)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.TIME

    def test_dict_json(self):
        rows = [({"key": "val"},)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.JSON

    def test_list_integer_array(self):
        rows = [([1, 2, 3],)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.INTEGERARRAY

    def test_list_string_array(self):
        rows = [(["a", "b"],)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.STRINGARRAY

    def test_list_empty_json(self):
        rows = [([],)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.JSON

    def test_str(self):
        rows = [("hello",)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.TEXT

    def test_none_falls_through_to_text(self):
        rows = [(None,)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.TEXT

    def test_none_then_int(self):
        rows = [(None,), (5,)]
        assert _infer_bvtype(row_batch(rows, ["c"]), 0) == BVType.BIGINT


class TestProvisaQueryResult:
    def _make(self, rows, cols, sql="SELECT 1"):
        tr = EngineResult(rows=rows, column_names=cols)
        return ProvisaQueryResult(tr, ClientStatement(sql))

    def test_has_results_with_columns(self):
        qr = self._make([], ["id", "name"])
        assert qr.has_results() is True

    def test_has_results_false_when_no_columns(self):
        qr = self._make([], [], sql="SET x=1")
        assert qr.has_results() is False

    def test_column_count(self):
        qr = self._make([], ["a", "b", "c"])
        assert qr.column_count() == 3

    def test_column_name(self):
        qr = self._make([(1,)], ["id"])
        name, _ = qr.column(0)
        assert name == "id"

    def test_column_type_inferred(self):
        qr = self._make([(1,)], ["id"])
        _, bvtype = qr.column(0)
        assert bvtype == BVType.BIGINT

    def test_rows_iterator(self):
        qr = self._make([(1, "a"), (2, "b")], ["id", "name"])
        rows = [tuple(r) for r in rows_of(qr)]
        assert rows == [(1, "a"), (2, "b")]

    def test_status_set(self):
        qr = self._make([], [], sql="SET x=1")
        assert qr.status() == "SET"

    def test_status_begin(self):
        qr = self._make([], [], sql="BEGIN")
        assert qr.status() == "BEGIN"

    def test_status_ok_fallback(self):
        qr = self._make([], [], sql="SELECT 1")
        assert qr.status() == "OK"


class TestProvisaQueryResultStreaming:
    """REQ-028: the ENGINE route wraps a lazy StreamingQueryResult and drains it on demand."""

    def _stream(self, batches, cols, column_types=None):
        return StreamingQueryResult(iter(batches), column_names=cols, column_types=column_types)

    def test_rows_flatten_across_batches(self):
        stream = self._stream([[(1, "a"), (2, "b")], [(3, "c")]], ["id", "name"])
        qr = ProvisaQueryResult(stream, ClientStatement("SELECT 1"))
        assert [tuple(r) for r in rows_of(qr)] == [(1, "a"), (2, "b"), (3, "c")]

    def test_type_inference_buffers_only_first_batch(self):
        # No column_types → ONE batch is buffered to infer types up front, not the whole result.
        stream = self._stream([[(1,)], [(2,)], [(3,)]], ["id"])
        qr = ProvisaQueryResult(stream, ClientStatement("SELECT 1"))
        # Head buffered → first batch's row counted; the tail is untouched until it is read.
        assert stream.stats.row_count == 1
        assert not stream.stats.done
        _, bvtype = qr.column(0)
        assert bvtype == BVType.BIGINT
        assert [tuple(r) for r in rows_of(qr)] == [(1,), (2,), (3,)]
        assert stream.stats.row_count == 3 and stream.stats.done

    def test_declared_types_skip_buffering(self):
        # column_types present with no None → no head buffered; the stream stays fully lazy.
        stream = self._stream([[(1,)], [(2,)]], ["id"], column_types=["BIGINT"])
        qr = ProvisaQueryResult(stream, ClientStatement("SELECT 1"))
        assert stream.stats.row_count == 0  # nothing pulled at construction
        _, bvtype = qr.column(0)
        assert bvtype == BVType.BIGINT
        assert [tuple(r) for r in rows_of(qr)] == [(1,), (2,)]

    def test_rows_head_peek_not_resent_on_second_call(self):
        # vendor/buenavista's send_data_rows reads each Execute's `limit` rows of a paginated
        # (portal-suspend) fetch from the result's one ResultData, not the whole result at once.
        # A real multi-Execute client (e.g. asyncpg's cursor.fetch(n) against an 80M-row scan)
        # reads many times from the same ProvisaQueryResult. The peeked head batch must be read
        # exactly once across all of those, or every read after the first re-yields it before
        # reaching new rows — confirmed live on perf-bench: large_scan never advanced past its
        # first batch. rows_of(qr, 2) takes an Execute's 2 rows as send_data_rows does.
        stream = self._stream([[(1,), (2,)], [(3,), (4,)]], ["id"])
        qr = ProvisaQueryResult(stream, ClientStatement("SELECT 1"))
        first_execute = [tuple(r) for r in rows_of(qr, 2)]
        second_execute = [tuple(r) for r in rows_of(qr, 2)]
        assert first_execute == [(1,), (2,)]
        assert second_execute == [(3,), (4,)]  # not [(1,), (2,)] again, and not empty
        assert first_execute + second_execute == [(1,), (2,), (3,), (4,)]


class TestProvisaSessionCatalog:
    """Test that ProvisaSession routes catalog queries to catalog.answer."""

    def _make_session(self, role_id="testrole"):
        from provisa.pgwire.server import ProvisaSession

        sess = ProvisaSession()
        sess.role_id = role_id
        return sess

    def _patch_state(self, monkeypatch):
        from unittest.mock import MagicMock

        state = MagicMock()

        # A single-tenant deployment: its catalog serves the one database, provisa.

        state.multitenancy = False
        ctx = MagicMock()
        ctx.tables = {}
        state.contexts = {"testrole": ctx}
        state.schema_build_cache = {"column_types": {}}
        monkeypatch.setattr("provisa.api.app.state", state)
        return state

    def test_set_returns_no_columns(self, monkeypatch):
        self._patch_state(monkeypatch)
        sess = self._make_session()
        result = sess.execute_sql("SET search_path TO public")
        assert result.has_results() is False

    def test_show_server_version(self, monkeypatch):
        self._patch_state(monkeypatch)
        sess = self._make_session()
        result = sess.execute_sql("SHOW server_version")
        assert result.has_results() is True
        rows = [tuple(r) for r in rows_of(result)]
        assert len(rows) == 1
        assert "provisa" in rows[0][0]

    def test_pg_namespace(self, monkeypatch):
        self._patch_state(monkeypatch)
        sess = self._make_session()
        result = sess.execute_sql("SELECT nspname FROM pg_catalog.pg_namespace")
        assert result.has_results() is True
        ns_names = [r[0] for r in rows_of(result)]
        assert "public" in ns_names

    def test_no_role_raises(self, monkeypatch):
        self._patch_state(monkeypatch)
        from provisa.pgwire.server import ProvisaSession

        sess = ProvisaSession()
        with pytest.raises(RuntimeError, match="Not authenticated"):
            sess.execute_sql("SELECT * FROM dogs")


class TestProvisaSessionEngineStreaming:
    """REQ-028: an ENGINE plan drains the engine's SYNC streaming terminal on the worker thread."""

    def test_engine_route_streams_via_sync_terminal(self, monkeypatch):
        from unittest.mock import MagicMock

        from provisa.pgwire import _pipeline
        from provisa.pgwire._pipeline import _Plan, _mint_stamp
        from provisa.transpiler.router import Route
        from provisa.pgwire.server import ProvisaSession

        captured = {}

        # A governed ENGINE plan (validly stamped so require_governed_plan passes).
        plan = _Plan(
            approval_asked=False,
            read_table_ids=(),
            route=Route.ENGINE,
            sql="select 1",
            source_id="s",
            dialect="postgres",
            exec_params=[7],
            physical_sql="SELECT $1",
            # REQ-913: the statement's tree, written with the plan's values at execute time.
            physical_tree=sqlglot.parse_one("SELECT $1", read="postgres"),
            session_hints={"retry_policy": "NONE"},
            stamp=_mint_stamp(),
        )

        async def _govern(
            statement, role_id, params=None, wire_formats=None, *, deliver, as_of=None
        ):
            sql = statement.text
            captured["governed"] = sql
            return plan

        monkeypatch.setattr(_pipeline, "govern_pgwire_plan", _govern)

        def _execute_engine_sync(statement, *, session_hints=None, authorization=None):
            captured["physical_sql"], captured["params"] = engine_args(statement)
            captured["session_hints"] = session_hints
            return StreamingQueryResult(
                iter([[(1,)], [(2,)]]), column_names=["n"], column_types=["BIGINT"]
            )

        state = MagicMock()

        # A single-tenant deployment: its catalog serves the one database, provisa.

        state.multitenancy = False
        state.federation_engine.execute_engine_sync.side_effect = _execute_engine_sync
        state.federation_engine.bound.side_effect = physical_bound
        # REQ-1897: AppState always holds a response-cache store (NoopCacheStore when caching is
        # off); a bare MagicMock would auto-vivify one that "hits" — set the no-op store so this
        # test's ENGINE-route streaming path is exercised, not the cache-HIT short circuit.
        from provisa.cache.store import NoopCacheStore

        state.response_cache_store = NoopCacheStore()
        monkeypatch.setattr("provisa.api.app.state", state)

        from provisa.core.connection_loop import connection_loop

        # The connection thread's loop, bound as ProvisaHandler.handle binds it (REQ-1882).
        with connection_loop():
            sess = ProvisaSession()
            sess.role_id = "alice"
            sess.user_id = "alice"  # REQ-074: authentication sets both; the audit row needs it
            qr = sess.execute_sql("select n from t")
            # session_hints (FTE retry_policy) reach the sync terminal — not silently dropped.
            assert captured["session_hints"] == {"retry_policy": "NONE"}
            assert captured["params"] == [7]
            assert captured["physical_sql"] == "SELECT $1"
            assert [tuple(r) for r in rows_of(qr)] == [(1,), (2,)]
            sess.close()

    def test_engine_route_rejects_ungoverned_plan(self, monkeypatch):
        from unittest.mock import MagicMock

        from provisa.pgwire import _pipeline
        from provisa.pgwire._pipeline import _Plan
        from provisa.transpiler.router import Route
        from provisa.pgwire.server import ProvisaSession

        # No stamp → the single-chokepoint guard must refuse before the engine runs.
        plan = _Plan(
            approval_asked=False,
            read_table_ids=(),
            route=Route.ENGINE,
            sql="select 1",
            source_id="s",
            dialect="postgres",
            physical_sql="SELECT 1",
            stamp=None,
        )

        async def _govern(
            statement, role_id, params=None, wire_formats=None, *, deliver, as_of=None
        ):
            return plan

        monkeypatch.setattr(_pipeline, "govern_pgwire_plan", _govern)
        state = MagicMock()
        # A single-tenant deployment: its catalog serves the one database, provisa.
        state.multitenancy = False
        monkeypatch.setattr("provisa.api.app.state", state)

        from provisa.core.connection_loop import connection_loop

        with connection_loop():
            sess = ProvisaSession()
            sess.role_id = "alice"
            sess.user_id = "alice"  # REQ-074: authentication sets both; the audit row needs it
            try:
                with pytest.raises(PermissionError):
                    sess.execute_sql("select n from t")
                state.federation_engine.execute_engine_sync.assert_not_called()
            finally:
                sess.close()


class TestPgwireDispatchHopCount:
    """REQ-1887: pgwire's ENGINE-route residency prep collapses three sequential loop dispatches
    (``ensure_rows_resident`` + ``pushdown_row_materialize`` + ``ensure_resident``) into one, via
    the shared ``provisa.federation.query_residency.prepare_engine_residency`` also used by Flight
    SQL. Since REQ-1882 (amended 2026-09-29) each dispatch is a run of the connection thread's own
    loop (``ConnectionLoop.run``); spies on it and asserts the post-fix count directly — asserting
    the request still succeeds isn't proof the dispatch count actually dropped."""

    @staticmethod
    def _counting_dispatch(monkeypatch):
        """Wrap the real ``ConnectionLoop.run`` so the coroutine still runs, while recording how
        many times the request entered its event loop."""
        from provisa.core.connection_loop import ConnectionLoop

        real = ConnectionLoop.run
        calls: list = []

        def _counting(self, coro, *, timeout=None):
            calls.append(coro)
            return real(self, coro, timeout=timeout)

        monkeypatch.setattr(ConnectionLoop, "run", _counting)
        return calls

    def test_engine_route_residency_is_two_hops(self, monkeypatch):
        """A governed ENGINE-route statement: govern (1) + residency (1, folds
        ensure_rows_resident + pushdown_row_materialize + ensure_resident) = 2 hops, where it used
        to be 5 (govern + 3 separate residency dispatches + finalize_audit). A streamed read's
        audit record awaits nothing and is built on the connection's thread (REQ-2403)."""
        from unittest.mock import AsyncMock, MagicMock

        from provisa.pgwire import _pipeline
        from provisa.pgwire._pipeline import _Plan, _mint_stamp
        from provisa.transpiler.router import Route
        import provisa.federation.query_residency as residency_mod
        from provisa.pgwire.server import ProvisaSession

        plan = _Plan(
            approval_asked=False,
            read_table_ids=(),
            route=Route.ENGINE,
            sql="select 1",
            source_id="s",
            dialect="postgres",
            exec_params=None,
            physical_sql="SELECT 1",
            # REQ-913: an ENGINE plan always carries its tree; the engine writes it at execute time.
            physical_tree=sqlglot.parse_one("SELECT 1", read="postgres"),
            pk_bounds=[],
            sources=["s"],
            stamp=_mint_stamp(),
        )

        async def _govern(
            statement, role_id, params=None, wire_formats=None, *, deliver, as_of=None
        ):
            return plan

        monkeypatch.setattr(_pipeline, "govern_pgwire_plan", _govern)
        monkeypatch.setattr(residency_mod, "prepare_engine_residency", AsyncMock(return_value=None))
        monkeypatch.setattr(_pipeline, "finalize_audit", AsyncMock(return_value=None))

        state = MagicMock()

        # A single-tenant deployment: its catalog serves the one database, provisa.

        state.multitenancy = False
        state.federation_engine.execute_engine_sync.return_value = MagicMock(
            rows=[(1,)], column_names=["n"]
        )
        state.federation_engine.bound.side_effect = physical_bound
        # REQ-1897: see the identical fix/comment in test_engine_route_streams_via_sync_terminal
        # above -- caching off is the NoopCacheStore.
        from provisa.cache.store import NoopCacheStore

        state.response_cache_store = NoopCacheStore()
        monkeypatch.setattr("provisa.api.app.state", state)

        calls = self._counting_dispatch(monkeypatch)

        from provisa.core.connection_loop import connection_loop

        with connection_loop():
            sess = ProvisaSession()
            sess.role_id = "alice"
            sess.user_id = "alice"
            try:
                sess.execute_sql("select n from t")
                assert len(calls) == 2  # was 5 before REQ-1887, 3 before REQ-2403
            finally:
                sess.close()
