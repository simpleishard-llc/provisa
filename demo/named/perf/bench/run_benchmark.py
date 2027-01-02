# Copyright (c) 2026 Kenneth Stott
# Canary: 5eaf445b-ca47-4509-bd81-026c44187b2b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Fully automated perf-demo benchmark runner. Runs queries.QUERIES against whichever Provisa
transports are reachable (pgwire/SQL, Bolt/Cypher, HTTP/Cypher-JSON, HTTP/GraphQL-JSON, Arrow
Flight (gRPC/Arrow), native gRPC/Protobuf), and writes a tagged JSON report plus a printed
summary table.

Transport vs. encoding: this matrix has two orthogonal axes, not N flat "transports" —
WIRE TRANSPORT (pgwire / Bolt / HTTP / gRPC) x ENCODING carried on it (SQL rows / Cypher-JSON /
GraphQL-JSON / Arrow / Protobuf). ``http`` and ``graphql`` are the SAME wire transport (both hit
this server's HTTP port), just different encodings on it (Cypher-JSON vs GraphQL-JSON) — see
HttpTransport/GraphqlTransport's docstrings. ``flight`` and ``grpc`` are likewise both gRPC
transport, differing only in encoding (Arrow vs Protobuf) — see FlightTransport/GrpcTransport's
docstrings. Each is still implemented as its own Transport subclass (one class per instance in
this matrix, transport+encoding together), matching every existing transport's pattern; the
distinction matters for how results should be read and for scoping the future 2-VM/network
benchmark (REQ-1859/1860), not for how this file is structured.

This script only ever talks to a Provisa instance that is ALREADY running — it never starts,
stops, or restarts Provisa itself (see orchestrate.sh, which is the piece meant to be run
directly; this script is what it invokes once per engine).

Two metrics anchor the report, deliberately different axes:
  - bytes/sec: the ONE number comparable across every query in the matrix regardless of shape
    (a single-row lookup and an 80M-row scan land on the same scale). Computed identically for
    every transport: json.dumps(rows, default=str) of the returned row data — a logical payload
    size, not a raw wire-protocol byte count, so the metric measures query cost, not encoding
    density. This is a deliberate methodology choice: Arrow's wire format is denser than pgwire's,
    but that's an encoding-efficiency fact, not something this benchmark is trying to isolate.
  - QPS + p50/p95/p99 latency: only meaningful comparing the SAME query across engines/transports,
    never across different queries in the matrix.

Every transport's run_sql/run_cypher returns (row_count, byte_count, overhead_s): overhead_s is
time that method itself spent computing byte_count (json.dumps, plus Arrow->Python conversion for
Flight) — real CPU cost, but the benchmark harness's own, not Provisa's/the network's. Every
latency sample subtracts it out. Without this, large_scan's ~8000 batches spent a material
fraction of "measured latency" JSON-serializing rows for the bytes/sec metric alone — confirmed
live on the GCP perf-bench run before this was split out.

Usage:
  python run_benchmark.py --engine duckdb --pgwire-host localhost --pgwire-port 5439 \\
      --bolt-host localhost --bolt-port 17687 --http-base-url http://localhost:8001 \\
      --flight-host localhost --flight-port 8815 --output-dir results
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import math
import os
import random
import re
import statistics
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import host_agent
from queries import QUERIES, Query
from server_answer import checked

# demo/named/perf/config.yaml, one level up from this script's own directory
# (demo/named/perf/bench/) — whose bench-* sources are federated into whichever engine
# (--engine duckdb/pg/trino) this run targets.
_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"


def _describe_sources() -> list[dict]:
    """The backend sources (postgresql/clickhouse/mongodb/neo4j) this benchmark federates,
    read directly from config.yaml's `sources:` list (the entries named bench-*, the rest being the
    standard demo's) rather than hardcoded here — so this
    report can never drift out of sync with what the demo actually registers."""
    import yaml

    doc = yaml.safe_load(_CONFIG_PATH.read_text())
    return [
        {"id": s["id"], "type": s["type"], "description": s.get("description")}
        for s in doc.get("sources", [])
        if s["id"].startswith("bench-")
    ]


TRANSPORTS = ("sql", "cypher", "http", "flight", "graphql", "grpc")


def _payload_bytes(rows: list[dict]) -> int:
    """Uniform, transport-independent measure of the data a query returned. Call per BATCH and
    accumulate — never on a full large result: building one Python list of every row AND a full
    JSON string of it simultaneously OOM-killed this harness on an 80M-row scan (31GB RSS, kernel
    oom-killer, confirmed live via dmesg on the GCP perf-bench run)."""
    return len(json.dumps(rows, default=str).encode("utf-8"))


# Sampling for _ByteEstimator: only json.dumps-measure 1 in every _SAMPLE_STRIDE batches, capped
# at _MAX_SAMPLED_BATCHES total. Row width in a generated synthetic table is uniform (same schema,
# similar value ranges throughout), so extrapolating total bytes from a sampled average bytes/row
# is statistically sound — and for large_scan's ~8000 batches, measuring (and dict-converting)
# every single one was real wall-clock time spent on the harness's OWN bookkeeping for its biggest
# cost center. Spread across the whole result (not just the first N batches) so the estimate isn't
# biased by any position-correlated row-size variation.
_SAMPLE_STRIDE = 8
_MAX_SAMPLED_BATCHES = 50


class _ByteEstimator:
    """Accumulates row_count exactly and byte_count as a sampled estimate across streamed
    batches — exact for small results (every batch gets sampled), extrapolated for large ones.
    ``overhead_s`` is real time this class spent on its own bookkeeping (row->dict conversion +
    json.dumps for sampled batches only), excluded from the caller's timed latency the same way
    as every other transport's overhead_s."""

    __slots__ = ("row_count", "overhead_s", "_sampled_bytes", "_sampled_rows", "_batch_idx")

    def __init__(self) -> None:
        self.row_count = 0
        self.overhead_s = 0.0
        self._sampled_bytes = 0
        self._sampled_rows = 0
        self._batch_idx = 0

    def add(self, n: int, raw_batch, to_dicts) -> None:
        """``n`` is this batch's row count (explicit, not len(raw_batch) — an Arrow RecordBatch
        uses .num_rows, not len()). ``raw_batch`` is whatever the transport buffers per-batch
        (asyncpg/neo4j Records, or an Arrow RecordBatch); ``to_dicts(raw_batch) -> list[dict]``
        converts it, called ONLY when this batch is actually sampled — a skipped batch pays no
        conversion cost at all, not just no json.dumps cost."""
        self.row_count += n
        take_sample = (
            self._batch_idx % _SAMPLE_STRIDE == 0
            and self._sampled_rows < _MAX_SAMPLED_BATCHES * _FETCH_BATCH_SIZE
        )
        if take_sample:
            t0 = time.perf_counter()
            self._sampled_bytes += _payload_bytes(to_dicts(raw_batch))
            self._sampled_rows += n
            self.overhead_s += time.perf_counter() - t0
        self._batch_idx += 1

    @property
    def byte_count(self) -> int:
        if self._sampled_rows == 0:
            return 0
        return round(self._sampled_bytes / self._sampled_rows * self.row_count)


# Bounded batch size for streaming a large result through row_count/byte_count accumulation
# instead of materializing the whole thing — see _payload_bytes's docstring for why this matters.
_FETCH_BATCH_SIZE = 10_000

# Query.category values whose result is big enough to need PgwireTransport's streaming
# transaction+cursor path (see its docstring's OOM history). Every other category's result is
# small enough that a single conn.fetch() round trip is both correct and far cheaper — matching
# queries.py's own category naming (large_scan="large_result", large_federated_join=
# "large_federated").
_LARGE_RESULT_CATEGORIES = {"large_result", "large_federated"}


@dataclass
class Sample:
    elapsed_s: float
    row_count: int
    payload_bytes: int
    error: str | None = None


@dataclass
class QueryResult:
    query_id: str
    category: str
    transport: str
    samples: list[Sample] = field(default_factory=list)
    concurrency: int | None = None  # set for concurrency-ramp samples
    # REQ-1894: which of the two full passes produced these samples (see run_both_cache_passes).
    # "nocache": no request opts into the response cache (it is opt-in, REQ-544 amended
    # 2026-09-30) — no hit is possible, so ALL iterations are real, independent executions and the
    # full percentile set over them is a statistically valid "cold" measurement (not one sample).
    # "cache": the request opts in (GraphQL @cached; SQL `-- @provisa cache=true`; Cypher
    # `// @provisa cache=true`; gRPC sends none here and never caches) — iteration 1 is dropped before computing
    # percentiles (per-maintainer instruction) because it is not guaranteed cache-cold (a prior
    # pass, or another query sharing the same governed shape/role, may have already warmed this
    # exact cache key), so it is neither a reliable cold sample nor a reliable warm one.
    cache_pass: str = "cache"
    # The query language the request was written in (sql/cypher/graphql/grpc), beside the
    # transport that carried it: flight carries SQL here, never Cypher, and the report says so.
    dialect: str = ""
    # Per transport, the request spans the server's trace receiver saw while this cell ran and
    # each stage's time per span (optimistic_load.stage_delta). Set only for a cold-key cell run
    # with --stage-tally-url; its error text instead when the spans did not all arrive.
    stages: dict | None = None

    @property
    def ok_samples(self) -> list[Sample]:
        return [s for s in self.samples if s.error is None]

    def summary(self) -> dict:
        ok = self.ok_samples
        errors = len(self.samples) - len(ok)
        # The first failure's text, so a failed cell says why in the report, not only on stderr.
        first_error = next((s.error for s in self.samples if s.error is not None), None)
        if not ok:
            return {
                "query_id": self.query_id,
                "category": self.category,
                "transport": self.transport,
                "dialect": self.dialect,
                "concurrency": self.concurrency,
                "cache_pass": self.cache_pass,
                "errors": errors,
                "first_error": first_error,
                "status": "all_failed",
                **({"stages": self.stages} if self.stages is not None else {}),
            }
        # REQ-1894: the "nocache" pass measures every iteration; the "cache" pass drops iteration
        # 1 (see cache_pass field doc above) before computing percentiles. Both are still
        # multi-sample percentiles, never a single-iteration number — a single sample is not
        # statistically reliable regardless of which pass it came from.
        measured = ok if self.cache_pass == "nocache" else ok[1:] or ok
        latencies_ms = sorted(s.elapsed_s * 1000 for s in measured)
        total_bytes = sum(s.payload_bytes for s in measured)
        total_rows = sum(s.row_count for s in measured)
        wall_s = (
            sum(s.elapsed_s for s in measured)
            if self.concurrency is None
            else max(s.elapsed_s for s in measured)
        )
        qps = len(measured) / wall_s if wall_s > 0 else None
        # Concurrency runs overlap in wall-clock time; sequential runs sum their own elapsed time
        # as a proxy for "time spent doing this query" (each ran back-to-back, single-threaded).
        return {
            "query_id": self.query_id,
            "category": self.category,
            "transport": self.transport,
            "dialect": self.dialect,
            "concurrency": self.concurrency,
            "cache_pass": self.cache_pass,
            "n": len(measured),
            "errors": errors,
            "first_error": first_error,
            "total_rows": total_rows,
            "total_bytes": total_bytes,
            "bytes_per_sec": total_bytes / wall_s if wall_s > 0 else None,
            "qps": qps,
            "ops_per_hour": qps * 3600 if qps is not None else None,
            "latency_ms_p50": statistics.median(latencies_ms),
            "latency_ms_p95": _percentile(latencies_ms, 0.95),
            "latency_ms_p99": _percentile(latencies_ms, 0.99),
            "latency_ms_max": latencies_ms[-1],
            **({"stages": self.stages} if self.stages is not None else {}),
        }


def _percentile(sorted_values: list[float], p: float) -> float:
    """Nearest-rank percentile of an ascending list: the smallest value with at least ``p`` of the
    values at or below it. Never below the median, however few the samples."""
    return sorted_values[max(0, math.ceil(p * len(sorted_values)) - 1)]


class Transport:
    name = "base"

    def available(self) -> bool:
        raise NotImplementedError

    def run_sql(self, *_args, **_kwargs) -> tuple[int, int, float]:
        """Returns (row_count, byte_count, overhead_s) — never the materialized rows themselves
        (a large result must stream through _FETCH_BATCH_SIZE-sized batches; see _payload_bytes).
        ``overhead_s`` is time this METHOD spent doing client-side bookkeeping (computing
        _payload_bytes) that the caller's wall-clock latency measurement must subtract out — it is
        real CPU cost, but it's the benchmark harness's own cost, not Provisa's/the network's, and
        including it inflated every reported latency (confirmed: for large_scan's ~8000 batches
        this was a significant fraction of the "measured" time)."""
        raise NotImplementedError

    def run_cypher(self, *_args, **_kwargs) -> tuple[int, int, float]:
        raise NotImplementedError

    def run_graphql(self, *_args, **_kwargs) -> tuple[int, int, float]:
        """Same (row_count, byte_count, overhead_s) contract as run_sql/run_cypher — GraphQL is
        just another query-text encoding, not a different result contract."""
        raise NotImplementedError

    def run_grpc(self, *_args, **_kwargs) -> tuple[int, int, float]:
        """Same contract, but the first arg is a query SPEC dict (queries.py's Query.grpc), not
        query text — the native gRPC surface has no query language, only per-table typed RPCs
        (Query{Type}/Query{Type}GroupBy). See GrpcTransport's docstring."""
        raise NotImplementedError

    def close(self) -> None:
        pass


async def _no_reset(_conn: Any) -> None:
    """The pool's ``reset``: nothing. asyncpg's default sends one more statement (``SELECT
    pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL``) as each connection is released,
    inside the timed region, which measured 1.3 to 1.45 ms on a point lookup. The harness leaves
    no session state to clear: it never sets one."""


PGWIRE_POOL_SIZE = 50  # real concurrent connections, independent of saturation's 4000 workers —
# see run_saturation's docstring: a pool caps actual backend connections at a realistic number
# (matching how a real client behaves) so saturation tests query throughput, not connection-slot
# exhaustion. A single shared psycopg2 connection (the original, buggy version of this class) is
# not thread-safe for concurrent cursor use at all — confirmed by 100% failures under load.


class PgwireTransport(Transport):
    """Raw SQL over Provisa's Postgres wire protocol server, via a connection pool (see
    PGWIRE_POOL_SIZE) so concurrent saturation load doesn't corrupt a single shared connection.

    Uses asyncpg, not psycopg2: psycopg2's default (unnamed) cursor is not a genuine streaming
    cursor — cur.execute() pulls the WHOLE result into libpq's internal buffer immediately, and
    fetchmany() only paginates that already-fully-buffered data client-side. That OOM-killed this
    harness on large_scan's 80M-row order_items (31GB RSS, confirmed via dmesg on the GCP
    perf-bench run) even after batching the row_count/byte_count accumulation — the buffering
    happened before the batching loop ever ran. asyncpg's cursor() genuinely streams: it uses the
    wire protocol's native Bind/Execute(limit)/PortalSuspend mechanism (not textual SQL DECLARE
    CURSOR/FETCH, which Provisa's pgwire compiler does not implement), the exact same mechanism
    Provisa's own DIRECT postgres driver already relies on for real streaming
    (provisa/executor/drivers/postgresql.py's _PgDirectStream) — so this works against Provisa's
    pgwire server as-is, no server-side feature gap to fill.

    asyncpg is async-native; this class runs its own event loop on a dedicated background thread
    so run_sql's callers (the sequential matrix runner and the saturation ramp's worker threads)
    keep the exact same synchronous call signature — asyncio.run_coroutine_threadsafe bridges each
    call onto that one loop, which is what actually lets asyncpg's connections be used safely from
    multiple caller threads without each needing its own event loop."""

    name = "sql"

    def __init__(self, host: str, port: int, role: str = "org_admin"):
        self.host, self.port = host, port
        self._pool = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        try:
            import asyncpg

            self._asyncpg = asyncpg
            self._loop = asyncio.new_event_loop()
            self._loop_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
            self._loop_thread.start()

            async def _connect() -> asyncpg.Pool:
                return await asyncpg.create_pool(
                    # pgwire username IS the role (verified live: "admin" is not a real role and
                    # fails "No schema for role 'admin'" — org_admin matches config.yaml's
                    # visible_to lists and config's default_assignments). REQ-1890: role is
                    # overridable to org_admin_unguarded (--bypass-relationship-guard) — same
                    # domain_access/visible_to grants, plus V002-only Capability.IGNORE_RELATIONSHIPS.
                    host=host,
                    port=port,
                    user=role,
                    password="ignored",
                    database="provisa",
                    min_size=1,
                    max_size=PGWIRE_POOL_SIZE,
                    # Provisa's pgwire has no server-side prepared-statement cache to reuse across
                    # connections the way real Postgres does — mirrors this project's own
                    # PgBouncer-transaction-mode guidance (asyncpg's usual advice for poolers).
                    statement_cache_size=0,
                    timeout=10,
                    reset=_no_reset,
                )

            self._pool = asyncio.run_coroutine_threadsafe(_connect(), self._loop).result(timeout=30)

            async def _probe() -> None:
                assert self._pool is not None
                async with self._pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")

            asyncio.run_coroutine_threadsafe(_probe(), self._loop).result(timeout=30)
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def available(self) -> bool:
        return self._pool is not None

    async def _async_run_sql(
        self, sql: str, params: dict, category: str = ""
    ) -> tuple[int, int, float]:
        # Literal substitution, not $1/$2 placeholders + args: confirmed live (isolated repro
        # against Provisa's pgwire) that conn.cursor(query, *args, ...) sends a real PREPARE, and
        # Provisa's pgwire describe_statement (vendor/buenavista/buenavista/postgres.py) raises an
        # unhandled exception for any parameter OID it doesn't recognize in its fixed TYPE_OIDS
        # table — which is exactly OID 0 (UNKNOWNOID, the standard wire-protocol convention for "a
        # type the client hasn't pinned down yet, infer it"), what asyncpg sends when it hasn't
        # been given explicit parameter types. The result is a malformed/empty ErrorResponse that
        # leaves the connection in a state where cleanup (transaction rollback on __aexit__) never
        # gets a reply — this IS the actual cause of point_lookup hanging indefinitely, not a
        # memory issue. Filed as a real Provisa pgwire protocol-compliance bug (unspecified
        # parameter types should be legal, not fatal); worked around here rather than fixed live
        # mid-benchmark. FlightTransport already does the same literal-embedding for the same
        # reason (see its own run_sql) — safe here since queries.py's params are fixed, trusted
        # benchmark literals, never external/adversarial input.
        pg_sql = sql
        for k, v in params.items():
            literal = f"'{v}'" if isinstance(v, str) else str(v)
            pg_sql = pg_sql.replace(f":{k}", literal)
        assert self._pool is not None
        # Raw asyncpg Records, NOT dicts: a real SQL client never serializes to JSON — asyncpg
        # hands back typed Python values straight off the binary wire protocol. dict()-converting
        # a batch exists only to feed _payload_bytes's json.dumps (the harness's own bytes/sec
        # measurement); _ByteEstimator only pays that cost for sampled batches, never all of them.
        estimator = _ByteEstimator()
        if category in _LARGE_RESULT_CATEGORIES:
            async with self._pool.acquire() as conn, conn.transaction():
                # A server-side cursor requires an open transaction (the read is read-only, so
                # this never needs a real commit decision — the `async with` context closes it
                # either way). Only worth paying the transaction+cursor/PortalSuspend round trips
                # for a result actually large enough to need streaming (see the class docstring's
                # OOM history) — a small result pays this for nothing (confirmed live: this
                # BEGIN+cursor(Bind/Execute/PortalSuspend)+COMMIT sequence, not any Provisa
                # server-side requirement — Provisa's own pgwire session is always
                # in_transaction() == False, per provisa/pgwire/server.py — was inflating
                # point_lookup's measured sql-transport latency well past its actual per-query
                # cost; conn.fetch() below is a single Parse+Bind+Execute+Sync, same as a real
                # lightweight client would use).
                #
                # cursor.fetch(n), NOT `async for record in conn.cursor(...)`: the async-for form
                # yields one Record per __anext__ call, so an 80M-row scan pays 80M coroutine
                # dispatches — confirmed live on perf-bench (large_scan via sql ran 50+ minutes,
                # client CPU pegged at ~39% the whole time with the server otherwise idle).
                # cursor.fetch(n) pulls a whole batch per call, cutting that to row_count/batch_size
                # dispatches.
                cur = await conn.cursor(pg_sql)
                while True:
                    batch = await cur.fetch(_FETCH_BATCH_SIZE)
                    if not batch:
                        break
                    estimator.add(len(batch), batch, lambda b: [dict(r) for r in b])
        else:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(pg_sql)
                if rows:
                    estimator.add(len(rows), rows, lambda b: [dict(r) for r in b])
        return estimator.row_count, estimator.byte_count, estimator.overhead_s

    def run_sql(self, sql: str, params: dict, category: str = "") -> tuple[int, int, float]:
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(
            self._async_run_sql(sql, params, category), self._loop
        ).result()

    def close(self) -> None:
        if self._pool is not None and self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._pool.close(), self._loop).result(timeout=10)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._loop_thread is not None:
            self._loop_thread.join(timeout=5)


class BoltTransport(Transport):
    """Cypher over Provisa's Bolt server, translated to SQL and run on the federated engine."""

    name = "cypher"

    def __init__(self, host: str, port: int, role: str = "org_admin"):
        self._driver = None
        self._thread = threading.local()
        self._sessions: list = []
        self._sessions_lock = threading.Lock()
        try:
            # provisa/bolt/session.py's no-auth branch (_resolve_user) offers EVERY compiled
            # role as selectable and takes role_id = roles[0] — with auth=None (no principal at
            # all) that's the first key of app_state.contexts in dict insertion order, NOT
            # necessarily "org_admin". Confirmed live: an anonymous connection resolved to some
            # other role lacking the perf-bench domain's Cypher label map, so `MATCH (o:Orders)`
            # (the real, compiler-verified label — confirmed via /admin/graphql compileQuery)
            # failed "Unknown label(s): ['Orders']" purely because of WHICH role the connection
            # picked, nothing to do with the label text itself. Presenting "org_admin" as the
            # basic-auth principal makes `_resolve_user`'s no-auth branch put it first
            # (`ordered = [principal, ...] if principal in app_state.contexts`), matching every
            # other transport's own explicit "org_admin" convention (pgwire's user=, gRPC's
            # x-provisa-role header) — the server's own auth.provider stays "none" either way,
            # this only selects which of the already-unauthenticated roles is used.
            #
            # REQ-1890: role is overridable via --bypass-relationship-guard, BUT Bolt's Cypher
            # queries run through provisa.pgwire._pipeline._govern_and_route_compiled
            # (provisa/bolt/session.py:1105,1233,1255,1298), whose own docstring says "No SQL
            # validation: the compiler produced this SQL from a governed AST" — V002's
            # _check_join_relationships (sql_validator.py) is a raw-SQL-path check and never
            # runs on this compiled path regardless of role/capability. Cypher's own
            # unregistered-relationship-type check (cypher_router.py's label_map.aliases lookup,
            # mirrored server-side for Bolt) is unconditional and unrelated to
            # IGNORE_RELATIONSHIPS. So org_admin_unguarded changes nothing measurable for this
            # transport — role is still threaded through for consistency/RLS/visibility parity.
            from neo4j import GraphDatabase, basic_auth

            self._driver = GraphDatabase.driver(f"bolt://{host}:{port}", auth=basic_auth(role, ""))
            self._driver.verify_connectivity()
            # One session per thread for the transport's whole lifetime, matching
            # FlightTransport's single persistent FlightClient (and every other transport's own
            # connection reuse). Per thread because a neo4j Session is not thread-safe: the
            # saturation ramp's threads sharing one failed `Expected structure, found marker`,
            # where the driver itself is safe to share. A session opened/closed per call pays a real network RESET round trip on close
            # (confirmed live: neo4j's driver, _sync/io/_pool.py's release(), calls
            # connection.reset() -- an actual RESET-message send+consume over the wire -- for
            # any connection not already in the reset state, which a just-run auto-commit query
            # never is). That per-call RESET is real Bolt-wire-protocol traffic a steady-state
            # client never pays (it keeps its session open across queries), so measuring it on
            # every iteration overstated Bolt's true per-query overhead.
            self._thread_session()
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def _thread_session(self):
        session = getattr(self._thread, "session", None)
        if session is None:
            assert self._driver is not None
            session = self._thread.session = self._driver.session()
            with self._sessions_lock:
                self._sessions.append(session)
        return session

    def available(self) -> bool:
        return self._driver is not None

    def run_cypher(self, cypher: str, params: dict) -> tuple[int, int, float]:
        assert self._driver is not None
        # Raw neo4j Records, not dicts — same reasoning as PgwireTransport: dict() conversion
        # exists only to feed _payload_bytes; _ByteEstimator only pays it for sampled batches.
        batch: list = []
        estimator = _ByteEstimator()
        result = self._thread_session().run(cypher, params)  # type: ignore[arg-type]
        for r in result:
            batch.append(r)
            if len(batch) >= _FETCH_BATCH_SIZE:
                estimator.add(len(batch), batch, lambda b: [dict(r) for r in b])
                batch = []
        if batch:
            estimator.add(len(batch), batch, lambda b: [dict(r) for r in b])
        return estimator.row_count, estimator.byte_count, estimator.overhead_s

    def close(self) -> None:
        for session in self._sessions:
            session.close()
        if self._driver:
            self._driver.close()


class HttpTransport(Transport):
    """Cypher-over-HTTP via POST /data/cypher (provisa/api/rest/cypher_router.py:419) — same
    parse->translate->govern->execute pipeline as Bolt, reached over a plain request/response
    call instead of a long-lived session. There is no raw-SQL-over-HTTP endpoint in Provisa
    (verified: no /data/sql or equivalent route exists) — GraphQL/JSON:API/REST are schema-driven,
    not free-SQL, so Cypher is the one HTTP surface that takes ad hoc query text like pgwire/Bolt
    do. This transport therefore only runs the matrix's `cypher` queries, not `sql` ones.

    No auth: `--demo perf` runs with auth.provider: none (config/provisa-install*.yaml, checked
    in), under which every request is auto-identified anonymous/org_admin with no token at all —
    verified in provisa/auth/middleware.py:417-441 ("there is no auth to validate against"), which
    reads the caller's role from the `X-Provisa-Role` header (default org_admin when absent) at
    provisa/auth/middleware.py:417-424. A benchmark against a SECURED Provisa instance would need
    a bearer token added here; this demo's whole point is a clean, predictable reset each time,
    including that posture, so no login step belongs in this tool.

    REQ-1890: role is overridable via --bypass-relationship-guard (X-Provisa-Role header, set
    explicitly below rather than relying on the org_admin default). BUT this endpoint
    (cypher_router.py) always executes through _govern_and_route_compiled (provisa/pgwire/
    _pipeline.py), whose docstring states "No SQL validation" — V002's _check_join_relationships
    never runs on this compiled path, for any role. The endpoint's own pre-check even hardcodes
    `bypass_relationship_guard=True` (cypher_router.py) as a no-op early gate, independent of
    role/capability. So org_admin_unguarded changes nothing measurable here; the header is set
    for RLS/visibility parity, not V002 bypass.
    """

    name = "http"

    def __init__(self, base_url: str, role: str = "org_admin"):
        self._client = None
        try:
            import httpx

            self._client = httpx.Client(
                base_url=base_url, timeout=120, headers={"X-Provisa-Role": role}
            )
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def available(self) -> bool:
        return self._client is not None

    def run_cypher(self, cypher: str, params: dict) -> tuple[int, int, float]:
        # The full response is already buffered by httpx before this code runs (no streaming-JSON
        # option here), so batching wouldn't reduce PEAK memory the way it does for the other
        # transports' server-side cursors — but this transport is never used for a large-result
        # query (HttpTransport only runs `cypher` queries, none of which are large_result), so the
        # once-materialized `dict_rows` list is bounded and this is not the same risk.
        assert self._client is not None
        resp = self._client.post("/data/cypher", json={"query": cypher, "variables": params})
        checked(resp)
        body = resp.json()
        columns, rows = body["columns"], body["rows"]
        # The array-of-arrays -> array-of-dicts conversion exists only so _payload_bytes has a
        # uniform row shape to json.dumps across every transport — real client code would just
        # read the array response directly against a known column order. Excluded from the timed
        # region along with _payload_bytes itself, same as every other transport.
        t0 = time.perf_counter()
        dict_rows = [dict(zip(columns, r)) if isinstance(r, list) else r for r in rows]
        byte_count = _payload_bytes(dict_rows)
        overhead_s = time.perf_counter() - t0
        return len(dict_rows), byte_count, overhead_s

    def close(self) -> None:
        if self._client:
            self._client.close()


def joined_rows(row: dict) -> int:
    """The rows a nested GraphQL object stands for as SQL's JOIN would return them, so the two can
    be compared: each relationship multiplies, and a row with no child is dropped as an inner join
    drops it. A list of scalars is one column's value, not a relationship (``groupKey``)."""
    count = 1
    for value in row.values():
        if isinstance(value, dict):
            count *= joined_rows(value)
        elif isinstance(value, list) and all(isinstance(v, dict) for v in value):
            count *= sum(joined_rows(v) for v in value)
    return count


class GraphqlTransport(Transport):
    """GraphQL-JSON encoding over the SAME HTTP transport HttpTransport already uses (POST
    /data/graphql, provisa/api/data/endpoint.py:208 graphql_endpoint — the http host:port,
    not a separate service). Distinguished from HttpTransport by encoding only: HttpTransport
    speaks Cypher-over-HTTP (REST/array-of-arrays JSON), this speaks Provisa's auto-generated
    GraphQL schema (nested object JSON, field names repeated per row — the "more intense
    serialization" this benchmark exists to compare).

    Query text/shape verified against the real schema generator, not guessed:
      - Root query field names camelCase the table name (default
        state.global_gql_naming_convention == "apollo_graphql", provisa/api/app.py:258-259;
        provisa/compiler/naming.py's generate_name/_apply_table_convention). `orders` -> `orders`,
        `order_events` -> `orderEvents`, `order_docs` -> `orderDocs`. Column names camelCase the
        same way (provisa/compiler/schema_inputs.py's _gql_col_name/apply_gql_name):
        `order_id` -> `orderId`, `customer_id` -> `customerId`.
      - `where` arg filters are typed per column: `{field: {eq: v}}` / `{gte: v, lte: v}` etc.
        (provisa/compiler/type_map.py's _filter_fields/_ordered_filter_fields/FILTER_TYPE_MAP;
        args wired in via schema_inputs.py's _build_db_field_args — args are `where`, `order_by`,
        `limit`, `offset`, `sample`, `distinct_on`, never a bare `filter`).
      - Aggregation is a `{field}GroupBy(by: [...])` root field returning
        `{ groupKey aggregate { count sum { col } ... } nodes { ... } }`
        (schema_gen.py's _build_group_by_query_field, gated by config.yaml's
        enable_group_by; aggregate_gen.py's build_agg_fields_type for the count/sum/avg/
        stddev/variance/min/max shape — sum/avg/etc. sub-fields are the RAW column name, e.g.
        `sum { amount }`, not camelCased, since aggregate_gen.py keys them by physical
        col_name directly).
      - HAS_EVENT/HAS_DOC relationships are now registered between orders/order_events/order_docs
        in config.yaml, so federated_join's GraphQL text is one nested selection under
        `pb__orders` (`orderEvents`/`orderDoc` — see queries.py's federated_join comment for the
        field-naming derivation) instead of multiple aliased root fields. Still one HTTP round
        trip per iteration, matching the SQL join's one round trip, now with a server-side JOIN
        too.
      - large_scan/large_federated_join have no GraphQL query text: a GraphQL response over
        threshold gets redirected to an S3 file manifest instead of inline JSON
        (X-Provisa-Redirect-Threshold, endpoint.py:223-231) — a fundamentally different
        response shape from every other transport's inline-JSON large_scan run, so it would not
        be measuring the same thing. Skipped rather than silently comparing apples to oranges.

    No auth, same reasoning as HttpTransport (`--demo perf` runs with auth.provider: none), same
    X-Provisa-Role header mechanism.

    REQ-1890: role is overridable via --bypass-relationship-guard. BUT provisa/api/data/
    endpoint.py's graphql_endpoint hardcodes `bypass_relationship_guard=True` unconditionally,
    with the comment "V002 (join relationship check) is always skipped for GraphQL because the
    SDL defines valid relationships by design" — independent of role/capability. So
    org_admin_unguarded changes nothing measurable here either; the header is set for
    RLS/visibility parity, not V002 bypass.
    """

    name = "graphql"

    def __init__(self, base_url: str, role: str = "org_admin"):
        self._client = None
        try:
            import httpx

            self._client = httpx.Client(
                base_url=base_url, timeout=120, headers={"X-Provisa-Role": role}
            )
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def available(self) -> bool:
        return self._client is not None

    def run_graphql(
        self, query: str, params: dict, no_cache: bool = False
    ) -> tuple[int, int, float]:
        # Same non-streaming caveat as HttpTransport: httpx already buffers the full response
        # before this code runs, but GraphqlTransport never runs large_scan/large_federated_join
        # (see class docstring), so the once-materialized row list is bounded — small enough that
        # sampling (_ByteEstimator) isn't needed here, unlike the streaming transports.
        assert self._client is not None
        if not no_cache:
            # REQ-544 (amended 2026-09-30): the response cache is per-request OPT-IN — the cache
            # pass asks for it with the operation-level @cached directive; the "nocache" pass
            # sends nothing (no read, no write by default). Inserted right after the operation
            # signature ("query(...)" or bare "query"), before the first "{" — every query in
            # queries.py uses that exact shape.
            query = re.sub(r"(query(?:\([^)]*\))?)\s*\{", r"\1 @cached {", query, count=1)
        resp = self._client.post("/data/graphql", json={"query": query, "variables": params})
        checked(resp)
        body = resp.json()
        if body.get("errors"):
            raise RuntimeError(f"GraphQL errors: {body['errors']}")
        data = body["data"]
        # Flatten every top-level (possibly aliased) root field's rows into one list — same
        # uniform-shape-for-_payload_bytes reasoning as HttpTransport's array-of-arrays -> dict
        # conversion, excluded from the timed region along with _payload_bytes itself.
        t0 = time.perf_counter()
        rows: list = []
        for value in data.values():
            rows.extend(value if isinstance(value, list) else [value])
        byte_count = _payload_bytes(rows)
        row_count = sum(joined_rows(row) for row in rows)
        overhead_s = time.perf_counter() - t0
        return row_count, byte_count, overhead_s

    def close(self) -> None:
        if self._client:
            self._client.close()


class FlightTransport(Transport):
    """Arrow Flight/gRPC — the columnar path backing the Python ADBC client and JDBC driver.
    Ticket schema verified against provisa/api/flight/server.py:481-530 (_do_get_inner): a JSON
    ticket with a `query` key (SQL or GraphQL, auto-detected), an optional `token` key, and a
    `role` key. No token is sent here — see HttpTransport's docstring for why `--demo perf` needs
    none; the server's own `_authenticate(None)` path handles an absent credential the same way.
    But `role` IS required even so: `_authenticate(None)` returns identity=None for this unsecured
    deployment, so do_get's `request["role"] = self._authorize_role(identity, request)` (which
    would derive a role from the identity) never runs — a query ticket with no `role` then hits
    do_get's own explicit `if not request.get("role"): raise "role is required"` guard. Every
    other transport supplies "org_admin" the same way (pgwire's `user="org_admin"`, gRPC's
    `x-provisa-role: org_admin` metadata) — Flight is no different, just via the ticket JSON.

    REQ-1890: role is overridable via --bypass-relationship-guard. This transport's SQL ticket
    path (`run_sql` below) is one of the two transports V002's relationship guard genuinely
    applies to: _do_get_sql_governed (provisa/api/flight/server.py) calls
    govern_batch_final_plan -> _govern_and_route (provisa/pgwire/_pipeline.py), the raw-SQL path
    that runs validate_sql/_check_join_relationships for real, gated by
    Capability.IGNORE_RELATIONSHIPS. org_admin_unguarded's grant measurably bypasses it here.
    """

    name = "flight"

    def __init__(self, host: str, port: int, role: str = "org_admin"):
        self._role = role
        self._client = None
        try:
            import pyarrow.flight as fl

            self._fl = fl
            self._client = fl.FlightClient(f"grpc://{host}:{port}")
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def available(self) -> bool:
        return self._client is not None

    def run_sql(self, sql: str, params: dict, category: str = "") -> tuple[int, int, float]:
        del category  # unused: Flight already streams record batches regardless of result size
        # reader.read_all() materializes the whole result as one Arrow Table, then .to_pylist()
        # doubles that into a Python list — the exact pattern that OOM-killed this harness on
        # large_scan's 80M-row order_items (31GB RSS, confirmed via dmesg on the GCP perf-bench
        # run). Iterate the stream's own chunks instead — never buffer more than one batch.
        pg_sql = sql
        for k, v in params.items():
            literal = f"'{v}'" if isinstance(v, str) else str(v)
            pg_sql = pg_sql.replace(f":{k}", literal)
        assert self._client is not None
        ticket = self._fl.Ticket(json.dumps({"query": pg_sql, "role": self._role}).encode())
        reader = self._client.do_get(ticket)
        estimator = _ByteEstimator()
        for chunk in reader:
            batch = chunk.data
            if batch is None or batch.num_rows == 0:
                continue
            # Arrow-to-Python conversion (to_pylist) is done ONLY so _payload_bytes can measure a
            # sampled batch's logical size — a real client that stays in Arrow never pays this,
            # and _ByteEstimator only calls it for batches it actually samples.
            estimator.add(batch.num_rows, batch, lambda b: b.to_pylist())
        return estimator.row_count, estimator.byte_count, estimator.overhead_s

    def close(self) -> None:
        if self._client:
            self._client.close()


class GrpcTransport(Transport):
    """Provisa's OTHER gRPC-based data-access surface — provisa/grpc/server.py's dynamically
    generated ``ProvisaService`` (package ``provisa.v1``), for querying registered tables
    directly via typed per-table RPCs. gRPC transport + Protobuf encoding, distinct from
    FlightTransport's gRPC transport + Arrow encoding (Arrow Flight/SQL streaming is its own,
    already-covered surface; this is the native `Query{Type}`/`Query{Type}GroupBy` RPC surface,
    verified against provisa/grpc/proto_gen.py + provisa/grpc/server.py + provisa/grpc/
    query_ir.py — not MCP, which is a tool-calling protocol, not a raw query surface).

    NO PRE-COMPILED .proto: the schema is generated per role at server boot. The role's .proto
    is published at GET /data/proto/{role} (REQ-525), so this transport fetches it over HTTP at
    startup, compiles it in-process with grpc_tools.protoc into a protobuf DescriptorPool, and
    builds message classes with google.protobuf.message_factory. gRPC server reflection is
    optional (REQ-1904: off unless auth is active or explicitly opted in), so it is not used.

    CORRECTED 2026-09-27 (re-verified live against provisa/grpc/server.py:422-423,667-675 and
    provisa/grpc/query_ir.py, not grepped from memory): `{Type}Request.filter`/
    `{Type}GroupByRequest.filter` ARE read server-side and DO apply as an AND-joined equality
    WHERE clause (REQ-1860) — the prior version of this docstring's "CONFIRMED GAP" claim was
    accurate when written but predates REQ-1860 landing filter support. A spec carrying a
    "filter" dict (see `run_grpc` below) is honored. This RPC surface is still single-table only
    (no join capability), so `grpc=None` remains correct for federated_join/large_federated_join/
    the cypher_* queries regardless of filter support — those need a join, not a filter. But
    point_lookup (a plain equality filter on one table) now has a real grpc spec below instead
    of being silently skipped.

    REQ-1890: role is overridable via --bypass-relationship-guard (`x-provisa-role` metadata,
    `run_grpc` below). BUT this surface is single-table only (no join capability — see above), so
    V002's join-relationship guard is structurally moot here regardless of role/capability, and
    server.py's typed RPC handlers route through _govern_and_route_compiled anyway (same "No SQL
    validation" compiled path as Bolt/HTTP-cypher/GraphQL). org_admin_unguarded changes nothing
    measurable here; the header is set for RLS/visibility parity, not V002 bypass.
    """

    name = "grpc"

    def __init__(
        self,
        host: str,
        port: int,
        http_base_url: str,
        role: str = "org_admin",
        auth_headers: dict[str, str] | None = None,
    ):
        self._role = role
        self._channel = None
        self._pool = None
        self._message_class_cache: dict[str, type] = {}
        try:
            import grpc as _grpc

            self._grpc = _grpc
            self._pool = self._compile_role_proto(http_base_url, role, auth_headers or {})
            # REQ-1899: matches the server's own raised max message size (provisa/grpc/server.py's
            # start_grpc_server) — a client-chosen batch_rows large enough to exceed the previous
            # 4MB default (e.g. large_scan's 65,536-row batches) needs the client side raised too,
            # or the response would be rejected on receipt even though the server sent it fine.
            self._target = f"{host}:{port}"
            self._channel = self.channel()
            _grpc.channel_ready_future(self._channel).result(timeout=10)
        except Exception as exc:  # noqa: BLE001 - availability probe
            self._error = str(exc)

    def available(self) -> bool:
        return self._channel is not None

    def channel(self) -> Any:
        """A new channel to the server on a connection of its own. Channels with the same target
        and options otherwise share one connection (gRPC's global subchannel pool), and the server
        spreads connections, not calls, over its worker processes (SO_REUSEPORT): a client of many
        simulated callers on one connection loads one worker."""
        return self._grpc.insecure_channel(
            self._target,
            options=[
                ("grpc.max_send_message_length", 32 * 1024 * 1024),
                ("grpc.max_receive_message_length", 32 * 1024 * 1024),
                ("grpc.use_local_subchannel_pool", 1),
            ],
        )

    @staticmethod
    def _compile_role_proto(http_base_url: str, role: str, auth_headers: dict[str, str]):
        """Fetch the role's published .proto and compile it (with the well-known imports shipped
        in grpc_tools) into a fresh DescriptorPool."""
        import tempfile
        from importlib import resources

        import httpx
        from google.protobuf import descriptor_pb2, descriptor_pool
        from grpc_tools import protoc

        resp = httpx.get(
            f"{http_base_url}/data/proto/{role}",
            headers={"X-Provisa-Role": role, **auth_headers},
            timeout=30,
        )
        checked(resp)
        well_known = str(resources.files("grpc_tools") / "_proto")
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "provisa.proto"
            src.write_text(resp.text)
            out = Path(d) / "provisa.pb"
            rc = protoc.main(
                [
                    "protoc",
                    f"-I{d}",
                    f"-I{well_known}",
                    "--include_imports",
                    f"--descriptor_set_out={out}",
                    str(src),
                ]
            )
            if rc != 0:
                raise RuntimeError(f"protoc failed ({rc}) compiling {role}'s published .proto")
            fds = descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes())
        pool = descriptor_pool.DescriptorPool()
        for fdp in fds.file:
            pool.Add(fdp)
        return pool

    def _resolve_message_class(self, full_name: str) -> type:
        """A ``provisa.v1.<Message>`` class from the role's compiled .proto."""
        if full_name in self._message_class_cache:
            return self._message_class_cache[full_name]
        from google.protobuf import message_factory

        assert self._pool is not None
        cls = message_factory.GetMessageClass(self._pool.FindMessageTypeByName(full_name))
        self._message_class_cache[full_name] = cls
        return cls

    def run_grpc(
        self, spec: dict, params: dict, category: str = "", no_cache: bool = True
    ) -> tuple[int, int, float]:
        assert self._channel is not None
        type_name = spec["type_name"]
        metadata = [("x-provisa-role", self._role)]  # matches every other transport's role
        if not no_cache:
            # REQ-544: gRPC opts into the response cache per call, in metadata.
            metadata.append(("x-provisa-cache", "true"))
        batch: list = []
        estimator = _ByteEstimator()
        # REQ-1899: a large scan-mode query uses the batched-rows RPC (Query{Type}Batch,
        # {Type}Batch messages) instead of the per-row Query{Type} RPC — live-measured root cause
        # of REQ-1898's amendment: one gRPC stream message per row pays per-message framing cost
        # ~2,000,000 times for a 2M-row scan (~190s), vs Flight SQL's ~31 Arrow batches (~20s).
        # Only scan-mode large-result queries opt in; group_by and small scans are unaffected and
        # keep using the original per-row RPC unchanged.
        use_batch = spec["mode"] == "scan" and category in _LARGE_RESULT_CATEGORIES

        # REQ-1860: {Type}Request.filter/{Type}GroupByRequest.filter ARE read server-side
        # (provisa/grpc/server.py:422-423,667-675 -> query_ir.grpc_table_to_semantic_sql /
        # grpc_table_to_group_by_graphql_text) -- re-verified live 2026-09-27, correcting this
        # class's own earlier "CONFIRMED GAP" docstring above, which was accurate when written
        # but predates REQ-1860 wiring filter support in. A spec's optional "filter" dict (column
        # name -> equality value, matching {Type}Filter's own field names in
        # provisa/grpc/proto_gen.py) becomes that sub-message.
        filter_dict = spec.get("filter")
        if spec["mode"] == "scan":
            request_cls = self._resolve_message_class(f"provisa.v1.{type_name}Request")
            if use_batch:
                response_cls = self._resolve_message_class(f"provisa.v1.{type_name}Batch")
                rpc_name = f"Query{type_name}Batch"
            else:
                response_cls = self._resolve_message_class(f"provisa.v1.{type_name}")
                rpc_name = f"Query{type_name}"
            # TEMPORARY (2026-09-26): matches queries.py's large_scan LIMIT 2000000 shrink — see
            # that comment. Restore limit=0 (unbounded) together with large_scan's own SQL text.
            request = request_cls(limit=2_000_000)
            # REQ-1899 (amended): batch_rows is a per-query CLIENT opt-in, not a server-wide
            # default — this benchmark knows which table it's asking about and how wide its rows
            # are, so it can safely request a bigger batch than the server's own conservative
            # default when it knows that's safe for THIS table. Ignored by the server unless
            # use_batch's RPC is actually being called.
            if use_batch and spec.get("batch_rows"):
                request.batch_rows = spec["batch_rows"]
            if filter_dict:
                filter_cls = self._resolve_message_class(f"provisa.v1.{type_name}Filter")
                request.filter.CopyFrom(filter_cls(**filter_dict))
        elif spec["mode"] == "group_by":
            request_cls = self._resolve_message_class(f"provisa.v1.{type_name}GroupByRequest")
            response_cls = self._resolve_message_class(f"provisa.v1.{type_name}GroupByRow")
            rpc_name = f"Query{type_name}GroupBy"
            # REQ-1361: an empty/unset funcs means "every function the schema exposes for this
            # table" (provisa/grpc/query_ir.py::_agg_fields_selection) -- confirmed live 2026-09-27
            # this was silently dropped here (a spec's own "funcs" key was never read), so every
            # group_by benchmark call computed count/sum/avg/stddev/variance/min/max across every
            # numeric AND comparable column regardless of what the spec asked for, not just the
            # single sum(amount) the sql/graphql/flight variants of the same query compute --
            # inflating this transport's measured cost with work no other transport was asked to do.
            #
            # REQ-1882: even with funcs narrowed (e.g. ["count","sum"]), each function still
            # applied to EVERY eligible column of that type -- live-measured 2026-09-28 on the
            # perf-bench VM: single_source_aggregation's grpc spec (funcs=["count","sum"], no
            # columns) took 4.24s per call vs ~2.3s for the identical sql/graphql/flight query,
            # because sum() ran over all 9 numeric columns instead of just "amount". `columns`
            # (new GroupByRequest field, provisa/grpc/query_ir.py::_agg_fields_selection) closes
            # that gap the same way `funcs` narrows by function -- see this spec's own "columns"
            # key below.
            request = request_cls(
                by=spec["by"], funcs=spec.get("funcs") or [], columns=spec.get("columns") or []
            )
            if filter_dict:
                filter_cls = self._resolve_message_class(f"provisa.v1.{type_name}Filter")
                request.filter.CopyFrom(filter_cls(**filter_dict))
        else:
            raise ValueError(f"unknown grpc query mode {spec['mode']!r}")

        stream = self._channel.unary_stream(
            f"/provisa.v1.ProvisaService/{rpc_name}",
            request_serializer=request_cls.SerializeToString,
            response_deserializer=response_cls.FromString,
        )
        from google.protobuf.json_format import MessageToDict

        for msg in stream(request, metadata=metadata):
            # REQ-1899: a batch-RPC response carries many rows in one message (msg.rows) — flatten
            # into the same row-accumulator the per-row RPC fills one row at a time, so the rest of
            # this method (sampling/estimation) is identical either way.
            if use_batch:
                batch.extend(msg.rows)
            else:
                batch.append(msg)
            if len(batch) >= _FETCH_BATCH_SIZE:
                # Proto message -> dict conversion (MessageToDict) exists only so _payload_bytes
                # can json.dumps a uniform row shape — a real client stays in typed proto
                # messages and never pays this, so it's excluded from the timed region exactly
                # like every other transport's own client-side bookkeeping, and _ByteEstimator
                # only pays it for sampled batches.
                estimator.add(len(batch), batch, lambda b: [MessageToDict(m) for m in b])
                batch = []
        if batch:
            estimator.add(len(batch), batch, lambda b: [MessageToDict(m) for m in b])
        return estimator.row_count, estimator.byte_count, estimator.overhead_s

    def close(self) -> None:
        if self._channel:
            self._channel.close()


_CALL_METHOD: dict[str, str] = {
    "sql": "run_sql",
    "cypher": "run_cypher",
    "graphql": "run_graphql",
    "grpc": "run_grpc",
}

_CACHE_HINT = {"sql": "-- @provisa cache=true", "cypher": "// @provisa cache=true"}


# Keys handed out so far, per cold-key query: one sequence for the whole process, so no sample on
# any transport or in either pass reuses a key a request already landed.
_COLD_KEYS: dict[str, itertools.count] = {}


def _params_for(q: Query) -> dict:
    """The query's parameters for one sample: a cold-key query gets the next unused key."""
    if q.cold_key is None:
        return q.params
    keys = _COLD_KEYS.setdefault(q.id, itertools.count(q.cold_key.first))
    return {**q.params, q.cold_key.param: next(keys)}


_SPAN_WAIT_S = 30.0


def _stage_totals_after(url: str, requests_before: int, expected: int) -> dict:
    """The receiver's tally once it holds ``expected`` more request spans than before (spans leave
    the server in export batches), or whatever it holds after ``_SPAN_WAIT_S``."""
    import optimistic_load

    deadline = time.monotonic() + _SPAN_WAIT_S
    while True:
        totals = optimistic_load._stage_totals(url)  # noqa: SLF001
        if sum(totals["requests"].values()) - requests_before >= expected:
            return totals
        if time.monotonic() >= deadline:
            return totals
        time.sleep(0.5)


def _run_sequential(
    transport: Transport,
    q: Query,
    method: str,
    text: str | dict,
    no_cache: bool = False,
    stage_tally_url: str | None = None,
) -> QueryResult:
    # REQ-1894: cache_pass records which of the two full passes (see run_all/main) produced this
    # result — QueryResult.summary() reads it to decide whether to measure every iteration
    # ("nocache") or drop iteration 1 ("cache"). See QueryResult.cache_pass's own docstring.
    cache_pass = "nocache" if no_cache else "cache"
    result = QueryResult(
        query_id=q.id,
        category=q.category,
        transport=transport.name,
        cache_pass=cache_pass,
        dialect=method,
    )
    call = getattr(transport, _CALL_METHOD[method])
    if method in _CACHE_HINT and not no_cache and isinstance(text, str):
        # REQ-544 (amended 2026-09-30): pgwire, Flight SQL, Bolt and /data/cypher opt into the
        # response cache per statement with a comment; the "nocache" pass sends none.
        text = f"{_CACHE_HINT[method]}\n{text}"
    tally_before = None
    if stage_tally_url is not None and q.cold_key is not None:
        import optimistic_load

        tally_before = optimistic_load._stage_totals(stage_tally_url)  # noqa: SLF001
    for i in range(q.iterations):
        params = _params_for(q)
        t0 = time.perf_counter()
        try:
            if method == "sql":
                n, byte_count, overhead_s = call(text, params, q.category)
            elif method == "graphql":
                n, byte_count, overhead_s = call(text, params, no_cache=no_cache)
            elif method == "grpc":
                n, byte_count, overhead_s = call(text, params, q.category, no_cache=no_cache)
            else:
                n, byte_count, overhead_s = call(text, params)
            # overhead_s (time spent computing _payload_bytes, and for Flight, Arrow->Python
            # conversion) is the benchmark harness's own client-side bookkeeping cost, not
            # Provisa's/the network's — excluded so reported latency reflects query cost, not
            # measurement cost. See Transport.run_sql's docstring.
            elapsed = (time.perf_counter() - t0) - overhead_s
            result.samples.append(Sample(elapsed, n, byte_count))
            print(
                f"    iter {i + 1}/{q.iterations}: {elapsed * 1000:.0f}ms, {n} rows, "
                f"{byte_count / 1e6:.1f}MB"
                + (f", {q.cold_key.param}={params[q.cold_key.param]}" if q.cold_key else ""),
                file=sys.stderr,
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001 - recorded as a failed sample, not fatal
            elapsed = time.perf_counter() - t0
            result.samples.append(Sample(elapsed, 0, 0, error=str(exc)))
            print(
                f"    iter {i + 1}/{q.iterations}: FAILED after {elapsed * 1000:.0f}ms: {exc}",
                file=sys.stderr,
                flush=True,
            )
    if tally_before is not None:
        import optimistic_load

        after = _stage_totals_after(
            stage_tally_url, sum(tally_before["requests"].values()), q.iterations
        )
        result.stages = optimistic_load.stage_delta(tally_before, after)
        seen = sum(d["request_spans"] for d in result.stages.values())
        if seen < q.iterations:
            result.stages["error"] = (
                f"{seen} of {q.iterations} request spans reached the receiver in {_SPAN_WAIT_S:.0f} s"
            )
    return result


@dataclass
class SaturationPoint:
    target_rate: float
    submitted: int
    completed: int
    errors: int
    timeouts: int
    achieved_ops_per_sec: float
    latency_ms_p50: float
    latency_ms_p99: float
    bytes_per_sec: float


# duration_s, target arrivals/sec — climbs well past any expected safe rate so the actual
# breaking point shows up in the data, matching artillery-concurrency-ramp.yml's shape.
SATURATION_PHASES: list[tuple[float, float]] = [
    (10, 1),
    (30, 50),
    (30, 200),
    (30, 500),
    (30, 1000),
    (30, 2000),
]


def _saturation_mix(method: str) -> list[tuple[float, str, dict, str]]:
    """70% point_lookup (small) / 30% single_source_aggregation (heavy) — 'varying size' load,
    matching artillery-concurrency-ramp.yml's two weighted scenarios. Neither is in
    _LARGE_RESULT_CATEGORIES today (large_scan/large_federated_join are never mixed in here), but
    the category rides along so PgwireTransport.run_sql still makes the right fetch()-vs-cursor
    call if that ever changes, instead of silently defaulting to the fast/unsafe path."""
    by_id = {q.id: q for q in QUERIES}
    small, heavy = by_id["point_lookup"], by_id["single_source_aggregation"]
    # method names line up 1:1 with Query's own field names (sql/cypher/graphql/grpc).
    small_text = getattr(small, method)
    heavy_text = getattr(heavy, method)
    if not small_text or not heavy_text:
        return []
    return [
        (0.7, small_text, small.params, small.category),
        (0.3, heavy_text, heavy.params, heavy.category),
    ]


# REQ-1894: bound on how long a phase's DRAIN wait can run past its own submission window, so a
# genuinely-overloaded phase (backlog far exceeds what the phase's own duration could ever drain)
# doesn't stall the whole ramp indefinitely — this caps drain time, not submission time; the
# submission schedule itself is never affected. A future still pending when this deadline hits is
# reported as a timeout (counted, not silently dropped) — matches how real load-testing tools
# (wrk2, vegeta) treat a request that outlives its budget, rather than waiting forever for a
# system that's actually falling over to eventually respond.
_SATURATION_DRAIN_CAP_S = 60.0


def run_saturation(transport: Transport, method: str) -> list[SaturationPoint]:
    """How many queries of varying size can this transport handle before it falls over.

    Open-model: submissions fire on a fixed schedule independent of completions, so a slow
    response never delays the next submission — avoids "coordinated omission" (see
    artillery-concurrency-ramp.yml's header for the full explanation; this is the same fix,
    applied to the transports Artillery can't reach). Approximated with a large thread pool
    (4000 workers, chosen to stay well above peak target rate x typical latency so submission
    queuing itself never becomes the bottleneck) rather than a true async event-loop scheduler —
    an honest methodology limitation, not a true open-loop implementation.

    For the `sql` transport, actual concurrent DB connections are capped at PGWIRE_POOL_SIZE
    (50), independent of the 4000 submission workers — a real client behaves the same way (a
    bounded pool, not one connection per request), so this tests query throughput rather than
    connection-slot exhaustion. Once in-flight sql load exceeds the pool size, psycopg2's
    ThreadedConnectionPool.getconn() raises immediately rather than queuing (fail-fast at the
    pool limit) — that shows up as errors in the report once load passes ~50 concurrent sql
    requests, which is a real, distinct "falling over" signal, not a bug in this harness.

    REQ-1894: a request is attributed to the phase it was SUBMITTED in (via its own Future,
    tracked explicitly — not a shared list snapshotted at a fixed wall-clock instant), and this
    function waits on that phase's own futures (bounded by _SATURATION_DRAIN_CAP_S) rather than a
    fixed `min(5.0, interval*50)` sleep. The old design under-counted any phase whose real service
    time exceeded that short fixed sleep — live-caught: a 30%-heavy-aggregate mix (2-6s/call)
    reported "0 ok" at every rate above 1/s for BOTH flight and grpc, because the drain sleep never
    gave those in-flight aggregate calls a chance to finish before the snapshot was taken. Waiting
    on the actual futures (up to the drain cap) fixes that without waiting unboundedly on a
    genuinely-overloaded system. `achieved_ops_per_sec` (completed / duration_s) is reported
    explicitly, so a straight offered-rate-vs-achieved-throughput curve is directly available
    (the standard way to express a saturation/capacity finding) instead of only a binary
    completed/submitted count per phase.
    """
    mix = _saturation_mix(method)
    if not mix:
        return []
    call = getattr(transport, _CALL_METHOD[method])
    weights = [w for w, _, _, _ in mix]
    choices = [(t, p, c) for _, t, p, c in mix]
    points: list[SaturationPoint] = []
    pool = ThreadPoolExecutor(max_workers=4000)

    def _one(text: str, params: dict, category: str) -> Sample:
        t0 = time.perf_counter()
        try:
            n, byte_count, overhead_s = (
                call(text, params, category) if method == "sql" else call(text, params)
            )
            return Sample((time.perf_counter() - t0) - overhead_s, n, byte_count)
        except Exception as exc:  # noqa: BLE001 - recorded as a failed sample, not fatal
            return Sample(time.perf_counter() - t0, 0, 0, error=str(exc))

    try:
        for duration_s, rate in SATURATION_PHASES:
            interval = 1.0 / rate if rate > 0 else 1.0
            end = time.monotonic() + duration_s
            futures: list[Future] = []
            next_fire = time.monotonic()
            while time.monotonic() < end:
                text, params, category = random.choices(choices, weights=weights, k=1)[0]
                futures.append(pool.submit(_one, text, params, category))
                next_fire += interval
                sleep_for = next_fire - time.monotonic()
                if sleep_for > 0:
                    time.sleep(sleep_for)
            submitted = len(futures)

            drain_deadline = time.monotonic() + _SATURATION_DRAIN_CAP_S
            samples: list[Sample] = []
            timeouts = 0
            for fut in futures:
                remaining = drain_deadline - time.monotonic()
                if remaining <= 0:
                    timeouts += 1
                    continue
                try:
                    samples.append(fut.result(timeout=remaining))
                except FuturesTimeoutError:
                    timeouts += 1

            ok = [s for s in samples if s.error is None]
            errors = len(samples) - len(ok)
            wall_s = time.monotonic() - (end - duration_s)  # actual span incl. drain, for QPS
            achieved = len(ok) / wall_s if wall_s > 0 else 0.0
            if ok:
                lat = sorted(s.elapsed_s * 1000 for s in ok)
                total_bytes = sum(s.payload_bytes for s in ok)
                points.append(
                    SaturationPoint(
                        rate,
                        submitted,
                        len(ok),
                        errors,
                        timeouts,
                        achieved,
                        statistics.median(lat),
                        _percentile(lat, 0.99),
                        total_bytes / wall_s if wall_s > 0 else 0.0,
                    )
                )
            else:
                points.append(
                    SaturationPoint(rate, submitted, 0, errors, timeouts, 0.0, 0.0, 0.0, 0.0)
                )
            print(
                f"    saturation[{transport.name}] rate={rate}/s: {len(ok)}/{submitted} ok, "
                f"{errors} errors, {timeouts} timeouts, achieved={achieved:.1f}/s",
                file=sys.stderr,
            )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return points


def run_all(
    transports: dict[str, Transport],
    query_ids: set[str] | None = None,
    on_result: Callable[[list[QueryResult]], object] | None = None,
    no_cache: bool = False,
    stage_tally_url: str | None = None,
) -> list[QueryResult]:
    # concurrency_ramp is NOT in QUERIES — it runs separately via artillery-concurrency-ramp.yml
    # (open-model arrival-rate load; this module only does closed-model sequential runs — see
    # that file's header for why the distinction matters for that one category).
    # `on_result`, called after every single query×transport result (not just at the end): a
    # multi-hour run has no business losing everything already collected to a crash anywhere
    # downstream (confirmed live: a hung transport's close() took out a 13-hour run's entire
    # report, which until then only got built and written after run_all AND the saturation ramps
    # AND every transport's close() all succeeded) — see main()'s checkpoint writer.
    results: list[QueryResult] = []
    for q in QUERIES:
        if query_ids is not None and q.id not in query_ids:
            continue
        # A cold_key query takes a fresh key every sample: a cached pass can never hit and only adds
        # write-through, so it runs in the nocache pass alone (maintainer 2026-12-10).
        if q.cold_key is not None and not no_cache:
            continue
        for method, text in (
            ("sql", q.sql),
            ("cypher", q.cypher),
            ("graphql", q.graphql),
            ("grpc", q.grpc),
        ):
            if not text:
                continue
            candidates = [
                t
                for t in transports.values()
                if t.available()
                and (
                    (
                        method == "sql" and t.name in ("sql", "flight")
                    )  # pgwire + Flight take raw SQL
                    or (
                        method == "cypher" and t.name in ("cypher", "http")
                    )  # Bolt + /data/cypher take Cypher
                    or (
                        method == "graphql" and t.name == "graphql"
                    )  # /data/graphql, GraphQL-JSON encoding
                    or (
                        method == "grpc" and t.name == "grpc"
                    )  # native ProvisaService, Protobuf encoding
                )
            ]
            for t in candidates:
                print(
                    f"  {q.id} [{q.category}] via {t.name} ({method})...",
                    file=sys.stderr,
                    flush=True,
                )
                results.append(
                    _run_sequential(
                        t, q, method, text, no_cache=no_cache, stage_tally_url=stage_tally_url
                    )
                )
                if on_result is not None:
                    on_result(results)
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, choices=["duckdb", "pg", "trino"])
    parser.add_argument("--pgwire-host", default="localhost")
    parser.add_argument("--pgwire-port", type=int, default=5439)
    parser.add_argument("--bolt-host", default="localhost")
    # 17687, not the standard Neo4j 7687 — verified live and hardcoded as the advertised routing
    # address in provisa/bolt/session.py.
    parser.add_argument("--bolt-port", type=int, default=17687)
    parser.add_argument("--http-base-url", default="http://localhost:8001")
    parser.add_argument("--flight-host", default="localhost")
    parser.add_argument("--flight-port", type=int, default=8815)
    # GraphQL is the SAME host:port as --http-base-url (POST /data/graphql, same FastAPI app as
    # POST /data/cypher) — no separate flag; see GraphqlTransport's docstring.
    # 50051 matches app_startup.py's GRPC_PORT/server_cfg["grpc_port"] default.
    parser.add_argument("--grpc-host", default="localhost")
    parser.add_argument("--grpc-port", type=int, default=50051)
    parser.add_argument("--output-dir", default="results")
    parser.add_argument(
        "--skip-saturation",
        action="store_true",
        help="Skip the per-transport saturation ramp (~8 min per engine run otherwise)",
    )
    parser.add_argument(
        "--bypass-relationship-guard",
        action="store_true",
        help="REQ-1890: authenticate every transport as org_admin_unguarded instead of "
        "org_admin — identical capabilities/domain_access/visible_to, plus "
        "Capability.IGNORE_RELATIONSHIPS, which bypasses ONLY V002's join-relationship guard "
        "(_check_join_relationships, sql_validator.py) on the raw-SQL path (sql/pgwire, "
        "flight). RLS, masking, domain-access, and column visibility stay fully active and "
        "identical to org_admin — this is not a general governance-bypass flag. Has no "
        "measurable effect on cypher (Bolt), http (Cypher-over-HTTP), graphql, or grpc: those "
        "surfaces route through _govern_and_route_compiled, which never runs V002's raw-SQL "
        "validation regardless of role (see each transport class's own docstring). Use this to "
        "measure engine-choice latency (pg/duckdb/trino) without V002's real governance cost as "
        "a confound, when comparing against database products with no equivalent feature. "
        "Default (flag absent) measures real governed-platform latency under org_admin.",
    )
    parser.add_argument(
        "--query-id",
        action="append",
        dest="query_ids",
        default=None,
        help="Run only this query id (repeatable). Default: the full matrix. For a supplemental "
        "re-run of one query added after another engine's round already completed, so all "
        "engines get comparable coverage without re-running the whole matrix.",
    )
    parser.add_argument(
        "--start-at",
        default=None,
        help="Skip every query BEFORE this query id in queries.QUERIES's order (inclusive of the "
        "named id) — resumes a matrix run from a known-good point instead of re-running "
        "everything already-passing legs before a fix under test. Mutually exclusive with "
        "--query-id; unlike --query-id this only bounds the START, every later query still runs.",
    )
    parser.add_argument(
        "--optimistic",
        action="store_true",
        help="Run ONLY the most-optimistic request (queries.OPTIMISTIC: one row, one column, no "
        "predicate, cached where the transport has an opt-in) as a closed-loop ramp on every "
        "transport, from several client processes — see optimistic_load.py; needs --setup (REQ-1911). Results land in "
        "<output-dir>/optimistic/<transport>.json; the query matrix is not run.",
    )
    import optimistic_load

    optimistic_load.add_arguments(parser)
    args = parser.parse_args()
    if args.start_at and args.query_ids:
        parser.error("--start-at and --query-id are mutually exclusive")
    if args.optimistic:
        import setup_contract

        try:
            optimistic_load.run_from_args(args, Path(args.output_dir) / "optimistic")
        except setup_contract.SetupError as exc:
            parser.error(f"setup contract: {exc}")
        return 0
    query_ids = set(args.query_ids) if args.query_ids else None
    if args.start_at:
        all_ids = [q.id for q in QUERIES]
        if args.start_at not in all_ids:
            parser.error(f"--start-at {args.start_at!r} is not a known query id: {all_ids}")
        query_ids = set(all_ids[all_ids.index(args.start_at) :])

    # REQ-1890: org_admin_unguarded is org_admin's clone (demo/named/perf/config.yaml) plus
    # Capability.IGNORE_RELATIONSHIPS — bypasses V002's relationship guard only, nothing else.
    role = "org_admin_unguarded" if args.bypass_relationship_guard else "org_admin"
    transports: dict[str, Transport] = {
        "sql": PgwireTransport(args.pgwire_host, args.pgwire_port, role),
        "cypher": BoltTransport(args.bolt_host, args.bolt_port, role),
        "http": HttpTransport(args.http_base_url, role),
        "flight": FlightTransport(args.flight_host, args.flight_port, role),
        "graphql": GraphqlTransport(args.http_base_url, role),
        "grpc": GrpcTransport(args.grpc_host, args.grpc_port, args.http_base_url, role),
    }
    for name, t in transports.items():
        status = (
            "reachable" if t.available() else f"UNAVAILABLE ({getattr(t, '_error', 'unknown')})"
        )
        print(f"[{name}] {status}", file=sys.stderr)

    # out_path is fixed up front (named for the run's START, not its end) and (re)written after
    # every single result and after every saturation ramp — not just once at the very end. A
    # multi-hour run has no business losing everything already collected to a crash anywhere
    # downstream of the actual measurements (confirmed live: a hung transport's close() took out
    # a 13-hour run's entire report, which until this change only got built and written after
    # run_all AND every saturation ramp AND every transport's close() all succeeded in one go).
    out_dir = Path(args.output_dir) / args.engine
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    saturation: dict[str, list[dict]] = {}
    # REQ-1894: two full passes, not one run split after the fact — "cold"/uncached numbers must
    # come from every iteration with the response cache genuinely unused (no opt-in hint — the
    # cache is per-request opt-in, see GraphqlTransport.run_graphql / _run_sequential), so they're real,
    # independent executions throughout, not a single first-iteration sample (not statistically
    # reliable) and not contaminated by a warm cache entry left by a prior identical call. The
    # cache-enabled pass is still run in full (not skipped) — it exercises the cache-hit code path
    # itself (key computation, lookup, audit/egress accounting for a hit), which is real product
    # behavior worth measuring on its own, not just a contaminant to avoid; QueryResult.summary()
    # drops that pass's iteration 1 (not guaranteed cache-cold) before computing its percentiles.
    _prior_pass_results: list[QueryResult] = []
    sources = _describe_sources()
    transports_tested = sorted(name for name, t in transports.items() if t.available())
    host = host_agent.host_facts({})

    def _checkpoint(results_so_far: list[QueryResult]) -> list[dict]:
        summaries = [r.summary() for r in _prior_pass_results + results_so_far]
        report = {
            "engine": args.engine,
            "host": host,
            "sources": sources,
            "transports_tested": transports_tested,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            # REQ-1890: true only when every transport ran as org_admin_unguarded (V002's
            # join-relationship guard bypassed on the raw-SQL path — sql/pgwire, flight). RLS,
            # masking, domain-access, and column visibility are identical to org_admin either
            # way — this field never means "governance disabled".
            "relationship_guard_bypassed": args.bypass_relationship_guard,
            # Where the server's traces went during this run: orchestrate.sh exports
            # PROVISA_BENCH_TRACE_COLLECTOR=noop (noop_otlp_receiver.py); a run started any other
            # way records that nothing stated it.
            "trace_collector": os.environ.get("PROVISA_BENCH_TRACE_COLLECTOR", "unspecified"),
            "results": summaries,
            "saturation": saturation,
        }
        tmp_path = out_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(report, indent=2, default=str))
        tmp_path.replace(out_path)  # atomic on POSIX — out_path is never left half-written
        return summaries

    print(f"Running benchmark matrix (no-cache pass), engine={args.engine}...", file=sys.stderr)
    nocache_results = run_all(
        transports,
        query_ids,
        on_result=_checkpoint,
        no_cache=True,
        stage_tally_url=args.stage_tally_url,
    )
    _prior_pass_results = nocache_results
    print(f"Running benchmark matrix (cache pass), engine={args.engine}...", file=sys.stderr)
    cache_results = run_all(
        transports,
        query_ids,
        on_result=_checkpoint,
        no_cache=False,
        stage_tally_url=args.stage_tally_url,
    )
    results = nocache_results + cache_results
    # `results` is now self-contained (both passes) — any later _checkpoint(results) call must
    # not also re-prepend _prior_pass_results, or the nocache set gets counted twice (confirmed
    # live: 21 nocache query/transport combos each appeared 2x in the written JSON, cache combos
    # only once, from the two _checkpoint(results) calls below before this reset existed).
    _prior_pass_results = []

    if not args.skip_saturation:
        # sql (pgwire) + cypher (Bolt) + flight + grpc here; "http" AND "graphql" are excluded —
        # both are encodings on the one HTTP transport artillery-concurrency-ramp.yml already
        # saturates more rigorously (open-model arrival-rate load), so running either here would
        # just produce a second, conflicting saturation number for the same underlying surface.
        # "grpc" is included for structural symmetry with sql/cypher/flight (its own distinct
        # wire transport, not HTTP) — but as of this change it will report an empty ramp: the 70/30
        # mix needs point_lookup, and point_lookup.grpc is None (native gRPC's Query{Type}
        # RPC ignores its filter field server-side — see GrpcTransport's docstring), so
        # _saturation_mix returns [] for method="grpc" until that server-side gap is fixed.
        print("Running per-transport saturation ramps...", file=sys.stderr)
        for name, method in (
            ("sql", "sql"),
            ("cypher", "cypher"),
            ("flight", "sql"),
            ("grpc", "grpc"),
        ):
            t = transports[name]
            if not t.available():
                continue
            points = run_saturation(t, method)
            saturation[name] = [asdict(p) for p in points]
            _checkpoint(results)

    for t in transports.values():
        try:
            t.close()
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup, never masks the report
            print(f"Warning: {t.name}.close() failed: {exc}", file=sys.stderr)

    summaries = _checkpoint(results)
    _print_table(summaries)
    print(f"\nWrote {out_path}")
    return 0


def cell_label(summary: dict) -> str:
    """A cell's transport with the dialect it carried, e.g. ``flight(sql)`` or ``http(cypher)``."""
    return f"{summary['transport']}({summary['dialect']})"


def format_table(summaries: list[dict]) -> str:
    header = (
        f"{'query_id':<26} {'pass':<7} {'transport(dialect)':<18} {'conc':>5} {'n':>5} "
        f"{'errors':>6} {'rows/iter':>10} {'QPS':>10} {'bytes/s':>14} {'p50ms':>8} {'p95ms':>8} "
        f"{'p99ms':>8}"
    )
    lines = ["", header, "-" * len(header)]
    for s in summaries:
        prefix = f"{s['query_id']:<26} {s['cache_pass']:<7} {cell_label(s):<18} "
        if s.get("status") == "all_failed":
            lines.append(
                f"{prefix}{'':>5} {'':>5} {s['errors']:>6} ALL FAILED: {s['first_error'] or ''}"[
                    :240
                ]
            )
            continue
        lines.append(
            f"{prefix}{str(s['concurrency'] or ''):>5} {s['n']:>5} {s['errors']:>6} "
            f"{s['total_rows'] / s['n']:>10.0f} {s['qps']:>10.1f} {s['bytes_per_sec']:>14,.0f} "
            f"{s['latency_ms_p50']:>8.1f} {s['latency_ms_p95']:>8.1f} {s['latency_ms_p99']:>8.1f}"
        )
    return "\n".join(lines)


def _print_table(summaries: list[dict]) -> None:
    print(format_table(summaries))


if __name__ == "__main__":
    raise SystemExit(main())
