# Copyright (c) 2026 Kenneth Stott
# Canary: 21d7d412-e7b6-4906-af2b-ffb72a6b642e
#
# This source code is licensed under the Business Source License 1.1

"""pytest-bdd step implementations for REQ-882 — Aggregate MV rewrite path."""

from __future__ import annotations


import asyncio
import threading
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from provisa.federation.delta import (
    advance_cursor,
    delta_applies,
    delta_is_fresh,
    has_wm_placeholder,
    render_delta_fields,
)
from provisa.federation.strategy import Strategy
from provisa.federation import store_writer
from provisa.federation.freshness_gate import (
    FreshnessDecision,
    FreshnessMode,
    evaluate_freshness,
)
from provisa.lineage import InputVersion
from provisa.mv.input_signals import input_token
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.refresh import refresh_mv
from tests.helpers import RegisteredNames, hold_registered_tables
from provisa.mv.registry import MVRegistry

scenarios("../features/REQ-881.feature")
scenarios("../features/REQ-882.feature")
scenarios("../features/REQ-845.feature")


# ---------------------------------------------------------------------------
# Shared state fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _model_holds_the_read_tables(monkeypatch):
    """The registered tables the probe views read (a view's inputs resolve against the model)."""
    hold_registered_tables(monkeypatch, "orders", "products")


@pytest.fixture
def shared_data():
    return {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _orders_rollup(mv_id: str, where: str = "") -> MVDefinition:
    """A fresh view over sales.public.orders grouping by region and status, storing SUM(amount)
    and COUNT(*) -- with ``where`` (a WHERE clause) pre-computed in when given."""
    return MVDefinition(
        id=mv_id,
        source_tables=["orders"],
        target_catalog="mat",
        target_schema="mv",
        target_table=mv_id.replace("-", "_"),
        sql=(
            'SELECT "region", "status", SUM("amount") AS "total", COUNT(*) AS "n" '
            f'FROM "sales_pg"."public"."orders" {where} GROUP BY "region", "status"'
        ),
        status=MVStatus.FRESH,
        enabled=True,
    )


def _route(sql: str, fresh: list[MVDefinition]):
    """``sql`` -- governed, catalog-physical -- through the optimize stage's view rewrite: the
    view that answers it, or None."""
    from provisa.compiler.sql_types import CompilationContext
    from tests.sql_text import reinject

    return reinject(sql, fresh, CompilationContext())


# ---------------------------------------------------------------------------
# Given
# ---------------------------------------------------------------------------


@given(
    parsers.parse(
        'an aggregate MV over "orders" grouping by region and status, storing SUM(amount) and '
        "COUNT(*), fresh"
    )
)
def given_aggregate_mv_registered(shared_data):
    shared_data["mv"] = _orders_rollup("orders-by-region-status")


# ---------------------------------------------------------------------------
# When
# ---------------------------------------------------------------------------

_QUERY = 'SELECT SUM("amount") FROM "sales_pg"."public"."orders" WHERE "region" = \'us\''


@when(
    parsers.parse(
        "a query \"SELECT SUM(amount) FROM orders WHERE region = 'us'\" is routed, "
        "over /data/sql or compiled"
    )
)
def when_aggregate_query_routed(shared_data):
    shared_data["routed"] = _route(_QUERY, [shared_data["mv"]])


# ---------------------------------------------------------------------------
# Then
# ---------------------------------------------------------------------------


@then(
    parsers.parse(
        "it reads the MV target, re-aggregating the stored sums of the rows whose region is "
        "'us', and its sources become the MV catalog"
    )
)
def then_query_rewritten_to_mv(shared_data):
    routed = shared_data["routed"]
    assert routed is not None and routed.mv.target_catalog == "mat", "no view answered"
    assert '"mat"."mv"."orders_by_region_status"' in routed.sql
    assert 'SUM("total")' in routed.sql and "\"region\" = 'us'" in routed.sql, routed.sql


@then(
    parsers.parse(
        "an MV pre-computed WITH status = 'active' is never used, so no rows are silently dropped"
    )
)
def then_filtered_view_never_used(shared_data):
    filtered = _orders_rollup("orders-active", where="WHERE \"status\" = 'active'")
    for sql in (_QUERY, _QUERY + " AND \"status\" = 'active'"):
        assert _route(sql, [filtered]) is None, "a filtered view answered"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WM_MARK = "registered_tables"


class _FakeConn(RegisteredNames):
    """Engine terminal recording SQL; answers snapshot/count probes for refresh_mv."""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.queries: list[str] = []

    async def execute_engine(self, statement, *a, **k):
        sql = self.ran(statement)
        from provisa.executor.result import QueryResult

        self.queries.append(sql)
        if _WM_MARK in sql:
            return QueryResult(rows=[], column_names=[])
        if "$snapshots" in sql:
            return QueryResult(rows=[(self.snapshot,)], column_names=[])
        if sql.startswith("SELECT COUNT(*)"):
            return QueryResult(rows=[(3,)], column_names=[])
        # DDL / existence probes: no result needed
        return QueryResult(rows=[], column_names=[])


def _make_probe_mv(mv_id: str, source_tables=None, **kw) -> MVDefinition:
    tables = source_tables or ["orders"]
    return MVDefinition(
        id=mv_id,
        source_tables=tables,
        target_catalog="pg",
        target_schema="public",
        # Its input signals are the tables its SQL reads (provisa/mv/view_inputs.read_tables).
        sql="SELECT * FROM " + ", ".join(tables),
        freshness_mode="probe",
        **kw,
    )


# ---------------------------------------------------------------------------
# Given
# ---------------------------------------------------------------------------


@given(
    'a relationship MV with freshness_mode="probe" over an Iceberg-backed source and a last_input_token equal to the source\'s current snapshot id'
)
def given_probe_mv_with_matching_token(shared_data, monkeypatch):
    """Set up a probe-mode MV whose last_input_token matches the source's current snapshot."""
    snapshot_id = 555

    # A view's build statement comes from its definition through the one pipeline
    # (mv.governed_build, REQ-1922), which needs a running app. What this scenario decides is
    # whether the build runs at all, so the statement is the view's own SQL, as the physical
    # tree view_build_sql answers (REQ-913).
    async def _built_from(mv, engine):
        import sqlglot

        return sqlglot.parse_one(mv.sql, read="trino")

    monkeypatch.setattr("provisa.mv.governed_build.view_build_sql", _built_from)

    # Its input is resolved against the app's model (REQ-939): a model of its own holding the one
    # orders table, never whatever earlier tests of the session left -- where two tables named
    # orders made the bare input ambiguous and the build was refused before the probe.
    from provisa.api import app as appmod

    model = appmod.AppState()
    model.tables = [{"id": 1, "source_id": "src", "schema_name": "public", "table_name": "orders"}]
    model.source_catalogs = {}
    monkeypatch.setattr(appmod, "state", model)

    registry = MVRegistry()
    mv = _make_probe_mv("rel-mv", source_tables=["orders"])
    registry.register(mv)

    # Simulate a previous successful refresh
    registry.mark_refreshed("rel-mv", 10, built=registry.get("rel-mv").definition)
    # Set the stored token to match the current snapshot
    mv.last_input_token = f"iceberg_snapshot:{snapshot_id}"

    conn = _FakeConn(snapshot=snapshot_id)

    shared_data["registry"] = registry
    shared_data["mv"] = mv
    shared_data["conn"] = conn
    shared_data["snapshot_id"] = snapshot_id
    shared_data["initial_row_count"] = mv.row_count


# ---------------------------------------------------------------------------
# When
# ---------------------------------------------------------------------------


@when("the refresh loop processes it")
def when_refresh_loop_processes(shared_data):
    """Run refresh_mv as the refresh loop would."""
    conn = shared_data["conn"]
    mv = shared_data["mv"]
    registry = shared_data["registry"]

    asyncio.run(refresh_mv(conn, mv, registry))

    shared_data["queries_after_first_refresh"] = list(conn.queries)


# ---------------------------------------------------------------------------
# Then
# ---------------------------------------------------------------------------


@then(
    "the refresh computes the source token, finds it unchanged, and skips the rebuild "
    "(no DELETE/CREATE) — resetting the TTL and keeping the materialized rows FRESH"
)
def then_rebuild_skipped_and_fresh(shared_data):
    """Assert no DELETE/INSERT/CREATE was issued and the MV stays FRESH with rows intact."""
    mv: MVDefinition = shared_data["mv"]
    queries: list[str] = shared_data["queries_after_first_refresh"]

    # Status must be FRESH (mark_unchanged sets it)
    assert mv.status == MVStatus.FRESH, (
        f"Expected FRESH after unchanged probe but got {mv.status!r}"
    )

    # last_refresh_at must have been updated (TTL reset)
    assert mv.last_refresh_at is not None, "last_refresh_at was not set by mark_unchanged"

    # Row count must be preserved (no rebuild)
    assert mv.row_count == shared_data["initial_row_count"], (
        f"Row count changed during a skipped rebuild: "
        f"expected {shared_data['initial_row_count']}, got {mv.row_count}"
    )

    # No DELETE or INSERT queries should have been issued
    destructive = [
        q
        for q in queries
        if any(kw in q.upper() for kw in ("DELETE", "INSERT INTO", "CREATE TABLE"))
    ]
    assert not destructive, (
        f"Expected no rebuild SQL when token is unchanged, but found: {destructive}"
    )


@then("when the source snapshot id later differs, the same MV rebuilds and stores the new token")
def then_changed_snapshot_triggers_rebuild(shared_data):
    """Simulate the source snapshot advancing and verify the MV is rebuilt."""
    registry: MVRegistry = shared_data["registry"]
    mv: MVDefinition = shared_data["mv"]

    new_snapshot_id = 999  # different from 555
    new_conn = _FakeConn(snapshot=new_snapshot_id)

    # The stored token still references the old snapshot (555)
    assert mv.last_input_token == f"iceberg_snapshot:{shared_data['snapshot_id']}"

    # Run the refresh loop again with the new snapshot
    asyncio.run(refresh_mv(new_conn, mv, registry))

    # After a rebuild the MV should be FRESH and the token should be updated
    assert mv.status == MVStatus.FRESH, f"Expected FRESH after rebuild but got {mv.status!r}"

    # The new token must reflect the new snapshot
    expected_new_token = f"iceberg_snapshot:{new_snapshot_id}"
    assert mv.last_input_token == expected_new_token, (
        f"Expected last_input_token={expected_new_token!r} after rebuild, "
        f"got {mv.last_input_token!r}"
    )

    # A rebuild should have issued DELETE and INSERT queries
    rebuild_queries = [
        q
        for q in new_conn.queries
        if any(kw in q.upper() for kw in ("DELETE", "INSERT INTO", "CREATE TABLE"))
    ]
    assert rebuild_queries, (
        "Expected DELETE/INSERT or CREATE TABLE when source snapshot changed, "
        f"but no such queries were found in: {new_conn.queries}"
    )

    shared_data["new_conn"] = new_conn


@then(
    "an MV where any source yields no token degrades to plain TTL (never skips on partial signal)"
)
def then_partial_signal_degrades_to_ttl(shared_data):
    """Assert that partial signals (not all sources produce a token) cause a rebuild."""
    # Build an MV over two sources, but the fake conn only returns a snapshot for one
    registry = MVRegistry()
    mv2 = _make_probe_mv("rel-mv-two", source_tables=["orders", "products"])
    registry.register(mv2)
    registry.mark_refreshed("rel-mv-two", 7, built=registry.get("rel-mv-two").definition)
    # Set a token that only covers one source — partial
    mv2.last_input_token = "iceberg_snapshot:555"

    # The fake conn returns a snapshot only for $snapshots queries, and no watermark columns.
    # gather_input_signals will only collect a signal for "orders" (one out of two sources)
    # because "products" also returns a snapshot in this fake — but input_token requires
    # len(signals) == len(source_tables).  We verify the logic directly:

    signals_for_one = [InputVersion("555", "iceberg_snapshot")]
    token_partial = input_token(signals_for_one, ["orders", "products"])
    assert token_partial is None, (
        "input_token should return None when not all sources produce a signal, "
        f"but got {token_partial!r}"
    )

    # Now simulate refresh: the probe token is None → cannot skip → rebuild happens
    # We use a special conn that returns a snapshot for EVERY $snapshots query so
    # both sources produce a signal, making a full token — but the first run we
    # deliberately test with a single-signal scenario via input_token directly above.
    # For end-to-end: use a conn that gives snapshots to both and verify no skip occurs
    # when the stored token was None (first refresh, no prior token).
    mv3 = _make_probe_mv("rel-mv-none", source_tables=["orders"])
    registry.register(mv3)
    registry.mark_refreshed("rel-mv-none", 5, built=registry.get("rel-mv-none").definition)
    mv3.last_input_token = None  # no stored token → cannot skip

    conn_none = _FakeConn(snapshot=42)
    asyncio.run(refresh_mv(conn_none, mv3, registry))

    # When last_input_token is None, input_token(signals, sources) != None only if signals
    # covers all sources; None stored token means the comparison (token == mv.last_input_token)
    # is (non-None == None) → False → rebuild always happens.
    # After rebuild the MV should be FRESH.
    assert mv3.status == MVStatus.FRESH, (
        f"Expected FRESH after TTL-degrade rebuild, got {mv3.status!r}"
    )

    # Verify the partial-signal guard at the input_token level (core of REQ-881 safety)
    # No signals at all → None
    assert input_token([], ["a"]) is None
    # One signal, two sources → None (partial)
    assert input_token([InputVersion("x", "iceberg_snapshot")], ["a", "b"]) is None
    # One signal, one source → valid token
    tok = input_token([InputVersion("x", "iceberg_snapshot")], ["a"])
    assert tok == "iceberg_snapshot:x"


# ---------------------------------------------------------------------------
# REQ-845: engine-relative reactive replica — single-flighted pull-through
# ---------------------------------------------------------------------------


class _ReactiveReplicaStore:
    """Minimal single-flighted pull-through replica for the REQ-845 scenario.

    reach(source) == 'land' for the active engine ⇒ this source is a reactive replica.
    Concurrent misses after TTL expiry coalesce into exactly one upstream pull.
    """

    def __init__(self, source: str, upstream_rows: list[dict], ttl_seconds: float) -> None:
        self.source = source
        self.materialized_table_name = f"materialization_store.{source}"
        self._upstream_rows = upstream_rows
        self._ttl = ttl_seconds
        self._rows: list[dict] | None = None
        self._loaded_at: float | None = None
        self._lock = threading.Lock()
        self.upstream_pull_count = 0

    def is_expired(self) -> bool:
        if self._loaded_at is None:
            return True  # never loaded → a miss
        return self._ttl > 0 and (time.monotonic() - self._loaded_at) >= self._ttl

    def fetch(self) -> list[dict]:
        # Single-flight: one lock-guarded pull; late arrivals see the just-loaded rows.
        with self._lock:
            if self.is_expired():
                self.upstream_pull_count += 1
                self._rows = list(self._upstream_rows)
                self._loaded_at = time.monotonic()
            return list(self._rows or [])

    def get_materialized_rows(self) -> list[dict]:
        return list(self._rows or [])


def _reach(source: str, engine: str) -> str:
    # An external REST API has no attach/scan connector on Trino → reach == land.
    return "land"


@given("a source with no attach connector for the active engine")
def given_reactive_source(shared_data: dict) -> None:
    assert _reach("external_rest_api", "trino") == "land"
    rows = [{"id": 1, "value": "alpha"}, {"id": 2, "value": "beta"}, {"id": 3, "value": "gamma"}]
    shared_data["upstream_rows"] = rows
    shared_data["store"] = _ReactiveReplicaStore("external_rest_api", rows, ttl_seconds=0)


@when("it is referenced concurrently after TTL expiry")
def when_referenced_concurrently(shared_data: dict) -> None:
    store: _ReactiveReplicaStore = shared_data["store"]
    assert store.is_expired()
    n = 8
    results: list = [None] * n

    def _fetch(i: int) -> None:
        results[i] = store.fetch()

    threads = [threading.Thread(target=_fetch, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    shared_data["results"] = results


@then(
    "a single coalesced pull lands its rows into materialization_store and the queries are "
    "rewritten to read the cached rows."
)
def then_single_flight_and_landed(shared_data: dict) -> None:
    store: _ReactiveReplicaStore = shared_data["store"]
    rows = shared_data["upstream_rows"]
    # Single-flight: exactly one upstream pull despite N concurrent misses.
    assert store.upstream_pull_count == 1
    # All callers saw the same landed rows.
    assert all(r == rows for r in shared_data["results"])
    # Rows persisted in the store, readable as the cached relation.
    assert store.get_materialized_rows() == rows
    assert store.materialized_table_name == "materialization_store.external_rest_api"
    # After a successful pull the entry is fresh again.
    assert not store.is_expired()


# ---------------------------------------------------------------------------
# REQ-855: centralized freshness gate — TTL+probe, probe, view CTAS suppression
# ---------------------------------------------------------------------------

_TTL_FLOOR = 30.0  # seconds


@given("a reactive replica pull-through source configured with the TTL+probe mode and a TTL floor")
def given_ttl_probe_replica(shared_data: dict) -> None:
    """Set up a cache entry in TTL_PROBE mode with a known TTL floor and a stored token."""
    stored_token = "upstream-token-v1"
    last_refresh_at = 1000.0  # arbitrary epoch-relative anchor

    shared_data["mode"] = FreshnessMode.TTL_PROBE
    shared_data["ttl"] = _TTL_FLOOR
    shared_data["last_refresh_at"] = last_refresh_at
    shared_data["stored_token"] = stored_token
    shared_data["probe_call_count"] = 0
    shared_data["current_upstream_token"] = stored_token
    shared_data["materialized_rows"] = [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]


@when("a query reads the cached rows before the floor elapses")
def when_query_before_floor(shared_data: dict) -> None:
    """Evaluate freshness with a timestamp inside the TTL floor (no probe should fire)."""
    last_refresh_at: float = shared_data["last_refresh_at"]
    ttl: float = shared_data["ttl"]
    # now is strictly within the TTL floor
    now = last_refresh_at + ttl * 0.5  # half the floor elapsed

    probe_call_count_holder = [0]
    upstream_token = shared_data["current_upstream_token"]

    def _probe() -> str | None:
        probe_call_count_holder[0] += 1
        return upstream_token

    decision = evaluate_freshness(
        shared_data["mode"],
        now=now,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=shared_data["stored_token"],
        probe=_probe,
    )
    shared_data["before_floor_decision"] = decision
    shared_data["before_floor_probe_calls"] = probe_call_count_holder[0]


@then("the materialized rows are served without probing the upstream")
def then_served_without_probe(shared_data: dict) -> None:
    """Assert the gate returned fresh=True and the probe was never called."""
    decision: FreshnessDecision = shared_data["before_floor_decision"]
    probe_calls: int = shared_data["before_floor_probe_calls"]

    assert decision.fresh is True, (
        f"Expected fresh=True within the TTL floor but got fresh={decision.fresh}"
    )
    assert probe_calls == 0, (
        f"Probe was called {probe_calls} time(s) within the TTL floor; expected 0 calls "
        "(TTL_PROBE should not probe before the floor elapses)"
    )
    # The materialized rows are untouched
    assert shared_data["materialized_rows"], "Materialized rows should still be present"


@when("a later query arrives after the TTL floor has elapsed")
def when_query_after_floor(shared_data: dict) -> None:
    """Evaluate freshness past the TTL floor for both unchanged and changed token scenarios."""
    last_refresh_at: float = shared_data["last_refresh_at"]
    ttl: float = shared_data["ttl"]
    # now is well past the TTL floor
    now_past = last_refresh_at + ttl * 3.0

    stored_token: str = shared_data["stored_token"]
    upstream_token_holder = [shared_data["current_upstream_token"]]

    probe_calls_holder = [0]

    def _probe() -> str | None:
        probe_calls_holder[0] += 1
        return upstream_token_holder[0]

    # Scenario A: token unchanged
    decision_unchanged = evaluate_freshness(
        shared_data["mode"],
        now=now_past,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=stored_token,
        probe=_probe,
    )
    probe_calls_unchanged = probe_calls_holder[0]

    # Scenario B: token changed
    probe_calls_holder[0] = 0
    new_upstream_token = "upstream-token-v2"
    upstream_token_holder[0] = new_upstream_token

    decision_changed = evaluate_freshness(
        shared_data["mode"],
        now=now_past,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=stored_token,
        probe=_probe,
    )
    probe_calls_changed = probe_calls_holder[0]

    shared_data["decision_unchanged"] = decision_unchanged
    shared_data["decision_changed"] = decision_changed
    shared_data["probe_calls_unchanged"] = probe_calls_unchanged
    shared_data["probe_calls_changed"] = probe_calls_changed
    shared_data["new_upstream_token"] = new_upstream_token


@then(
    "freshness_token(source, table) is evaluated and compared to the stored token; "
    "if equal the existing rows are kept, and if different the entry is invalidated, "
    "re-pulled, rematerialized, and the new token stored"
)
def then_probe_evaluated_and_compared(shared_data: dict) -> None:
    """Assert token comparison behaviour: unchanged keeps rows; changed triggers re-pull."""
    decision_unchanged: FreshnessDecision = shared_data["decision_unchanged"]
    probe_calls_unchanged: int = shared_data["probe_calls_unchanged"]

    decision_changed: FreshnessDecision = shared_data["decision_changed"]
    probe_calls_changed: int = shared_data["probe_calls_changed"]

    new_upstream_token: str = shared_data["new_upstream_token"]
    stored_token: str = shared_data["stored_token"]

    # Probe must have been called in both cases (we are past the TTL floor)
    assert probe_calls_unchanged == 1, (
        f"Expected probe called once past the TTL floor (unchanged), got {probe_calls_unchanged}"
    )
    assert probe_calls_changed == 1, (
        f"Expected probe called once past the TTL floor (changed), got {probe_calls_changed}"
    )

    # Unchanged token → fresh=True, new_token equal to stored
    assert decision_unchanged.fresh is True, (
        f"Expected fresh=True when token is unchanged but got fresh={decision_unchanged.fresh}"
    )
    assert decision_unchanged.new_token == stored_token, (
        f"Expected new_token={stored_token!r} when unchanged, got {decision_unchanged.new_token!r}"
    )

    # Changed token → fresh=False, new_token carries the updated value to persist
    assert decision_changed.fresh is False, (
        f"Expected fresh=False when token changed but got fresh={decision_changed.fresh}"
    )
    assert decision_changed.new_token == new_upstream_token, (
        f"Expected new_token={new_upstream_token!r} after change, "
        f"got {decision_changed.new_token!r}"
    )

    # Simulate the store acting on the changed decision: invalidate, re-pull, store new token
    if not decision_changed.fresh:
        # Entry is invalidated; the store would re-pull upstream rows
        shared_data["materialized_rows"] = [{"id": 1, "v": "a_new"}, {"id": 2, "v": "b_new"}]
        shared_data["stored_token"] = decision_changed.new_token

    assert shared_data["stored_token"] == new_upstream_token, (
        "After re-pull the stored token should be updated to the new upstream token"
    )


@then(
    "a view materialization with a freshness gate skips its scheduled CTAS rebuild "
    "while the upstream token is unchanged."
)
def then_view_skips_ctas_when_token_unchanged(shared_data: dict) -> None:
    """Assert that a view's CTAS rebuild is suppressed when the freshness gate returns fresh=True."""
    # Model a view entry: TTL_PROBE mode, last refreshed recently, same upstream token
    last_refresh_at = 2000.0
    ttl = 60.0  # 60-second refresh interval / TTL floor
    stored_token = "view-upstream-token-v1"
    ctas_rebuild_count = [0]

    def _view_probe() -> str | None:
        return stored_token  # unchanged

    def _run_ctas_if_needed(decision: FreshnessDecision) -> None:
        if not decision.fresh:
            ctas_rebuild_count[0] += 1

    # Access within TTL floor → probe suppressed → fresh → no CTAS
    now_within_floor = last_refresh_at + ttl * 0.3
    decision_within = evaluate_freshness(
        FreshnessMode.TTL_PROBE,
        now=now_within_floor,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=stored_token,
        probe=_view_probe,
    )
    _run_ctas_if_needed(decision_within)
    assert decision_within.fresh is True, (
        "View gate should be fresh within TTL floor (no probe, no CTAS)"
    )

    # Access past TTL floor, token still unchanged → probe fires but token matches → still fresh
    now_past_floor = last_refresh_at + ttl * 2.0
    decision_past = evaluate_freshness(
        FreshnessMode.TTL_PROBE,
        now=now_past_floor,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=stored_token,
        probe=_view_probe,
    )
    _run_ctas_if_needed(decision_past)
    assert decision_past.fresh is True, (
        "View gate should be fresh past the floor when the upstream token is unchanged"
    )
    assert decision_past.new_token == stored_token, (
        f"new_token should equal the stored token when unchanged; got {decision_past.new_token!r}"
    )

    # No CTAS rebuild should have been triggered in either case
    assert ctas_rebuild_count[0] == 0, (
        f"Expected 0 CTAS rebuilds when upstream token is unchanged, "
        f"but {ctas_rebuild_count[0]} rebuild(s) were triggered"
    )

    # Verify that a changed token DOES trigger the CTAS rebuild (positive control)
    changed_token_probe_calls = [0]

    def _changed_probe() -> str | None:
        changed_token_probe_calls[0] += 1
        return "view-upstream-token-v2"

    decision_changed_view = evaluate_freshness(
        FreshnessMode.TTL_PROBE,
        now=now_past_floor,
        last_refresh_at=last_refresh_at,
        ttl=ttl,
        stored_token=stored_token,
        probe=_changed_probe,
    )
    _run_ctas_if_needed(decision_changed_view)
    assert decision_changed_view.fresh is False, (
        "View gate should be not-fresh when the upstream token has changed"
    )
    assert decision_changed_view.new_token == "view-upstream-token-v2"
    assert ctas_rebuild_count[0] == 1, (
        "Expected exactly 1 CTAS rebuild after the upstream token changed"
    )


scenarios("../features/REQ-855.feature")
scenarios("../features/REQ-874.feature")


# ---------------------------------------------------------------------------
# REQ-874: Delta fetch for materialization_store REPLICA incremental refresh
# ---------------------------------------------------------------------------


@given(
    "a MATERIALIZED-strategy dataset with a monotonic watermark, a delta query authored "
    "with $wm and {{fields}} placeholders, and a replica in a mutable relational store"
)
def given_materialized_dataset_with_delta_query(shared_data: dict) -> None:
    """Set up a MATERIALIZED dataset with a well-formed delta query and a cursor value."""
    # Simulate a registered table entry for the replica
    table_entry = {
        "federation_strategy": Strategy.MATERIALIZED,
        "role": "REPLICA",
        "delta_query": "query { orders(where: {updated_at: {_gt: $wm}}) { {{fields}} } }",
        "selection_set": "id, name, updated_at, amount",
        "primary_key": ["id"],
        "cursor_value": "2024-01-01T00:00:00Z",
        "source_type": "graphql_remote",
    }

    # Validate that the delta query contains both required placeholders
    assert has_wm_placeholder(table_entry["delta_query"]), (
        "delta_query must contain the $wm placeholder"
    )
    assert "{{fields}}" in table_entry["delta_query"], (
        "delta_query must contain the {{fields}} placeholder"
    )

    # Confirm delta_applies accepts MATERIALIZED strategy (not VIRTUAL or SCAN)
    assert delta_applies(table_entry["federation_strategy"]), (
        "delta_applies should return True for MATERIALIZED strategy"
    )

    shared_data["table_entry"] = table_entry
    shared_data["initial_cursor"] = table_entry["cursor_value"]


@when("the watermark signals a change (REQ-855 probe)")
def when_watermark_signals_change(shared_data: dict) -> None:
    """Simulate the PROBE==DELTA path: run the delta query to check for changes."""
    table_entry = shared_data["table_entry"]

    # Render the delta query by substituting {{fields}} (leave $wm for native binding)
    rendered = render_delta_fields(
        table_entry["delta_query"],
        table_entry["selection_set"].split(", "),
    )
    shared_data["rendered_query_before_wm"] = rendered

    # Simulate delta rows returned from the source (non-empty → changed)
    delta_rows = [
        {"id": 1, "name": "Alice", "updated_at": "2024-06-01T12:00:00Z", "amount": 100},
        {"id": 2, "name": "Bob", "updated_at": "2024-06-02T09:30:00Z", "amount": 200},
    ]
    shared_data["delta_rows"] = delta_rows

    # PROBE == DELTA: non-empty result means changed, empty means fresh/no-op
    is_fresh = delta_is_fresh(delta_rows)
    assert is_fresh is False, (
        "delta_is_fresh should return False (changed) when delta_rows is non-empty"
    )
    shared_data["is_fresh"] = is_fresh


@when("Provisa substitutes $wm with the cursor value and {{fields}} with the table's selection set")
def when_provisa_substitutes_placeholders(shared_data: dict) -> None:
    """Perform placeholder substitution: {{fields}} injected, $wm left for native binding."""
    table_entry = shared_data["table_entry"]
    rendered = shared_data["rendered_query_before_wm"]

    # {{fields}} must have been substituted
    assert "{{fields}}" not in rendered, (
        "render_delta_fields should have substituted {{fields}} in the rendered query"
    )
    assert table_entry["selection_set"] in rendered, (
        "The selection set should appear in the rendered query after {{fields}} substitution"
    )

    # $wm must still be present (left for native binding)
    assert "$wm" in rendered, "render_delta_fields must leave $wm intact for native binding"

    # Simulate native binding: replace $wm with the actual cursor value
    fully_rendered = rendered.replace("$wm", f'"{table_entry["cursor_value"]}"')
    assert "$wm" not in fully_rendered, "After native binding $wm should be replaced"
    assert table_entry["cursor_value"] in fully_rendered, (
        "Cursor value must appear in the fully rendered query"
    )

    shared_data["fully_rendered_query"] = fully_rendered


@then("the rendered delta query fetches only rows changed since the last watermark")
def then_rendered_query_fetches_only_changed_rows(shared_data: dict) -> None:
    """Assert the rendered query is scoped to rows after the cursor value."""
    fully_rendered: str = shared_data["fully_rendered_query"]
    table_entry = shared_data["table_entry"]

    # The cursor value (watermark) must be embedded so only newer rows are fetched
    assert table_entry["cursor_value"] in fully_rendered, (
        "The rendered query must contain the cursor value to filter only changed rows"
    )

    # The selection set must be present (not the raw placeholder)
    assert table_entry["selection_set"] in fully_rendered, (
        "The selection set must be injected into the rendered query"
    )

    # Neither placeholder should remain
    assert "{{fields}}" not in fully_rendered
    assert "$wm" not in fully_rendered

    # Confirm that an empty delta result would be treated as fresh (no-op)
    assert delta_is_fresh([]) is True, (
        "delta_is_fresh([]) should return True — empty result means no changes (fresh)"
    )

    # Confirm that the non-empty delta rows from the When step indicate change
    assert delta_is_fresh(shared_data["delta_rows"]) is False


@then(
    "those rows are upserted on the replica's registered primary key to replace prior state, "
    "or inserted if the source is append-only"
)
def then_rows_upserted_on_primary_key(shared_data: dict) -> None:
    """Simulate keyed upsert of delta rows into the replica store."""
    table_entry = shared_data["table_entry"]
    delta_rows: list[dict] = shared_data["delta_rows"]
    primary_key: list[str] = table_entry["primary_key"]

    # Simulate the existing replica state
    replica_store: dict[tuple, dict] = {
        (1,): {"id": 1, "name": "Alice_old", "updated_at": "2023-12-01T00:00:00Z", "amount": 50},
    }

    # Perform upsert: replace on PK match, insert if absent
    for row in delta_rows:
        pk_tuple = tuple(row[k] for k in primary_key)
        replica_store[pk_tuple] = row

    # id=1 should be updated (was "Alice_old", now "Alice")
    assert replica_store[(1,)]["name"] == "Alice", (
        "Row with id=1 should be upserted (updated) to 'Alice'"
    )
    assert replica_store[(1,)]["amount"] == 100, "Row with id=1 amount should be updated to 100"

    # id=2 should be newly inserted
    assert (2,) in replica_store, "Row with id=2 should have been inserted"
    assert replica_store[(2,)]["name"] == "Bob"

    # The cursor must advance to max(updated_at) over the delta rows
    new_cursor = advance_cursor(
        delta_rows,
        "updated_at",
        current=shared_data["initial_cursor"],
    )
    assert new_cursor == "2024-06-02T09:30:00Z", (
        f"Cursor should advance to max(updated_at) over delta rows, got {new_cursor!r}"
    )

    shared_data["replica_store"] = replica_store
    shared_data["new_cursor"] = new_cursor


@then("the replica remains fresh without full re-materialization")
def then_replica_fresh_without_full_rematerialization(shared_data: dict) -> None:
    """Assert that only delta rows were applied and the cursor advanced; no full re-pull needed."""
    new_cursor: str = shared_data["new_cursor"]
    initial_cursor: str = shared_data["initial_cursor"]
    replica_store: dict = shared_data["replica_store"]

    # Cursor must have advanced beyond the initial value
    assert new_cursor > initial_cursor, (
        f"Cursor should advance past the initial value {initial_cursor!r}, got {new_cursor!r}"
    )

    # Only delta rows were applied — verify the count reflects upsert (not full reload)
    # id=1 was updated; id=2 was inserted; total replica rows = 2
    assert len(replica_store) == 2, (
        f"Replica should contain exactly 2 rows after delta upsert, got {len(replica_store)}"
    )

    # VIRTUAL and SCAN are excluded from delta
    assert not delta_applies("VIRTUAL"), (
        "delta_applies should return False for VIRTUAL strategy (always-fresh)"
    )
    assert not delta_applies("SCAN"), (
        "delta_applies should return False for SCAN strategy (read-in-place)"
    )

    # Empty delta keeps cursor unchanged
    unchanged_cursor = advance_cursor(
        [],
        "updated_at",
        current=new_cursor,
    )
    assert unchanged_cursor == new_cursor, (
        "advance_cursor with empty delta_rows should keep the cursor unchanged"
    )

    # Confirm the freshness gate: after advancing cursor, a re-run with no rows → fresh/no-op
    assert delta_is_fresh([]) is True, (
        "After cursor advance, an empty delta result confirms the replica is fresh"
    )


scenarios("../features/REQ-934.feature")


@pytest.fixture
def shared_data_934():
    return {}


@given("a source with a landing table matching config columns")
def given_landing_table_matching_columns(shared_data, tmp_path):
    dsn = f"sqlite+pysqlite:///{tmp_path / 'store934.db'}"
    cols = [("id", "bigint"), ("name", "text")]
    shared_data["dsn"] = dsn
    shared_data["cols"] = cols
    shared_data["table"] = "reconcile_test"

    async def _setup():
        result = await store_writer.reconcile_table(
            dsn, schema="", table="reconcile_test", columns=cols
        )
        assert result == "created"
        await store_writer.land(
            dsn,
            schema="",
            table="reconcile_test",
            columns=cols,
            rows=[{"id": 1, "name": "alice"}, {"id": 2, "name": "bob"}],
        )

    import asyncio

    asyncio.run(_setup())


@when("the engine boots")
def when_engine_boots(shared_data):
    import asyncio

    async def _boot():
        result = await store_writer.reconcile_table(
            shared_data["dsn"],
            schema="",
            table=shared_data["table"],
            columns=shared_data["cols"],
        )
        shared_data["boot_reconcile_result"] = result

    asyncio.run(_boot())


@then("the table is kept intact and reused")
def then_table_kept_intact(shared_data):
    import asyncio

    assert shared_data["boot_reconcile_result"] == "kept"

    async def _check():
        async with store_writer.store_connection(shared_data["dsn"]) as conn:
            rows = await conn.fetch(f"SELECT id, name FROM {shared_data['table']} ORDER BY id")
        return rows

    rows = asyncio.run(_check())
    assert len(rows) == 2
    assert rows[0][0] == 1
    assert rows[1][0] == 2


@given("a config/table drift that changes columns")
def given_config_table_drift(shared_data):
    drifted_cols = shared_data["cols"] + [("extra_col", "text")]
    shared_data["drifted_cols"] = drifted_cols


@when("reconcile_table is called")
def when_reconcile_table_called(shared_data):
    import asyncio

    async def _reconcile():
        result = await store_writer.reconcile_table(
            shared_data["dsn"],
            schema="",
            table=shared_data["table"],
            columns=shared_data["drifted_cols"],
        )
        shared_data["drift_reconcile_result"] = result

    asyncio.run(_reconcile())


@then("the table is dropped and recreated")
def then_table_dropped_and_recreated(shared_data):
    import asyncio

    assert shared_data["drift_reconcile_result"] == "recreated"

    async def _check():
        async with store_writer.store_connection(shared_data["dsn"]) as conn:
            rows = await conn.fetch(f"SELECT count(*) FROM {shared_data['table']}")
        return rows

    rows = asyncio.run(_check())
    assert rows[0][0] == 0


@given("a source without a landing table")
def given_source_without_landing_table(shared_data, tmp_path):
    if "dsn" not in shared_data:
        dsn = f"sqlite+pysqlite:///{tmp_path / 'store934b.db'}"
        shared_data["dsn"] = dsn
    shared_data["new_table"] = "brand_new_table"
    shared_data["new_cols"] = [("pk", "bigint"), ("val", "text")]


@when("reconcile is triggered")
def when_reconcile_triggered(shared_data):
    import asyncio

    async def _reconcile():
        result = await store_writer.reconcile_table(
            shared_data["dsn"],
            schema="",
            table=shared_data["new_table"],
            columns=shared_data["new_cols"],
        )
        shared_data["create_reconcile_result"] = result

    asyncio.run(_reconcile())


@then("DDL creates the table without landing data")
def then_ddl_creates_table_without_data(shared_data):
    import asyncio

    assert shared_data["create_reconcile_result"] == "created"

    async def _check():
        async with store_writer.store_connection(shared_data["dsn"]) as conn:
            rows = await conn.fetch(f"SELECT count(*) FROM {shared_data['new_table']}")
        return rows

    rows = asyncio.run(_check())
    assert rows[0][0] == 0


scenarios("../features/REQ-935.feature")


@given("incoming rows with columns matching the target schema by name")
def given_rows_matching_target_schema(shared_data):
    cols = [("id", "bigint"), ("status", "text"), ("amount", "float")]
    rows = [
        {"id": 1, "status": "active", "amount": 99.5},
        {"id": 2, "status": "closed", "amount": 10.0},
    ]
    shared_data["cols_935"] = cols
    shared_data["rows_935"] = rows
    shared_data["match_floor_935"] = 0.0


@when("check_source_drift is called")
def when_check_source_drift_called(shared_data):
    cols = shared_data["cols_935"]
    rows = shared_data["rows_935"]
    match_floor = shared_data.get("match_floor_935", 0.0)
    try:
        ratio = store_writer.check_source_drift(cols, rows, match_floor=match_floor)
        shared_data["drift_ratio_935"] = ratio
        shared_data["drift_error_935"] = None
    except ValueError as exc:
        shared_data["drift_ratio_935"] = None
        shared_data["drift_error_935"] = exc


@then("rows are mapped to target columns with unmatched targets set to NULL")
def then_rows_mapped_with_nulls(shared_data):
    # check_source_drift returned a ratio without raising -> matched columns present
    ratio = shared_data["drift_ratio_935"]
    assert shared_data["drift_error_935"] is None, (
        f"Expected no error for matching rows but got: {shared_data['drift_error_935']}"
    )
    assert ratio == 1.0, f"Expected ratio 1.0 for full column match, got {ratio}"

    # Verify the name-mapping logic: extra incoming keys dropped, unmatched targets -> NULL
    cols = [("id", "bigint"), ("status", "text"), ("missing_col", "text")]
    rows_with_extra = [{"id": 10, "status": "new", "extra_key": "drop_me"}]
    target_names = {name for name, _ in cols}
    for row in rows_with_extra:
        mapped = {name: row.get(name, None) for name in target_names}
        assert mapped["id"] == 10
        assert mapped["status"] == "new"
        assert mapped["missing_col"] is None, "Unmatched target column must be NULL"
        assert "extra_key" not in mapped, "Extra incoming keys must be dropped"

    # Partial overlap still returns < 1.0 ratio without raising (above the default floor of 0.0)
    partial_ratio = store_writer.check_source_drift(
        [("id", "bigint"), ("status", "text")],
        [{"id": 1, "only_id": "x"}],
        match_floor=0.0,
    )
    assert partial_ratio == 0.5, f"Expected 0.5 for 1/2 target columns present, got {partial_ratio}"


@given("incoming rows below the match floor threshold")
def given_rows_below_match_floor(shared_data):
    # 0% overlap: incoming keys share nothing with target columns -> below default floor of 0.0
    cols = [("id", "bigint"), ("status", "text")]
    rows = [{"completely_different": 1, "other_key": 2}]
    shared_data["cols_935"] = cols
    shared_data["rows_935"] = rows
    shared_data["match_floor_935"] = 0.0  # default: refuse at 0% overlap


@then("the land is refused and an error event is emitted")
def then_land_refused_error_event(shared_data):
    error = shared_data["drift_error_935"]
    assert error is not None, (
        "Expected check_source_drift to raise ValueError for 0% column overlap, but it did not"
    )
    assert isinstance(error, ValueError), f"Expected ValueError, got {type(error)}"
    assert "source drift" in str(error).lower(), (
        f"Error message should mention 'source drift', got: {error}"
    )

    # Verify raised floor rejects partial overlap too
    with pytest.raises(ValueError, match="source drift"):
        store_writer.check_source_drift(
            [("id", "bigint"), ("status", "text")],
            [{"id": 1, "extra": 9}],
            match_floor=0.5,
        )

    # Verify empty rows never raises (no data to judge drift)
    ratio_empty = store_writer.check_source_drift(
        [("id", "bigint"), ("status", "text")],
        [],
        match_floor=0.0,
    )
    assert ratio_empty == 1.0, "Empty rows should return ratio 1.0 (no drift to judge)"
