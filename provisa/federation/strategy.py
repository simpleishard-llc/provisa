# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9d4b71-6a08-4f53-9e12-3c7a0d4f8b70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Federation strategy resolution — federate(datasource, table) (REQ-826).

The binding between a datasource table and the engine is a FEDERATION STRATEGY, the
method by which that source joins the engine's unified surface. ``federate`` resolves a
source to one of three strategies (and returns which was chosen, because freshness differs
per strategy):

- VIRTUAL      — the engine reaches the source live via an ATTACH connector (the engine
                 connector, or DuckDB ATTACH to postgres/mysql/sqlite). No copy, always
                 fresh; cache_ttl is irrelevant.
- SCAN         — the source is a file/object the engine reads in place, exposed as a view
                 with no data moved (read_csv/read_parquet, Iceberg/Delta). Freshness
                 follows the underlying file; cache_ttl is irrelevant.
- MATERIALIZED — no virtual or scan representation (live APIs, NoSQL, or an RDBMS
                 deliberately cached for latency); data is loaded into the engine's
                 reachable store. This is the ONLY strategy where cache_ttl is a reload
                 interval and residency/reload scheduling runs.

The chosen strategy depends on BOTH datasource capability (the source type) and engine
capability (whether a connector exists and its mechanism), so the same source may federate
by different strategies on different engines.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any

from provisa.core.source_type_descriptor import types_with
from provisa.federation.connector import Mechanism
from provisa.federation.engine import UnreachableSource

if TYPE_CHECKING:
    from provisa.core.models import Source
    from provisa.federation.cardinality import Estimate
    from provisa.federation.engine import FederationEngine
    from provisa.federation.promote import PushdownDemand


def engine_attaches(engine: Any, source_type: str) -> bool:
    """True iff ``engine`` reaches ``source_type`` LIVE in place (an ATTACH_* connector). Such a
    source MUST NOT be materialized/landed — the engine reads the file/db directly (DuckDB ATTACHes
    sqlite). Only FETCH/DIRECT source types are landed. ``engine`` may be the EngineRuntime wrapper
    or the bare FederationEngine; None (unknown) → False (fall back to landing)."""
    if engine is None:
        return False

    fed = (
        engine
        if getattr(engine, "connectors", None) is not None
        else getattr(engine, "engine", engine)
    )
    connector = getattr(fed, "connectors", {}).get(source_type)
    if connector is None:
        return False
    return bool(
        connector.reads_in_place
    )  # ATTACH_* or SCAN — read live in place, never landed (REQ-951)


def engine_attaches_source(engine: Any, source: Any) -> bool:
    """True iff ``engine`` reads ``source`` LIVE in place, judged by the reach :func:`federate`
    gives it: a source that asks to be read in place -- a code source, whose host or pgwire
    sidecar the engine attaches (REQ-2100, REQ-2267), or ``reach: "scan"`` (REQ-1867) -- by the
    connector the engine reaches it with (``connector_for_source``); any other by its type's reach
    (:func:`engine_attaches`, a live-attached JDBC source as the type its URL names, REQ-2191).
    ``engine`` may be the EngineRuntime wrapper or the bare FederationEngine; None -> False."""
    from provisa.federation.engine import FederationEngine
    from provisa.jdbc_source.attach import reach_type

    if engine is None:
        return False
    if FederationEngine.asks_in_place(source):
        fed = engine if getattr(engine, "connectors", None) is not None else engine.engine
        return fed.connector_for_source(source).reads_in_place
    return engine_attaches(engine, reach_type(source, engine))


def row_level_tables(state: Any, tables: list[dict]) -> list[dict]:
    """The tables (``state.tables`` rows) replicated ROW BY ROW on the bound engine (REQ-1865):
    the flag is set AND the engine does not read the table's source live in place
    (:func:`engine_attaches_source`, the reach :func:`federate` gives it). Elsewhere the engine
    reads the table in place and the flag is ignored."""
    from types import SimpleNamespace

    from provisa.codesource.attach import mapping_of
    from provisa.codesource.languages import ATTACHED_CODE_TYPES, served_by_code

    def _source(sid: str) -> Any:
        source_type = state.source_types[sid]
        view = SimpleNamespace(
            id=sid,
            type=SimpleNamespace(value=source_type),
            federation_hints=hints.get(sid, {}),
        )
        if source_type in ATTACHED_CODE_TYPES and served_by_code(source_type, hints.get(sid)):
            # A code source's attach is judged by its mode (CodeHost.attaches), which its mapping
            # names; no other source's reach reads its mapping, a Neo4j source read as a copy
            # (REQ-2491 (4)) included.
            view.mapping = mapping_of(state, sid)
        return view

    engine = state.federation_engine
    hints = state.source_federation_hints
    flagged = [t for t in tables if t.get("row_materialize")]
    sources = {sid: _source(sid) for sid in {t["source_id"] for t in flagged}}
    return [t for t in flagged if not engine_attaches_source(engine, sources[t["source_id"]])]


def read_through_its_server(engine: Any, source_type: str) -> bool:
    """Whether a source of ``source_type`` is read through its bundled connector server on
    ``engine``: a pgwire-replica type the engine lands through that server, or attaches through
    it (``Connector.served_by_bundle``). Trino reads files and Splunk with connectors of its own."""
    if source_type not in types_with("pgwire_replica"):
        return False
    if not engine_attaches(engine, source_type):
        return True
    return engine.connector_for(source_type).served_by_bundle


class Strategy(str, Enum):  # REQ-826
    VIRTUAL = "virtual"
    SCAN = "scan"
    MATERIALIZED = "materialized"


# How a type lands is its descriptor's (REQ-2251).
#
# ``pgwire_replica``: a type Provisa reaches only through its connector's Calcite pgwire server
# (REQ-947). Provisa starts that server from the source's backing-store config, connects as generic
# PostgreSQL, and lands a replica. Reachable as REPLICA on ANY fed engine (the pgwire bridge is the
# reader, not the engine's own connectors). ``files`` also SCANs live where an engine has a file
# connector (Trino); off such engines it federates by this replica path. An engine whose own
# postgres reach can speak to that server ATTACHes it live instead (DuckDB, REQ-1690) -- such an
# engine has a connector for the type, so it never reaches this gate.
#
# ``materialize_only``: a source with no live/scan representation on an engine that has no
# connector for it -- APIs, NoSQL, streaming feeds, a function's rows, a data-quality checker's or a
# profiler's results, a dbt source (which holds no table) -- federates only by being loaded into the
# tenant materialization store (MATERIALIZED). The DuckDB-ATTACH-only types (sqlite, firebird,
# airport, REQ-1730), the types only Trino attaches (pinot, druid, hive_s3) and those an engine may
# attach or land (google_sheets, motherduck, REQ-1998) each have a row-fetch wired in
# events/source_loader.py's build_adapter_loaders. Plain ``hive`` (Hadoop-local storage, not S3) is
# deliberately not one: its warehouse lives in a Docker named volume shared only between the
# metastore and Trino containers, with no host-reachable path for a native DuckDB-side process and
# no Hive Metastore client to resolve a table location, so it stays a clean UnreachableSource off
# Trino rather than a confusing "catalog not found" at execution.


def lands_replica(source_type: str) -> bool:
    """Whether Provisa lands ``source_type`` when no engine connector reaches it: a
    ``materialize_only`` or a ``pgwire_replica`` type (its descriptor)."""
    return source_type in types_with("materialize_only") | types_with("pgwire_replica")


def federate(
    source: Source,
    engine: FederationEngine,
    *,
    replicated: bool = False,
    demand: PushdownDemand | None = None,
    estimate: Estimate | None = None,
) -> Strategy:
    """Resolve a source's federation strategy on the given engine (REQ-826).

    ``replicated`` forces MATERIALIZED for a source that could federate live: the operator's
    settings put the read on its replica (``replica_routing.table_floor``, REQ-826). A source the engine can neither attach/scan nor
    materialize is rejected as unreachable (REQ-841).

    ``demand`` + ``estimate`` enable COST-BASED promotion: a VIRTUAL/SCAN source whose
    connector cannot push down a reducing operator this query needs, and whose scan is
    known-large, is promoted to MATERIALIZED (see promote.should_promote). Both must be
    supplied to arm promotion; absent them, resolution is capability-only as before.
    """
    from provisa.jdbc_source.attach import reach_type

    # REQ-2191: a JDBC source attached live here is reached as the built-in type its URL names.
    source_type = reach_type(source, engine)
    # REQ-1867: a source that asks to be read in place gets the engine's opt-in reach for its type
    # (refused by name when there is none); any other source gets its type's reach.
    if engine.asks_in_place(source) or engine.computes(source_type):
        # REQ-2251: a type the engine computes itself (the derived source) is reached by every
        # engine through connector_for, never by a connector in its collection.
        connector = engine.connector_for_source(source)
    else:
        connector = engine.connectors.get(source_type)

    if connector is not None and not replicated:
        modes = connector.reach_modes
        # A source the engine reads LIVE in place: a SCAN reach (file/object read as a view, no copy)
        # is Strategy.SCAN; an ATTACH reach (live DB) is Strategy.VIRTUAL. The connector's declared
        # reach mode decides — no source-type name heuristic (REQ-951).
        if connector.reads_in_place:
            strategy = Strategy.SCAN if Mechanism.SCAN in modes else Strategy.VIRTUAL
            if demand is not None and estimate is not None:
                from provisa.federation.promote import should_promote

                if should_promote(connector.capability(), demand, estimate):
                    return Strategy.MATERIALIZED  # reachable but weak pushdown on a large scan
            return strategy
        # Only DIRECT/FETCH — the engine cannot read the source live, so it is ALWAYS materialized
        # (landed + refreshed) so the engine can see it via the replica (REQ-951).
        return Strategy.MATERIALIZED

    # No connector (or forced): only materializable sources federate via the store — API/NoSQL/stream
    # feeds and the connector-pgwire-replica types (files/sharepoint/splunk read via their Calcite
    # pgwire server as generic postgres, then landed).
    if replicated or lands_replica(source_type):
        return Strategy.MATERIALIZED

    raise UnreachableSource(engine.name, source_type)


def requires_residency(strategy: Strategy) -> bool:  # REQ-825 stage-4b prep phase
    """Whether the PLAN stage must emit a residency prep step (load/refresh) before execute.

    Only MATERIALIZED owns residency; VIRTUAL and SCAN are effectively free (no prep phase).
    """
    return strategy is Strategy.MATERIALIZED
