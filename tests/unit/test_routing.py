# Copyright (c) 2026 Kenneth Stott
# Canary: 2e8b5d3f-1a4c-4f7e-9b2d-6c0e3a5f1d8b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for smart routing decision logic.

Tests the `decide_route` function in `provisa.transpiler.router` covering all
routing scenarios: single-source direct, multi-source Trino, mutation routing,
steward hint overrides, and NoSQL/virtual source routing.

No real Trino infrastructure is required — the router makes decisions purely
from source type metadata without making network calls.
"""

import pytest
import sqlglot

from provisa.executor.drivers.registry import has_driver
from provisa.transpiler.router import Route, RouteDecision, decide_route


# ---------------------------------------------------------------------------
# Shared source type / dialect fixtures
# ---------------------------------------------------------------------------

_TYPES: dict[str, str] = {
    "pg-main": "postgresql",
    "pg-secondary": "postgresql",
    "mongo-events": "mongodb",
    "kafka-stream": "kafka",
    "sf-warehouse": "snowflake",
    "mysql-legacy": "mysql",
}

_DIALECTS: dict[str, str] = {
    "pg-main": "postgres",
    "pg-secondary": "postgres",
    "mongo-events": None,
    "kafka-stream": None,
    "sf-warehouse": "snowflake",
    "mysql-legacy": "mysql",
}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestRoutingDecisions:
    def test_single_source_routes_direct(self):
        """A single PostgreSQL source query routes to 'direct'."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT
        assert decision.source_id == "pg-main"
        assert decision.dialect == "postgres"
        assert decision.reason  # must always be populated

    def test_multi_source_routes_trino(self):
        """A query involving two different sources routes to Trino."""
        decision = decide_route(
            {"pg-main", "pg-secondary"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE
        assert decision.source_id is None

    def test_mutation_always_routes_direct(self):
        """A mutation on a source with its own driver goes to that driver (REQ-031)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            is_mutation=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT
        assert decision.source_id == "pg-main"
        assert "mutation" in decision.reason.lower()

    def test_mutation_always_routes_direct_even_with_nosql(self):
        """With no engine bound there is no engine write route: a NoSQL-sourced mutation is
        routed direct (and the terminal refuses it by name when no connection holds it)."""
        decision = decide_route(
            {"mongo-events"},
            _TYPES,
            _DIALECTS,
            is_mutation=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT
        assert decision.source_id == "mongo-events"

    def test_a_mutation_with_no_direct_driver_goes_through_the_engines_connector(self):
        """REQ-031 as amended, REQ-910: a source the engine writes through its connector — and
        that has no driver of its own — takes its writes on the engine route."""
        from provisa.federation.engine import build_engine

        trino = build_engine("trino")
        types = {**_TYPES, "cass": "cassandra"}
        engine_write = decide_route(
            {"cass"},
            types,
            _DIALECTS,
            is_mutation=True,
            operator_floor={},
            engine=trino,
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert engine_write.route == Route.ENGINE
        assert "engine" in engine_write.reason
        # A source with its own driver keeps it, whatever the engine could reach.
        direct = decide_route(
            {"pg-main"},
            types,
            _DIALECTS,
            is_mutation=True,
            operator_floor={},
            engine=trino,
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert (direct.route, direct.source_id) == (Route.DIRECT, "pg-main")

    def test_cache_hit_routes_cache(self):
        """An opted-in result-cache hit resolves to Route.CACHE as the first candidate (REQ-865)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            cache_hit=True,
            cache_opt_in=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.CACHE
        assert decision.source_id is None
        assert "cache" in decision.reason.lower()

    def test_cache_hit_takes_priority_over_direct(self):
        """Cache is the first candidate — it wins over an otherwise-direct route (REQ-865)."""
        direct = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert direct.route == Route.DIRECT
        cached = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            cache_hit=True,
            cache_opt_in=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert cached.route == Route.CACHE

    def test_a_hit_without_the_request_opt_in_is_not_a_candidate(self):
        """Without the request's opt-in, CACHED is no candidate even when the store holds an
        entry (REQ-544, amended 2026-09-30: the response cache is per-request opt-in)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            cache_hit=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT

    def test_mutation_never_serves_from_cache(self):
        """A mutation with a stale cache entry still routes direct, never cache (REQ-865)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            cache_hit=True,
            cache_opt_in=True,
            is_mutation=True,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT

    def test_cache_miss_falls_through(self):
        """No cache hit falls through to DIRECT/FEDERATED as before (REQ-865)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            cache_hit=False,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT

    def test_route_override_hint_trino(self):
        """A `/* @provisa route=trino */`-style steward hint forces Trino route."""
        # The router accepts the hint as a string "trino" (extracted upstream
        # by the request layer from the comment; we test the routing primitive directly).
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            steward_hint="engine",
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE
        assert decision.source_id is None
        assert "override" in decision.reason.lower() or "steward" in decision.reason.lower()

    def test_route_override_hint_direct(self):
        """A `/* @provisa route=direct */`-style steward hint forces direct route."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            steward_hint="direct",
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT
        assert decision.source_id == "pg-main"
        assert "override" in decision.reason.lower() or "steward" in decision.reason.lower()

    def test_nosql_source_routes_trino(self):
        """A query on a MongoDB source routes to Trino (no direct SQL driver)."""
        decision = decide_route(
            {"mongo-events"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE
        assert decision.source_id is None

    @pytest.mark.parametrize("kept", [(), ("the file is not asked for a star",)])
    def test_a_sqlite_file_is_read_directly_unless_the_engine_keeps_the_statement(self, kept):
        """REQ-1660 (amended 2026-12-23): what the pipeline finds the file would answer otherwise
        (transpiler.sqlite_direct) it names as the engine's."""
        types = {"notes-sqlite": "sqlite"}
        dialects = {"notes-sqlite": "sqlite"}
        decision = decide_route(
            {"notes-sqlite"},
            types,
            dialects,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
            forced=kept,
        )
        assert decision.route == (Route.ENGINE if kept else Route.DIRECT)
        assert decision.source_id == (None if kept else "notes-sqlite")

    def test_kafka_streaming_source_routes_trino(self):
        """A Kafka source (virtual) always routes to Trino."""
        decision = decide_route(
            {"kafka-stream"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE
        assert decision.source_id is None

    def test_snowflake_without_direct_driver_routes_trino(self, monkeypatch):
        """Snowflake without a registered direct driver routes to Trino. Force the no-driver branch
        deterministically — patch the has_driver symbol decide_route actually calls — so the test
        exercises the intended path whether or not the snowflake driver is installed here."""
        import provisa.transpiler.router as router

        monkeypatch.setattr(router, "has_driver", lambda *_: False)
        decision = decide_route(
            {"sf-warehouse"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE

    def test_multi_source_with_hint_direct_still_trino(self):
        """Direct hint on a multi-source query is ignored — must use Trino."""
        decision = decide_route(
            {"pg-main", "pg-secondary"},
            _TYPES,
            _DIALECTS,
            steward_hint="direct",
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE

    def test_multi_source_nosql_mix_routes_trino(self):
        """Mixed RDBMS + NoSQL multi-source query routes to Trino."""
        decision = decide_route(
            {"pg-main", "mongo-events"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.ENGINE

    def test_route_decision_is_frozen_dataclass(self):
        """RouteDecision should be a frozen dataclass (immutable)."""
        decision = decide_route(
            {"pg-main"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert isinstance(decision, RouteDecision)
        with pytest.raises((AttributeError, TypeError)):
            decision.route = Route.ENGINE  # type: ignore[misc]

    def test_reason_always_populated(self):
        """Every routing decision must carry a human-readable reason."""
        for source_set in [
            {"pg-main"},
            {"pg-main", "pg-secondary"},
            {"mongo-events"},
            {"kafka-stream"},
        ]:
            d = decide_route(
                source_set,
                _TYPES,
                _DIALECTS,
                operator_floor={},
                statement="SELECT 1",
                tree=sqlglot.parse_one("SELECT 1", read="postgres"),
            )
            assert d.reason, f"Empty reason for sources={source_set}"
            assert isinstance(d.reason, str)

    @pytest.mark.skipif(not has_driver("mysql"), reason="aiomysql not installed")
    def test_mysql_single_source_routes_direct(self):
        """MySQL with a direct driver routes direct."""
        decision = decide_route(
            {"mysql-legacy"},
            _TYPES,
            _DIALECTS,
            operator_floor={},
            statement="SELECT 1",
            tree=sqlglot.parse_one("SELECT 1", read="postgres"),
        )
        assert decision.route == Route.DIRECT
        assert decision.source_id == "mysql-legacy"
        assert decision.dialect == "mysql"
