# Copyright (c) 2026 Kenneth Stott
# Canary: c186cb8f-4366-4eab-a930-c880aeb6cf09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Concrete ``handle`` bodies for the table-processor variants (REQ-941).

A processor's ``handle`` turns its claimed events into the node's work and reports the node's own
change (event_type, payload) so the base loop can re-post it. These factories build those callables
against the real collaborators — the engine's write face (``EngineRuntime.land_source_table`` /
``persist_mv_table``) plus an injected row source (a source loader, or the engine running the MV's
SQL) — so the variants stay thin and the wiring is testable end-to-end.

- ``make_source_land`` → ``SourceTableProcessor.land``: fetch the source's rows and replace its copy
  with them via the write face; the node's event is what its probe saw (append / replace).
- ``make_mv_generate`` → ``MVTableProcessor.generate``: the engine runs the MV's SQL, the result is
  landed via the write face (an MV is a full ``replace`` unless it is incrementally maintained).

The engine's OWN write face is always the one writer for a fire's rows — never a bare-DSN
``store_writer`` call here, since a native engine may hold the store's own connection (DuckDB's
single-writer-per-file constraint, REQ-989) and the write must go through it, not a second one; the
seam (``EngineRuntime.land_source_table`` / ``reconcile_mv_table`` / ``persist_mv_table``) dispatches
to ``store_writer`` itself for every other engine. The engine only reads otherwise (for an MV, it
computes the SELECT). A very large MV is the separate MPP-native materialization path.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from contextlib import asynccontextmanager
from typing import Any

from provisa.core.change_signal import APPEND, REPLACE
from provisa.events.land_lock import land_lock
from provisa.events.content_hash import content_hash
from provisa.events.probes import WATERMARK, probe_shape
from provisa.events.processor import NodeContext, PreflightQuarantine, PreprocessError

_SHAPE_TO_EVENT = {APPEND: "append"}  # replace is the fallback below; delta is the push/CDC path


async def _apply_preflight(
    preflight: Callable[..., Any] | None,
    rows: list[dict],
    ctx: NodeContext | None,
    columns: list[tuple[str, str]],
) -> None:
    """REQ-1165: run the node's ``preflight(streams, ctx)`` CHECK between produce and land.

    ``preflight`` is a BOUND evaluator ``(rows, ctx) -> Verdict | None`` (built at wiring, see
    :mod:`provisa.mv.preflight_eval`): an MV evaluator STREAMS the SQL-lineage inputs per node and
    ignores ``rows``; a source evaluator runs the hook over its own fetched ``rows``. None = no check.

    A preflight is a GATE, not a transform: it returns a verdict and the caller lands the ORIGINAL
    rows unchanged. Verdict handling:

    - CONTINUE (or None) → return (any reason becomes an advisory ``ctx.warn``).
    - ABORT (or a hook ``raise``) → :class:`PreprocessError` → the loop emits an ``error`` event +
      poisons the fan-out (the REQ-957 fatal-reject path, now a verdict).
    - QUARANTINE → :class:`PreflightQuarantine` → the loop emits a non-fatal ``quarantine`` hold.
    """
    if preflight is None:
        return
    if ctx is not None:
        ctx.columns = columns  # enrich the envelope with the landing schema the closure knows
    try:
        verdict = await preflight(rows, ctx)
    except (PreprocessError, PreflightQuarantine):
        raise
    except Exception as exc:  # noqa: BLE001 — REQ-957: a user-hook raise is a fatal DATA outcome
        # (error event + poison fan-out), not an infra crash. Fail loud INTO the event vocabulary
        # via PreprocessError; the loop distinguishes it from a genuine crash (which must propagate).
        raise PreprocessError(str(exc)) from exc
    if verdict is None:
        return  # a no-op check (evaluator returned no verdict) → continue
    if verdict.is_abort:
        raise PreprocessError(verdict.reason or "preflight abort")
    if verdict.is_quarantine:
        raise PreflightQuarantine(verdict.reason)
    if verdict.reason and ctx is not None:
        ctx.warn(verdict.reason)  # CONTINUE with a note → advisory warn, still lands


@asynccontextmanager
async def _held(write_lock: Callable[[], Any] | None) -> AsyncIterator[None]:
    """``write_lock()`` held for the block; nothing for a caller that has no replica lock to
    take (a land outside a wired event loop: a test of the handle alone)."""
    if write_lock is None:
        yield
        return
    async with write_lock():
        yield


def make_source_signal() -> Callable[..., Awaitable[tuple[str, dict, str | None]]]:
    """Build the handle of a table read where it lies, whose declared probe watches it for its
    views: it lands nothing -- the table is read live -- and reports the change its claimed events
    carry, so the views over it are recomputed. Its events come from its probe (a token that
    moved) or the boot seed (the views' first build)."""

    async def signal(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: Any | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
    ) -> tuple[str, dict, str | None]:
        del prior_hash, ctx, preprocess, forced  # nothing is landed, so nothing is gated or checked
        return "replace", {"signals": len(pending), "landed": None}, None

    return signal


def make_source_land(
    engine: Any,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    change_signal: str,
    watermark_column: str | None,
    pk_columns: list[str] | None,
    fetch: Callable[[list[dict]], Awaitable[list[dict]]],
    probe_type: str = "none",
    write_lock: Callable[[], Any] | None = None,
) -> Callable[..., Awaitable[tuple[str, dict, str | None] | None]]:
    """Build ``SourceTableProcessor.land``: from the claimed events, ``fetch`` the source's current
    rows -- every row it holds, never a part -- and replace its copy with them through the write
    face. REQ-926: that is so of a watermark-probed table too: appended, an edited row would stand
    beside its old copy and a deleted one would stay. A source that answers no rows lands nothing:
    an outage is never read as every row deleted. REQ-982: the event posted is the AUTHORITATIVE
    ``probe_shape(probe_type)`` (watermark → append, hash/count/none → replace), superseding the old
    ``watermark_column``-presence heuristic. Returns (event_type, payload, content_hash) so the base
    re-posts the node's change + persists the hash, or None when nothing landed or (replace) the
    content matches ``prior_hash`` (REQ-981 output gate)."""
    shape = probe_shape(probe_type)
    # REQ-982: watermark is the cursor probe → it requires the cursor column. Fail loud at build
    # time.
    if probe_type == WATERMARK and watermark_column is None:
        raise ValueError(f"probe_type=watermark on {schema}.{table} requires a watermark_column")

    async def land(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: NodeContext | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        rows = await fetch(pending)
        if not rows:
            return None  # no delta to land → no downstream ripple
        # REQ-1165: preflight CHECK after produce, before land. Gates the land (ABORT/QUARANTINE
        # raise); on CONTINUE the ORIGINAL rows land unchanged (a check never transforms).
        await _apply_preflight(preprocess, rows, ctx, columns)
        # REQ-981 output gate: a replace whose content is byte-identical to the prior land neither
        # lands nor ripples. A watermark probe already saw the source change → no content hash. REQ-968:
        # a forced regen BYPASSES the gate — it re-lands and ripples regardless of an unchanged hash.
        digest: str | None = None
        if shape == REPLACE:
            digest = content_hash(rows, pk_columns)
            if not forced and digest == prior_hash:
                return None
        # REQ-1661: never two lands on one replica in this process; REQ-1915: and never a land
        # under a build of it in any process (``write_lock``: the replica's own lock).
        async with land_lock(f"{schema}.{table}"), _held(write_lock):
            loc = await engine.land_source_table(
                schema=schema,
                table=table,
                columns=columns,
                rows=rows,
                change_signal=change_signal,
                # REQ-926: ``rows`` is the whole table, so it is replaced whole. A watermark
                # handed on would have an embedded store append them.
                watermark_column=None,
                pk_columns=pk_columns,
                shape=REPLACE,
            )
        return _SHAPE_TO_EVENT.get(shape, "replace"), {"rows": len(rows), "landed": loc}, digest

    return land


def make_source_build(
    *,
    db: Any,
    key: tuple[str, str, str],
    store_of: Callable[[], str],
    kick: Callable[[], None],
) -> Callable[..., Awaitable[tuple[str, dict, str | None] | None]]:
    """Build ``SourceTableProcessor.land`` for a source table whose replica is a whole copy
    (REQ-1915): the node neither fetches nor writes. The data replicator builds the replica —
    in any process that does background work — and this node's part is the two ends:

    - an event that says the table may have changed (a poll or probe, the boot seed, a forced
      regen) asks for a build in the state store and ripples nothing;
    - the event the build runner posts when a build that CHANGED the replica completes
      (``payload.built``) is this node's own change: it is re-posted to the dependents, with
      the build's content hash as the node's output hash (REQ-981: a build whose content is
      unchanged posts nothing, so nothing ripples).

    ``key`` is the replica's key; ``store_of`` identifies the store this engine reads;
    ``kick`` starts this process's build pass now."""
    from provisa.federation import replica_state

    async def ask_for_the_probe(conn: Any, record: Any) -> None:
        """Ask for the build the node's own probe wants (REQ-855). The probe asks again at its
        next tick for as long as the copy is not built from what the source holds, so it joins a
        build that runs: asked for again, a table whose build outlasts the tick was built without
        end. And it does not cut short the wait of a build that failed, which the runner tries
        again itself."""
        if record is not None and record.build_state == replica_state.BUILDING:
            return
        await replica_state.request_build(
            conn, key, replica_state.REASON_REFRESH, retry=replica_state.retry_policy()
        )
        kick()

    async def land(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: NodeContext | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        del ctx, preprocess
        built = any((event.get("payload") or {}).get("built") for event in pending)
        probed = ["token" in (event.get("payload") or {}) for event in pending]
        async with db.acquire() as conn:
            record = await replica_state.read(conn, key)
            if built and record is not None and record.exists_in(store_of()):
                if probed[-1] and not forced:
                    # The probe found a change after that build completed (the events are in the
                    # order they were posted): the build's change is told, and the next asked for.
                    await ask_for_the_probe(conn, record)
                if (
                    not forced
                    and record.content_hash is not None
                    and record.content_hash == prior_hash
                ):
                    return None
                return (
                    "replace",
                    {"rows": record.rows_copied, "built": ".".join(key)},
                    record.content_hash,
                )
            if forced:
                await replica_state.request_build(conn, key, replica_state.REASON_OPERATOR)
            elif all(probed):
                await ask_for_the_probe(conn, record)
                return None
            else:
                await replica_state.request_build(conn, key, replica_state.REASON_REFRESH)
        kick()
        return None

    async def verified() -> None:
        """REQ-855: the node's probe found the source unchanged; the replica is current as of
        now, and a reader's tolerance of its age is measured from now."""
        async with db.acquire() as conn:
            await replica_state.record_verified(conn, key, now=datetime.now(UTC))

    land.replica_key = key  # type: ignore[attr-defined]
    land.verified = verified  # type: ignore[attr-defined]
    return land


def _landing_of(
    engine: Any,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None,
) -> Callable[[list[dict], str, bool], Awaitable[str]]:
    """``land(rows, persist, whole)``: a view's rows applied to its stored table under ``persist``,
    or, ``whole``, in place of those it holds of another definition -- which, on a store that keeps
    versions, begins the view's history anew (REQ-844). Where they landed."""
    from provisa.mv.warehouse_travel import begin_history, versioned_store

    async def persist_into(name: str, rows: list[dict], persist: str) -> str:
        return await engine.persist_mv_table(
            schema=schema,
            table=name,
            columns=columns,
            rows=rows,
            persist=persist,
            pk_columns=pk_columns,
        )

    async def land(rows: list[dict], persist: str, whole: bool) -> str:
        if not whole:
            return await persist_into(table, rows, persist)
        if versioned_store(engine) is None:
            return await persist_into(table, rows, "replace")
        await begin_history(
            engine,
            schema=schema,
            table=table,
            columns=columns,
            pk_columns=pk_columns,
            fill=lambda beside: persist_into(beside, rows, "replace"),
        )
        return f"{schema}.{table}"

    return land


def make_mv_generate(
    engine: Any,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    run_query: Callable[[], Awaitable[list[dict]]],
    persist: str = "replace",
    pk_columns: list[str] | None = None,
) -> Callable[..., Awaitable[tuple[str, dict, str | None] | None]]:
    """Build ``MVTableProcessor.generate``: the engine runs the MV's SQL (``run_query``) and the
    result is applied to the MV's OWN store table under the declared PERSISTENCE outcome (REQ-965:
    ``persist`` ∈ replace / append / upsert, via ``store_writer.persist_land``). The engine computes;
    the write face writes. Persistence is INDEPENDENT of the downstream emit set — this returns the
    primary ``replace`` change + content_hash for the base loop to gate (REQ-981) and, when an emit
    set is declared, re-shape into the per-consumer emit (REQ-965). Returns None when the recomputed
    output matches ``prior_hash`` (REQ-981 gate). ``persist`` is validated in ``persist_land``; an
    invalid outcome, or ``upsert`` without a PK, raises (never a silent replace)."""
    from provisa.events.outcomes import validate_persist

    validate_persist(persist)

    land = _landing_of(engine, schema=schema, table=table, columns=columns, pk_columns=pk_columns)

    async def generate(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: NodeContext | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
        whole: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        del pending  # an MV refresh recomputes to current state; the claimed events are the trigger
        rows = await run_query()
        # REQ-1165: preflight CHECK after the MV SQL, before land. Gates the land (ABORT/QUARANTINE
        # raise); CONTINUE lands the recomputed rows unchanged. An empty recompute still lands an
        # empty replace (a legitimately-emptied MV clears its table) — the check never mutates rows.
        await _apply_preflight(preprocess, rows, ctx, columns)
        digest = content_hash(rows, pk_columns)  # PK-keyed hash when the derived table has identity
        # REQ-968: a forced regen recomputes + re-lands regardless of an unchanged hash (gate bypass).
        # Rows held of another definition (``whole``) are never compared, kept or added to.
        if not forced and not whole and digest == prior_hash:
            return None  # recomputed output identical → no land, no downstream ripple
        loc = await land(rows, persist, whole)
        return "replace", {"rows": len(rows), "landed": loc}, digest

    return generate


def make_mv_bitemporal_generate(
    append: Callable[[datetime | None], Awaitable[Any]],
) -> Callable[..., Awaitable[tuple[str, dict, str | None] | None]]:
    """Build a bitemporal ``MVTableProcessor.generate`` (REQ-1162/1166/1167). Each fire APPENDS a new
    version to the MV's append log via ``append(system_ts)``. When the fire carries a calendar window
    (a periodic snapshot, REQ-961/962) the append is stamped by ``window.end`` — DETERMINISTIC and
    addressable as-of that window; a live bitemporal MV stamps wall-clock (``system_ts=None``).

    An append is always a NEW version, so this never hits the REQ-981 output gate (content_hash None)
    — it re-posts a ``replace`` so dependents ripple. The read path reconstructs current/as-of state
    from the log (REQ-1163), so a downstream consumer sees the freshly-sealed version."""

    async def generate(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: Any | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
        whole: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        # append recomputes to current; trigger is the cue. Rows of another definition are
        # rebuilt whole by ``append`` itself, which asks the region's record (app_wiring).
        del pending, prior_hash, preprocess, forced, whole
        window = getattr(ctx, "window", None) if ctx is not None else None
        window_id = getattr(ctx, "window_id", None) if ctx is not None else None
        # REQ-1166/1167: a periodic snapshot seals at window.end (deterministic); a live MV → wall-clock.
        system_ts = window[1] if window is not None else None
        await append(system_ts)
        return "replace", {"window_id": window_id, "sealed": True}, None

    return generate


def _collect_delta_rows(pending: list[dict]) -> list[dict]:
    """REQ-969: the changed rows carried by the claimed delta/append events (``payload.delta`` — the
    demand-driven delta emission of REQ-965). Empty when no upstream carried a delta (e.g. a full
    ``replace`` input, or a probe token event) — the caller then documents a full recompute."""
    out: list[dict] = []
    for e in pending:
        if e["event_type"] in ("delta", "append"):
            rows = (e.get("payload") or {}).get("delta")
            if isinstance(rows, list):
                out.extend(rows)
    return out


def make_mv_incremental(
    engine: Any,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    sql: str,
    run_query: Callable[[], Awaitable[list[dict]]],
    pk_columns: list[str],
    persist: str = "upsert",
    admit: Callable[[list[dict]], list[dict]] | None = None,
) -> Callable[..., Awaitable[tuple[str, dict, str | None] | None]]:
    """REQ-969 (MAY): build an INCREMENTALLY-MAINTAINED ``MVTableProcessor.generate``. When an input
    arrives as a delta/append carrying its changed rows, apply ONLY those rows to the MV's prior
    landed state (``persist`` = upsert/append via ``apply_persistence``/``apply_cdc``) and emit the
    resulting delta — NO full SELECT. The cost axis that makes emit=delta (REQ-965) worth declaring.

    Feasibility is OPERATOR-DECLARED and checked at BUILD time (REQ-964: no silent downgrade): a PK is
    required for row identity, and the SQL must admit a safe incremental form (``is_incrementalizable``
    — a single-input bare-column projection). A declared-but-infeasible incremental MV is an EXPLICIT
    ERROR here, never a silent fall-back to full recompute (that would hide cost / emit a wrong delta).

    Per fire, when NO upstream delta is available (a full ``replace`` input, or a forced regen), the
    closure DOCUMENTS a full recompute (run the SELECT, re-land, emit the full set as a delta) — an
    explicit, commented fallback on the INPUT shape, distinct from the infeasible-declaration error."""
    from provisa.events.lineage import is_incrementalizable
    from provisa.events.outcomes import validate_persist

    validate_persist(persist)
    if not pk_columns:
        raise ValueError(
            "Incremental maintenance requires a primary key for row identity — "
            "refusing a silent full-recompute downgrade"
        )
    if not is_incrementalizable(sql):
        raise ValueError(
            f"{schema}.{table} declares incremental but its SQL has no safe incremental "
            f"form (join/aggregate/filter/computed projection need delta-rule derivation, deferred) "
            f"— an infeasible incremental declaration is an explicit error, not a full recompute"
        )

    land = _landing_of(engine, schema=schema, table=table, columns=columns, pk_columns=pk_columns)

    async def generate(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: NodeContext | None = None,
        preprocess: Callable[..., Any] | None = None,
        forced: bool = False,
        whole: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        del ctx, preprocess
        # Rows held of another definition (``whole``) take no delta: the view is rebuilt whole.
        delta_rows = [] if whole else _collect_delta_rows(pending)
        if delta_rows and not forced and admit is not None:
            # REQ-1921/1922: a delta is what a full build would have read of its input, so it is
            # held to the same governance — the rows the region's administrator may keep. A delta
            # none of whose rows it may keep changes nothing here: it is not a reason to recompute.
            delta_rows = admit(delta_rows)
            if not delta_rows:
                return None
        if delta_rows and not forced:
            loc = await land(delta_rows, persist, False)
            # emit the applied delta; delta rows are new-by-definition → no content hash (REQ-965).
            return "delta", {"rows": len(delta_rows), "delta": delta_rows, "landed": loc}, None
        # DOCUMENTED full recompute (REQ-969): no upstream delta to apply → run the whole SELECT and
        # re-land. Explicit and gated (REQ-981), never a silent wrong delta.
        rows = await run_query()
        digest = content_hash(rows, pk_columns)
        if not forced and not whole and digest == prior_hash:
            return None
        loc = await land(rows, persist, whole)
        return "delta", {"rows": len(rows), "delta": rows, "landed": loc}, digest

    return generate
