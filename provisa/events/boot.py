# Copyright (c) 2026 Kenneth Stott
# Canary: 664216d7-3a5c-46cc-9e4e-8b584f7c50cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Event-loop boot orchestration (REQ-941) — build the processors from config and register the
runtime jobs on the embedded scheduler.

``build_processors`` turns a list of :class:`NodeSpec` (one per node — a landed source table or an
MV, with its already-built ``handle``) into the ``TableProcessor`` set, sharing one lineage-derived
``dependents_of``. ``register_runtime`` adds the periodic tick (drain each processor's pending work)
and the reaper (reclaim stale leases) to the embedded APScheduler, plus each poll node's own
interval job / kafka listener. The app supplies the config→spec mapping and the real collaborators
(a source loader, the engine's MV ``run_query``); everything below is transport-agnostic wiring.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlglot.expressions as exp

from provisa.core.change_signal import is_poll, is_push
from provisa.events import queue, supervisor
from provisa.events.nodes import source_node, view_node
from provisa.events.injector import Probe
from provisa.events.processor import (
    MVTableProcessor,
    SourceTableProcessor,
    TableProcessor,
)

# The handle a node runs on its claimed events → (event_type, payload, content_hash) | None (REQ-981).
Handle = Callable[..., Awaitable["tuple[str, dict, str | None] | None"]]


@dataclass(frozen=True)
class NodeSpec:
    """One node in the DAG: a landed source table (``kind='source'``) or an MV (``kind='mv'``), with
    its ingestion parameters and its pre-built ``handle`` (from the handlers factories)."""

    node: str
    kind: str  # "source" | "mv"
    change_signal: str
    watermark_column: str | None
    handle: Handle
    poll_seconds: int | None = None  # poll nodes: the timer cadence
    probe_factory: Callable[[], Probe] | None = None  # poll nodes: a fresh probe per fire
    probe_type: str = "none"  # REQ-982: input-probe method (drives the injected event shape)
    debounce_quiet: float = 0.0  # REQ-963: live-MV debounce quiet window; 0 = real-time
    debounce_max_delay: float | None = None  # REQ-963: staleness-SLA cap under churn
    # REQ-961/962: the periodic deadline source (calendar boundary + lateness) — mutually exclusive
    # with debounce; its freshness contract (expected-events list) and the per-input freshness reader.
    deadline_source: Any | None = None
    expected_events: list[str] | None = None
    freshness_of: Callable[[str], Any] | None = None
    # REQ-965: the declared downstream emit-outcome SET (None = default single-shape fan-out) and the
    # demand-driven per-shape router (dependents that subscribe to each shape).
    emit_outcomes: frozenset[str] | None = None
    subscribers_of: Callable[[str, str], list[str]] | None = None
    # REQ-957: compiled preprocess(rows, ctx) hook, run after produce and before land. None = identity.
    preprocess: Callable[..., Any] | None = None
    # An MV's committed refresh, told to what a read asks whether the view is fresh
    # (MVTableProcessor.on_refreshed). None for a source node.
    on_refreshed: Callable[[tuple[str, dict] | None], Awaitable[None]] | None = None
    on_started: Callable[[], Awaitable[bool]] | None = (
        None  # and told when one starts (its on_started)
    )
    # REQ-1632: a source node whose table has a replica in the store -- one it lands rows into,
    # or whose whole copy the data replicator builds. Boot posts it nothing: the boot reconcile
    # has kept its matching replica or created a missing one empty, and the refresh fills it.
    replica: bool = False
    # REQ-855: a source node whose probe, and not its TTL, says when its replica is rebuilt
    # (the rule replica_builds._probe_decides gives its clock by): its poll is work for itself.
    probe_decides: bool = False


def _probe_factory(
    probe_type: str,
    *,
    query_scalar: Any | None,
    ref: exp.Table | None,
    watermark_column: str | None,
    sentinel_path: str | None = None,
    source_path: str | None = None,
    file_glob: str | None = None,
    loader_probe: Probe | None = None,
    storage_options: Any = None,
) -> Callable[[], Probe]:
    """Build a node's probe factory from its resolved ``probe_type`` (REQ-982). Each fire yields a
    fresh transport (``() -> str | None``) via :func:`probes.build_probe`; ``check_node`` compares the
    returned token to the persisted baseline. A watermark/count transport needs the SQL scalar runner
    + table ref (injected); hash/none (and any unwired transport) return a None token, degrading the
    node to its TTL cadence where the REQ-981 output hash still gates an unchanged ripple."""
    from provisa.events.probes import build_probe

    def factory() -> Probe:
        return build_probe(
            probe_type,
            query_scalar=query_scalar,
            ref=ref,
            watermark_column=watermark_column,
            sentinel_path=sentinel_path,
            source_path=source_path,
            file_glob=file_glob,
            loader_probe=loader_probe,
            storage_options=storage_options,
        )

    return factory


def _source_path(src: Any) -> str | None:
    """Where the source's files are (REQ-788), or None for a source that names no path."""
    from provisa.core.secrets import resolve_secrets

    return resolve_secrets(getattr(src, "path", "") or "") or None


def table_probe_factory(
    src: Any,
    tbl: Any,
    args: Any,
    *,
    probe_scalar: Callable[[Any, Any], Any] | None,
    loader_probe: Probe | None,
) -> Callable[[], Probe]:
    """The probe of a registered table, from its resolved landing ``args`` (REQ-982): the one its
    node's timer fires and a freshness-gated read asks (``federation.replica_probe``).
    watermark/count read the source with the injected SQL scalar runner
    (``app_wiring.make_probe_scalar``); hash/none degrade to the TTL cadence (a None token) where
    the REQ-981 output hash gates the ripple. ``loader_probe`` is what the source's own adapter
    gives for the table, when it can ask its provider whether the table changed."""
    from provisa.compiler.naming import source_to_catalog
    from provisa.file_source.cloud_drive import drive_storage_options

    return _probe_factory(
        args.probe_type,
        query_scalar=probe_scalar(src, tbl) if probe_scalar is not None else None,
        ref=exp.table_(
            tbl.table_name, db=tbl.schema_name, catalog=source_to_catalog(src.id), quoted=True
        ),
        watermark_column=args.watermark_column,
        sentinel_path=getattr(src, "sentinel_path", None),  # REQ-1148
        source_path=_source_path(src),
        file_glob=getattr(tbl, "file_glob", None),  # REQ-788
        # REQ-2280: a onedrive:// or gdrive:// glob is stat'd with the source's sign-in.
        storage_options=drive_storage_options(src) if getattr(tbl, "file_glob", None) else None,
        loader_probe=loader_probe,
    )


def _resolve_mv_deadline(
    mv: Any,
    calendar_registry: Any,
    freshness_of: Callable[[str], Any] | None,
    expected_events_of: Callable[[Any], list[str]] | None,
) -> tuple[Any | None, list[str] | None, Callable[[str], Any] | None, float, float | None]:
    """Resolve an MV's deadline source (REQ-961/962/963). A declared ``calendar`` → a periodic
    :class:`PeriodicCalendar` source with its freshness contract — the input nodes
    ``expected_events_of`` resolves for it (declared expected-events, else every input it reads,
    ``events.nodes.expected_event_nodes``) — and a required registry + freshness reader; otherwise
    the live debounce knobs flow through unchanged. Returns (deadline_source, expected_events,
    freshness_of, quiet, max_delay)."""
    calendar = getattr(mv, "calendar", None)
    if calendar is None:
        return None, None, None, mv.debounce_quiet, mv.debounce_max_delay
    from provisa.events.calendars import parse_grain_spec
    from provisa.events.deadlines import PeriodicCalendar

    if calendar_registry is None:
        raise ValueError(f"MV {mv.target_table!r} declares calendar {calendar!r} but no registry")
    grain = getattr(mv, "grain", None)
    if grain is None:
        raise ValueError(f"MV {mv.target_table!r}: calendar declared without a grain")
    # REQ-962/1168: grain is a nesting grain ("daily".."annual") OR an nth-weekday recurrence
    # ("3WE"/"LFR"); parse_grain_spec resolves either. PeriodicCalendar accepts both forms.
    source = PeriodicCalendar(
        calendar=calendar_registry.get(calendar),
        grain=parse_grain_spec(grain),
        allowed_lateness=float(getattr(mv, "allowed_lateness", 0.0)),
        business_day=bool(getattr(mv, "business_day_grain", False)),
    )
    if expected_events_of is None:
        raise ValueError(
            f"MV {mv.target_table!r} declares calendar {calendar!r} but no expected-events "
            "resolution was given"
        )
    return source, expected_events_of(mv), freshness_of, 0.0, None


# The change signals a table read in place may declare to have its views follow its changes.
WATCHED_SIGNALS = frozenset({"probe", "ttl_probe"})


def watched_live(tbl: Any, src: Any) -> bool:
    """Whether a table read where it lies is watched for the views over it: it declares a probing
    change signal, its own else its source's. A live table that declares none (the default ttl)
    has no node: it is current at every read, and the views over it refresh on their own cadence."""
    signal = getattr(tbl, "change_signal", None) or getattr(src, "change_signal", None)
    return signal in WATCHED_SIGNALS


def build_source_node_spec(
    tbl: Any,
    src: Any,
    *,
    engine: Any,
    engine_runtime: Any,
    source_fetch: Callable[[Any, Any], Any],
    probe_scalar: Callable[[Any, Any], Any] | None = None,
    source_probe: Callable[[Any, Any], Probe | None] | None = None,
    replica_build: Callable[[tuple[str, str, str]], Any] | None = None,
    write_lock: Callable[[tuple[str, str, str]], Any] | None = None,
) -> NodeSpec | None:
    """One source table's :class:`NodeSpec` (REQ-941), or ``None`` when it is parameterized (no
    snapshot), a column's type isn't resolved yet, or it is read where it lies (doesn't federate
    MATERIALIZED) with no probing change signal declared. A live table that declares one
    (:func:`watched_live`) is a signal-only node: its probe runs and its change is posted to the
    views over it, and nothing lands.

    Factored out of :func:`specs_from_config`'s per-table loop so a scoped, single-node rewire
    (``wire_new_poll_jobs``, provisa/events/app_wiring.py) can build exactly the ONE new node's spec
    without re-deriving every other already-registered source's — the blanket re-wire that approach
    replaces (calling ``wire_event_loop`` again on every schema rebuild) was tried and reverted; see
    the requirements entry for the regression it caused."""
    from provisa.events.handlers import make_source_land
    from provisa.federation.engine import UnreachableSource
    from provisa.federation.residency import resolve_landing_args
    from provisa.federation.replica_routing import owns_replica
    from provisa.federation.strategy import Strategy, federate

    # A type that owns no replica (a checker's scans, a profiler's results, ingest, a live-only
    # source) is read where it is written: no land, no build. The engine attaches none of them, so
    # federate calls them MATERIALIZED, and the boot seed asked for a build that could never
    # succeed, retried for ever (REQ-1443, REQ-1934).
    if not owns_replica(src):
        return None
    from provisa.logs.held import reading

    src = reading(src, tbl)  # REQ-2451: the log a source holds is read as a log
    from provisa.federation.role_ttl import never_expires

    if never_expires(tbl, src):
        # REQ-2031: a table that never expires lands once, by the model's own build
        # (replica_converge); nothing probes, polls or re-lands it, so it has no node.
        return None
    try:
        live = federate(src, engine) is not Strategy.MATERIALIZED
    except UnreachableSource:
        return None
    if live and not watched_live(tbl, src):
        return None  # live/scan federates in place — not landed, not a source processor
    # REQ-1865 constraint 2 ("never eagerly, never a background pre-fetch of a key nothing has
    # queried") rules out an ordinary PERIODIC/TTL-triggered whole-table land for a row_materialize
    # table specifically -- the queue-driven scheduler this NodeSpec feeds runs on ITS OWN clock,
    # independent of any query, which is exactly the "eager, unprompted" activity that constraint
    # forbids (the per-query fallback path -- ensure_resident and the replica build it asks for, when NO bound
    # resolves for a given statement -- is a DIFFERENT, query-triggered mechanism and is unaffected
    # by this; both already exclude a row_materialize table from THEIR sweep for the same reason).
    # Confirmed live: bench_placed_edge's queue-driven land held the engine's one DuckDB connection
    # for its whole multi-minute duration, hanging every OTHER concurrent query on any table
    # (single-writer constraint, REQ-989) -- a real violation, not just a missed optimization.
    if getattr(tbl, "row_materialize", False):
        return None
    # A parameterized source (native-filter query/path-param columns) is a function f(args) ->
    # rows with no snapshot — fetched real-time at query time, never landed. Not a source node.
    if any(getattr(c, "native_filter_type", None) is not None for c in tbl.columns):
        return None
    try:
        args = resolve_landing_args(src, tbl, platform=engine.dialect)
    except ValueError:
        return None  # a column's type is not yet resolved — reconcile skips it too
    # The node is the table's registered identity (two sources may both hold ``schema.table``).
    node = source_node(src.id, tbl.schema_name, tbl.table_name)
    # REQ-1912: the replica's address — the same on every engine, and the same address the
    # backend's reconcile converges and a read is rewritten to.
    address = engine_runtime.replica_address(
        source_id=src.id, schema_name=tbl.schema_name, table_name=tbl.table_name
    )
    land_schema, land_table = address.schema, address.table
    from provisa.core.change_signal import PUSH_SOURCE_TYPES

    stype = src.type.value if hasattr(src.type, "value") else str(src.type)
    handle_lands = not (live or stype in PUSH_SOURCE_TYPES)
    if not handle_lands:
        # Read where it lies, or fed by its push listener (kafka, websocket: push_wiring lands each
        # batch and posts it here): nothing lands through this node, which has no whole copy to
        # build -- asking for one was refused, and retried, for ever. A change is posted to the
        # views over it.
        from provisa.events.handlers import make_source_signal

        handle = make_source_signal()
    elif replica_build is not None:
        # REQ-1915: a whole copy of a source table is the data replicator's. The node asks for
        # the build and re-posts the change when the build has completed; no row passes here.
        # REQ-926: a watermark-probed table's too. What its source answers is every row it holds,
        # and the build replaces the edited rows and leaves out the deleted ones; a table that
        # declares a delta is refreshed by it.
        # REQ-1165: a table that declares a preflight check is checked by the build, over the
        # rows it streams, before its swap (federation/replica_preflight).
        handle = replica_build((src.id, tbl.schema_name, tbl.table_name))
    else:
        handle = make_source_land(
            engine_runtime,
            schema=land_schema,
            table=land_table,
            columns=args.columns,
            change_signal=args.change_signal,
            watermark_column=args.watermark_column,
            pk_columns=args.pk_columns,
            fetch=source_fetch(src, tbl),
            probe_type=args.probe_type,  # REQ-982: authoritative landing-shape selector
            # REQ-1915: a land of deltas takes the replica's own lock, as a build does.
            write_lock=(
                (lambda: write_lock((src.id, tbl.schema_name, tbl.table_name)))
                if write_lock is not None
                else None
            ),
        )
    from provisa.events.probes import can_probe

    # The source's own adapter may ask its provider whether the table changed.
    loader_probe = source_probe(src, tbl) if source_probe is not None else None
    factory = (
        table_probe_factory(src, tbl, args, probe_scalar=probe_scalar, loader_probe=loader_probe)
        if is_poll(args.change_signal)
        else None
    )
    # REQ-957/1165: a landed source may also declare a preflight(streams, ctx) CHECK (run after
    # fetch, before land). A source's own fetched rows ARE its single input — the gate runs the
    # hook over ``{node: rows}`` (no engine streaming; the adapter already materialized to land).
    from provisa.federation.role_ttl import declared_cache_ttl
    from provisa.mv.preflight_eval import make_rows_evaluator

    return NodeSpec(
        node=node,
        kind="source",
        change_signal=args.change_signal,
        watermark_column=args.watermark_column,
        handle=handle,
        # REQ-1907: the table's TTL is its own, else its source's. A table that inherits it is
        # polled like one that states it: the timer is what runs a probing table's probe.
        poll_seconds=declared_cache_ttl(tbl, src),
        # Poll sources refresh on their own cadence (register_runtime schedules the injector);
        # push sources are driven by their listener. Boot lands no rows either way (REQ-1632).
        probe_factory=factory,
        probe_type=args.probe_type,
        preprocess=make_rows_evaluator(getattr(tbl, "mv_preprocess", None), node),  # REQ-1165
        # REQ-1632: a node that lands or builds has a replica; a signal node lands nothing.
        replica=handle_lands,
        probe_decides=(
            hasattr(handle, "replica_key")
            and args.change_signal in WATCHED_SIGNALS
            and can_probe(
                args.probe_type,
                watermark_column=args.watermark_column,
                sentinel_path=getattr(src, "sentinel_path", None),
                source_path=_source_path(src),
                file_glob=getattr(tbl, "file_glob", None),
                loader_probe=loader_probe is not None,
            )
        ),
    )


def specs_from_config(
    *,
    sources: list[Any],
    tables: list[Any],
    mvs: list[Any],
    engine: Any,
    engine_runtime: Any,
    source_fetch: Callable[[Any, Any], Any],
    mv_columns: Callable[[Any], list[tuple[str, str]] | None],
    mv_run_query: Callable[[Any], Any],
    probe_scalar: Callable[[Any, Any], Any] | None = None,
    source_probe: Callable[[Any, Any], Probe | None] | None = None,
    subscribers_of: Callable[[str, str], list[str]] | None = None,
    calendar_registry: Any | None = None,
    freshness_of: Callable[[str], Any] | None = None,
    mv_bitemporal_append: Callable[[Any], Callable[[datetime | None], Awaitable[Any]]]
    | None = None,
    replica_build: Callable[[tuple[str, str, str]], Any] | None = None,
    write_lock: Callable[[tuple[str, str, str]], Any] | None = None,
    expected_events_of: Callable[[Any], list[str]] | None = None,
    mv_admit_deltas: Callable[[Any], Callable[[list[dict]], list[dict]]] | None = None,
    mv_refreshed: Callable[[Any], Callable[[tuple[str, dict] | None], Awaitable[None]]]
    | None = None,
    mv_change: Callable[[Any], Any] | None = None,
    mv_started: Callable[[Any], Callable[[], Awaitable[bool]]] | None = None,
    mv_entity: Callable[[Any], Any] | None = None,
) -> list[NodeSpec]:
    """Bind the config to :class:`NodeSpec`s (REQ-941). A MATERIALIZED source table (``federate`` ==
    MATERIALIZED) becomes a source spec — its landing args resolved from config, its ``fetch`` the
    source adapter's loader (injected). An MV becomes an mv spec — its output ``columns`` from a live
    engine introspection and its ``run_query`` the engine's SELECT (both injected, since neither is
    in the model). The engine classifies reachability; untyped tables are skipped (types are filled
    at registration). The three live collaborators are injected so this binder stays pure/testable.

    ``tables`` MUST be the design-time REGISTERED tables (semantic sql names + resolved types), not
    the raw YAML — the replica's name has to match what the schema-currency reconcile created."""
    src_by_id = {s.id: s for s in sources}
    specs: list[NodeSpec] = []

    for tbl in tables:
        src = src_by_id.get(tbl.source_id)
        if src is None:
            continue
        spec = build_source_node_spec(
            tbl,
            src,
            engine=engine,
            engine_runtime=engine_runtime,
            source_fetch=source_fetch,
            probe_scalar=probe_scalar,
            source_probe=source_probe,
            replica_build=replica_build,
            write_lock=write_lock,
        )
        if spec is not None:
            specs.append(spec)

    for mv in mvs:
        cols = mv_columns(mv)
        if not cols:
            continue  # output columns not resolvable yet (live introspection) — bound on a later pass
        node = view_node(mv)
        # REQ-965: the operator's PERSISTENCE outcome + the derived-table PK (REQ-970: declared or
        # GROUP-BY-inferred). require_pk fails loud if persist=upsert / emit=delta lacks a PK.
        from provisa.events.lineage import infer_pk
        from provisa.events.outcomes import require_pk, validate_emit

        persist = getattr(mv, "persist", "replace")
        pk_cols = list(getattr(mv, "primary_key", []) or []) or (
            infer_pk(mv.sql) if getattr(mv, "sql", None) else []
        )
        declared_emit = getattr(mv, "emit", None)
        emit_set = validate_emit(set(declared_emit)) if declared_emit is not None else None
        require_pk(persist, emit_set or set(), pk_cols or None)
        # REQ-969 (MAY): a declared incremental MV applies upstream deltas (feasibility checked in
        # make_mv_incremental — PK + incrementalizable SQL, else an explicit error). Otherwise the
        # REQ-966 recompute-to-current baseline (make_mv_generate).
        if mv_entity is not None and (entity_build := mv_entity(mv)) is not None:
            # REQ-2281 (amended 2026-12-01): an entity view is built by the entity build.
            handle = entity_build
        elif getattr(mv, "bitemporal", None) is not None and mv_bitemporal_append is not None:
            # REQ-1162/1166/1167: an append-only bitemporal MV keeps history — each fire APPENDS a
            # version (stamped by the calendar window.end when periodic). Supersedes the persist axis.
            from provisa.events.handlers import make_mv_bitemporal_generate

            handle = make_mv_bitemporal_generate(mv_bitemporal_append(mv))
        elif (
            getattr(mv, "incremental", False)
            and mv_change is not None
            and (kept_by_change := mv_change(mv)) is not None
        ):
            # REQ-2249: a view kept by its code resolver's @change function is refreshed through it.
            handle = kept_by_change
        elif getattr(mv, "incremental", False):
            from provisa.events.handlers import make_mv_incremental

            handle = make_mv_incremental(
                engine_runtime,
                schema=mv.target_schema,
                table=mv.target_table,
                columns=cols,
                sql=mv.sql,
                run_query=mv_run_query(mv),
                pk_columns=pk_cols,
                persist=persist if persist != "replace" else "upsert",
                admit=mv_admit_deltas(mv) if mv_admit_deltas is not None else None,
            )
        else:
            from provisa.events.handlers import make_mv_generate

            handle = make_mv_generate(
                engine_runtime,
                schema=mv.target_schema,
                table=mv.target_table,
                columns=cols,
                run_query=mv_run_query(mv),
                persist=persist,
                pk_columns=pk_cols or None,
            )
        # An MV's periodic cadence IS its poll job (register_runtime skips a poll node with no
        # probe_factory). Poll-mode MVs (ttl/probe/ttl_probe) recompute-to-current on cadence; the MV's
        # own change detection is the input-token (REQ-881) + output-hash (REQ-981) gate inside the
        # generate handler, so the node probe is always "none" (cadence-only). Without this a poll MV
        # never fires — most visibly a source-less view MV (source_tables=[]) that has no upstream
        # ripple either, so it sits STALE forever despite its TTL.
        mv_probe_factory = (
            _probe_factory("none", query_scalar=None, ref=None, watermark_column=None)
            if is_poll(mv.freshness_mode)
            else None
        )
        # REQ-961/962: a declared calendar makes the MV PERIODIC (calendar-boundary trigger + a
        # freshness contract), mutually exclusive with REQ-963 live debounce. Undeclared expected-
        # events default to every input the view reads, resolved against the model (REQ-939,
        # events.nodes.expected_event_nodes).
        deadline_source, expected, fresh_reader, quiet, max_delay = _resolve_mv_deadline(
            mv, calendar_registry, freshness_of, expected_events_of
        )
        # REQ-957/964/1165: bind the MV's preflight gate. A bad hook raises here (purity gate), and a
        # streaming check on a non-ARROW_STREAM engine ALSO fails loud here — boot rejects it rather
        # than wiring a node that would ripple non-determinism or a runtime capability error. The gate
        # streams the MV's SQL-lineage INPUTS (extract_inputs) per input node; it never materializes
        # the produced output to gate it (REQ-1165).
        from provisa.events.lineage import extract_inputs
        from provisa.mv.preflight_eval import make_streams_evaluator

        preflight_inputs = (
            sorted(extract_inputs(mv.sql, "postgres")) if getattr(mv, "sql", None) else []
        )
        preprocess = make_streams_evaluator(
            engine,
            getattr(mv, "preprocess", None),
            preflight_inputs,
            product_ids=mv.product_ids,
            hold=mv.hold_on_failing_checks,  # REQ-2133
            table_id=mv.table_id,
        )
        specs.append(
            NodeSpec(
                node=node,
                kind="mv",
                change_signal=mv.freshness_mode,
                watermark_column=None,
                handle=handle,
                poll_seconds=mv.refresh_interval,
                probe_factory=mv_probe_factory,
                probe_type="none",
                debounce_quiet=quiet,  # REQ-963 (0 when periodic)
                debounce_max_delay=max_delay,  # REQ-963
                deadline_source=deadline_source,  # REQ-961/962 periodic
                expected_events=expected,  # REQ-961 freshness contract
                freshness_of=fresh_reader,
                emit_outcomes=emit_set,  # REQ-965 (None → default single-shape fan-out)
                subscribers_of=subscribers_of if emit_set is not None else None,
                preprocess=preprocess,  # REQ-957
                on_refreshed=mv_refreshed(mv) if mv_refreshed is not None else None,
                on_started=mv_started(mv) if mv_started is not None else None,
            )
        )

    return specs


def build_processors(
    specs: list[NodeSpec],
    *,
    db: Any,
    dependents_of: Callable[[str], list[str]],
    on_event: Callable[[str, str, dict], None],
) -> list[TableProcessor]:
    """Build one ``TableProcessor`` per spec (Source or MV variant), sharing ``dependents_of`` and
    the control-plane ``db``. The lease name is unique per node."""
    processors: list[TableProcessor] = []
    for spec in specs:
        common = {
            "change_signal": spec.change_signal,
            "watermark_column": spec.watermark_column,
            "dependents_of": dependents_of,
            "db": db,
            "name": f"{spec.kind}:{spec.node}",
            "probe_type": spec.probe_type,
            "debounce_quiet": spec.debounce_quiet,  # REQ-963
            "debounce_max_delay": spec.debounce_max_delay,  # REQ-963
            "deadline_source": spec.deadline_source,  # REQ-961/962 periodic
            "expected_events": spec.expected_events,  # REQ-961 freshness contract
            "freshness_of": spec.freshness_of,  # REQ-961 per-input freshness reader
            "preprocess": spec.preprocess,  # REQ-957 preprocess(rows, ctx) hook
            "on_event": on_event,  # REQ-2054: the triggers on the node's error/quarantine
        }
        if spec.kind == "source":
            processors.append(
                SourceTableProcessor(
                    spec.node,
                    land=spec.handle,
                    probe_factory=spec.probe_factory,
                    probe_decides=spec.probe_decides,
                    **common,
                )
            )
        elif spec.kind == "mv":
            processors.append(
                MVTableProcessor(
                    spec.node,
                    generate=spec.handle,
                    on_refreshed=spec.on_refreshed,
                    on_started=spec.on_started,
                    emit_outcomes=spec.emit_outcomes,  # REQ-965
                    subscribers_of=spec.subscribers_of,  # REQ-965 demand routing
                    **common,
                )
            )
        else:
            raise ValueError(f"unknown node kind {spec.kind!r} for {spec.node!r}")
    return processors


def register_runtime(
    scheduler: Any,
    *,
    db: Any,
    processors: list[TableProcessor],
    specs: list[NodeSpec],
    tick_seconds: int = 5,
    lease_seconds: int = 60,
    seed: bool = True,
    org_id: str,
) -> None:
    """Register the event-loop jobs on the embedded scheduler (APScheduler): one tick (drain all
    processors' pending work), one reaper (reclaim stale leases), and each POLL node's own interval
    job (its injector action at its cadence). Push nodes' listeners are started by the processor
    (``consume_kafka``) — the app wires the consumer; this registers only the scheduled side.

    ``seed`` controls the one-shot boot job (``boot_create``, then drain the DAG). True at boot;
    False on a RE-wire (e.g. after a runtime MV create) so poll jobs get (re)registered without a
    boot job. Re-registration is idempotent (replace_existing throughout).

    REQ-1266: ``org_id`` namespaces every job id (``events:tick:org_<id>`` …) so one org's wiring
    never clobbers another's under ``replace_existing``, and binds the org's ``current_org``
    ContextVar for the duration of each fire so any routed ``state.X`` read inside a processor
    resolves that org's runtime. The deployment's own org is bound like every other: a job fires
    with nothing bound, so a job that bound nothing would be served no org's runtime."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.core.request_context import reset_current_org, set_current_org

    suffix = f":org_{org_id}"

    def _bind():  # REQ-1266: bind this org on the scheduler thread for one fire
        return set_current_org(org_id)

    def _unbind(tok) -> None:
        reset_current_org(tok)

    async def _tick() -> None:
        tok = _bind()
        try:
            await supervisor.tick(db, processors)
        finally:
            _unbind(tok)

    async def _reap() -> None:
        tok = _bind()
        try:
            await supervisor.reap(db, lease_seconds=lease_seconds)
        finally:
            _unbind(tok)

    async def _boot() -> None:
        # REQ-1632: boot copies no rows into a replica. The boot reconcile (reconcile_landed_tables)
        # has already kept each matching replica and created each missing one empty; the poll/push
        # jobs fill and refresh them. Boot seeds only the nodes that hold no replica, then drains.
        tok = _bind()
        try:
            await boot_create(db, specs)
            await supervisor.drain(db, processors)
        finally:
            _unbind(tok)

    if seed:
        # One-shot: run once as soon as the scheduler starts (no trigger = immediate single fire).
        scheduler.add_job(_boot, id=f"events:boot{suffix}", replace_existing=True)
    scheduler.add_job(
        _tick,
        trigger=IntervalTrigger(seconds=tick_seconds),
        id=f"events:tick{suffix}",
        replace_existing=True,
    )
    scheduler.add_job(
        _reap,
        trigger=IntervalTrigger(seconds=lease_seconds),
        id=f"events:reaper{suffix}",
        replace_existing=True,
    )
    by_node = {p.node: p for p in processors}
    for spec in specs:
        if is_push(spec.change_signal):
            continue  # push → listener owned by the processor, not a scheduled job
        if spec.poll_seconds is None or spec.probe_factory is None:
            continue  # a poll node with no cadence/probe is driven only by upstream events
        by_node[spec.node].register_poll_job(
            scheduler,
            seconds=spec.poll_seconds,
            probe_factory=spec.probe_factory,
            org_id=org_id,
        )


async def boot_create(db: Any, specs: list[NodeSpec]) -> int:
    """Boot's part in the source nodes (REQ-941, REQ-1632): no rows are copied into a replica.

    A node that holds a replica (``NodeSpec.replica``) is posted nothing. Its table was checked by
    the boot's schema-currency reconcile (``reconcile_landed_tables``, run before the event loop is
    wired): a replica whose columns match is left as it stands, a missing or drifted one is created
    empty with the table's columns, and the refresh cadence -- its poll job, its push listener, or
    the build the model's convergence requests -- fills it. Never a full reload per boot.

    A node that holds none (a watched live table, a push source) lands nothing through the node: it
    is posted one ``replace`` event, its change to the views over it, so the caller's drain gives
    those views their first build. Returns the number of nodes seeded."""
    seeded = 0
    for spec in specs:
        if spec.kind != "source" or spec.replica:
            continue
        async with db.acquire() as conn:
            event_id = await queue.post_event(
                conn, source_table=spec.node, event_type="replace", payload={"bootstrap": True}
            )
            # A source node is the FIRST dependent of its own change: enqueue the work item for the
            # node itself so its processor claims + lands it (it then re-posts to the MV dependents).
            # Without this the boot event has no claimable work and nothing ever lands.
            await queue.fan_out(conn, event_id, [spec.node])
        seeded += 1
    return seeded
