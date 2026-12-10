# Copyright (c) 2026 Kenneth Stott
# Canary: cd71d23b-f96b-4151-9957-74edc7fca3cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Phase 2 pgwire tests: param binding, scalar intercepts, txn fixes, pg_am."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock


from provisa.pgwire.server import _substitute_params
from provisa.pgwire.catalog import answer, classify
from provisa.pgwire.client_statement import ClientStatement


# ---------------------------------------------------------------------------
# Shared state helpers (mirrors test_catalog.py)
# ---------------------------------------------------------------------------


@dataclass
class _TableMeta:
    table_id: int
    field_name: str
    catalog_name: str
    schema_name: str
    table_name: str
    domain_id: str = ""
    source_id: str = ""
    type_name: str = ""
    source_type: str = ""
    original_table_name: str = ""
    column_presets: dict = field(default_factory=dict)


@dataclass
class _ColMeta:
    column_name: str
    data_type: str
    is_nullable: bool
    subtype: str | None = None  # REQ-2171


def _make_state(tables: dict, col_types: dict) -> Any:
    ctx = MagicMock()
    ctx.tables = tables
    state = MagicMock()
    # A single-tenant deployment: its catalog serves the one database, provisa.
    state.multitenancy = False
    state.contexts = {"testrole": ctx}
    state.schema_build_cache = {"column_types": col_types}
    return state


def _empty_state():
    return _make_state({}, {})


# ---------------------------------------------------------------------------
# TestParamSubstitution
# ---------------------------------------------------------------------------


class TestParamSubstitution:
    def test_no_params_unchanged(self):
        assert _substitute_params(ClientStatement("SELECT 1"), None).text == "SELECT 1"

    def test_single_str_param(self):
        assert _substitute_params(ClientStatement("SELECT $1"), ["hello"]).text == "SELECT 'hello'"

    def test_int_param(self):
        assert _substitute_params(ClientStatement("SELECT $1"), [42]).text == "SELECT 42"

    def test_none_param(self):
        assert _substitute_params(ClientStatement("SELECT $1"), [None]).text == "SELECT NULL"

    def test_bool_param(self):
        assert _substitute_params(ClientStatement("SELECT $1"), [True]).text == "SELECT TRUE"

    def test_multi_params(self):
        # A statement, as PostgreSQL binds one: $N is bound on its tree (REQ-2167).
        bound = _substitute_params(
            ClientStatement("SELECT * FROM t WHERE a = $1 AND b = $2"), ["x", 5]
        ).text
        assert bound == "SELECT * FROM t WHERE a = 'x' AND b = 5"

    def test_large_index_first(self):
        # $10 is its own parameter, not $1 followed by 0: each binds its own value.
        params = [f"p{i}" for i in range(1, 11)]
        result = _substitute_params(ClientStatement("SELECT $1, $10"), params).text
        assert "$10" not in result
        assert "$1" not in result
        assert result == "SELECT 'p1', 'p10'"

    def test_sql_injection_escaped(self):
        assert (
            _substitute_params(ClientStatement("SELECT $1"), ["O'Brien"]).text
            == "SELECT 'O''Brien'"
        )


# ---------------------------------------------------------------------------
# TestCatalogScalars
# ---------------------------------------------------------------------------


class TestCatalogScalars:
    def test_current_user(self):
        result = answer(ClientStatement("SELECT current_user"), "alice", _empty_state())
        assert result.rows == [("alice",)]

    def test_current_database(self):
        result = answer(ClientStatement("SELECT current_database()"), "alice", _empty_state())
        assert result.rows == [("provisa",)]

    def test_version(self):
        result = answer(ClientStatement("SELECT version()"), "alice", _empty_state())
        assert "PostgreSQL" in result.rows[0][0]

    def test_classify_current_user(self):
        assert classify(ClientStatement("SELECT current_user")) == "INTERCEPT"

    def test_classify_current_database(self):
        assert classify(ClientStatement("SELECT current_database()")) == "INTERCEPT"


# ---------------------------------------------------------------------------
# TestCatalogTxnFix
# ---------------------------------------------------------------------------


class TestCatalogTxnFix:
    def test_start_transaction_intercepted(self):
        assert classify(ClientStatement("START TRANSACTION")) == "INTERCEPT"

    def test_savepoint_intercepted(self):
        assert classify(ClientStatement("SAVEPOINT sp1")) == "INTERCEPT"

    def test_release_intercepted(self):
        assert classify(ClientStatement("RELEASE SAVEPOINT sp1")) == "INTERCEPT"

    def test_show_transaction_isolation(self):
        result = answer(ClientStatement("SHOW TRANSACTION ISOLATION LEVEL"), "u", _empty_state())
        assert result.rows == [("read committed",)]


# ---------------------------------------------------------------------------
# TestPgAm
# ---------------------------------------------------------------------------


class TestPgAm:
    def test_pg_am_returns_rows(self):
        result = answer(ClientStatement("SELECT * FROM pg_catalog.pg_am"), "u", _empty_state())
        amnames = [r[1] for r in result.rows]
        assert "btree" in amnames


# ---------------------------------------------------------------------------
# TestWireParamBinding (integration, no real server)
# ---------------------------------------------------------------------------


class TestWireParamBinding:
    def test_parameterized_select(self, monkeypatch):
        """REQ-589 (amended 2026-09-30): the placeholder reaches the pipeline intact and the value
        travels bound alongside it — never spliced into the SQL text."""
        captured = {}

        async def _mock_pipeline(
            statement, role_id, params=None, wire_formats=None, *, deliver, as_of=None
        ):
            sql = statement.text
            captured["sql"] = sql
            captured["params"] = params
            from provisa.executor.result import QueryResult

            # A materialized QueryResult short-circuits the ENGINE streaming branch (treated as a
            # bounded, already-executed result), so execute_sql wraps it directly.
            return QueryResult(rows=[(99,)], column_names=["val"])

        monkeypatch.setattr("provisa.pgwire._pipeline.govern_pgwire_plan", _mock_pipeline)

        from provisa.core.connection_loop import connection_loop
        from provisa.pgwire.server import ProvisaSession

        # The connection thread's loop, bound as ProvisaHandler.handle binds it (REQ-1882).
        with connection_loop():
            sess = ProvisaSession()
            sess.role_id = "testuser"
            sess.user_id = "testuser"  # REQ-074: authentication sets both; the audit row needs it
            _result = sess.execute_sql("SELECT $1::int", [99])
            assert captured["sql"] == "SELECT $1::int"
            assert captured["params"] == [99]
