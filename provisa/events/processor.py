# Copyright (c) 2026 Kenneth Stott
# Canary: 553cc3e6-40d3-4aa8-8c8e-aad19b358143
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Table processors (REQ-941) — the workers that own a node and process its events.

A ``TableProcessor`` owns one node (a data source table or an MV) and has a LIFECYCLE: ``start``
sets up how the node's changes arrive (a push listener for native/debezium/kafka, and/or a scheduled
poll job on the embedded scheduler), then it runs the common claim loop; ``stop`` tears it down. The
common loop — claim the node's pending work (exactly-once, lease), coalesce, ``handle`` it, complete
the set, and re-post the node's OWN change event to its dependents (the self-feeding DAG) — lives in
the base. The variants supply only ``handle``:

- ``SourceTableProcessor`` — land the source's rows into the store (write face).
- ``MVTableProcessor``     — generate the MV (SQL on the engine) and land the result.
"""

from __future__ import annotations

import inspect
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from provisa.core import refresh_gate
from provisa.core.read_refusal import FreshnessUnknown
from provisa.events import injector, queue
from provisa.events.calendars import Window
from provisa.events.deadlines import DeadlineSource, LiveDebounce
from provisa.events.freshness_contract import evaluate_contract
from provisa.events.probes import COMMAND
from provisa.freshness.subject import FreshnessSubject
from provisa.mv.preflight import CONTINUE, Decision, Verdict

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _forced_payload(pending: list[dict]) -> dict | None:
    """REQ-968: the payload of the first FORCED event in the claimed set (``payload.forced``), or
    None when none of the claimed events is a forced regen. Carries ``reason``/``scope`` and, for a
    window regen, ``window_id`` + ``as_of``."""
    for e in pending:
        payload = e.get("payload") or {}
        if payload.get("forced"):
            return payload
    return None


def poll_job_id(node: str, org_id: str) -> str:
    """The scheduler id of ``node``'s poll job in ``org_id``'s event loop (REQ-1266: one org's
    job never clobbers another's)."""
    return f"poll:{node}:org_{org_id}"


class OwnershipLost(Exception):
    """REQ-959: raised inside the commit transaction when the ownership CAS fails — a peer reclaimed
    this node's work (deadline/heartbeat) mid-flight. Aborts the commit so no ripple double-commits;
    the loop treats it as a no-op (the peer now owns the work)."""


class PreprocessError(Exception):
    """REQ-957/REQ-1165: the ABORT preflight verdict (or a hook that ``raise``d) — a FATAL data
    outcome, not an infra crash. The loop catches it, emits an ``error`` event about the node,
    short-circuits the land, and fans the error to dependents (poison propagation). Distinct from
    any other exception, which is a genuine crash that MUST propagate for at-least-once resume
    (REQ-960)."""


class PreflightQuarantine(Exception):
    """REQ-1165: the QUARANTINE preflight verdict — a NON-fatal hold. The loop catches it, emits a
    ``quarantine`` event about the node (recorded, NOT fanned — dependents are not poisoned), records
    the node as not-fresh (a downstream contract sees a hold, not stale-but-fresh), and does NOT
    land. Distinct from ABORT (which poisons the fan-out) and from a clean no-change (which is
    fresh)."""

    def __init__(self, reason: str | None = None) -> None:
        super().__init__(reason or "quarantined")
        self.reason = reason


@dataclass
class NodeContext:
    """REQ-957/REQ-1165: the read-only processing envelope handed to a node's ``preflight(rows, ctx)``
    check.

    Carries what the check may inspect — node identity/kind, the claimed-event summary, the landing
    columns/schema, the forced-refresh flag, and the last-landed content hash — plus the ``warn``
    channel and the verdict constructors (:meth:`ok` / :meth:`abort` / :meth:`quarantine`).
    ``window``/``window_id``/``frontier`` are the REQ-958 windowed-processing peg: the half-open
    ``[start, end)`` and its calendar-addressable id, set at fire from the node's deadline source
    (None for a live/real-time node with no calendar peg). ``produce`` reads as-of ``window[1]``
    (window.end) to stay deterministic/replayable, and the result lands keyed on ``window_id``.
    ``warn`` is the only field mutation; the verdict constructors return a value (they do not mutate);
    every data field is informational."""

    node: str
    kind: str
    claimed: list[dict]
    prior_hash: str | None
    forced: bool = False
    columns: list[tuple[str, str]] | None = None
    window: tuple[datetime, datetime] | None = None
    window_id: str | None = None
    frontier: dict[str, Any] | None = None
    warns: list[str] = field(default_factory=list)
    # REQ-2133: the table ids of a view's nearest physical inputs (REQ-2126) -- what its refresh
    # reads -- for a check that asks dq about them (the built-in Hold on failing checks among them).
    nearest_inputs: tuple[int, ...] = ()

    def warn(self, reasons: str | Iterable[str]) -> None:
        """REQ-957: record advisory reason(s). Non-fatal — the loop emits a single ``warn`` event and
        still lands the rows. Accepts a string or an iterable of strings."""
        if isinstance(reasons, str):
            self.warns.append(reasons)
        else:
            self.warns.extend(reasons)

    # REQ-1165: verdict constructors a preflight check returns. Kept as ctx methods (not free
    # functions) so a purity-gated hook can build a verdict without importing anything.
    def ok(self) -> Verdict:
        """The CONTINUE verdict — the dataset passed; land it unchanged."""
        return CONTINUE

    def abort(self, reason: str | None = None) -> Verdict:
        """The ABORT verdict — a fatal reject; do not land, poison the fan-out."""
        return Verdict(Decision.ABORT, reason)

    def quarantine(self, reason: str | None = None) -> Verdict:
        """The QUARANTINE verdict — a non-fatal hold; do not land, do not poison."""
        return Verdict(Decision.QUARANTINE, reason)


class TableProcessor(ABC):
    """Base: owns a node, its lifecycle, and the common claim→handle→complete→re-post loop.

    ``dependents_of(node) -> list[str]`` is the SQLGlot-derived fan-out target set (lineage). ``name``
    is the lease owner. The queue runs on the control-plane ``Database`` (``db``)."""

    kind = "node"  # REQ-957: node kind surfaced on NodeContext (overridden: source / mv)

    def __init__(
        self,
        node: str,
        *,
        change_signal: str,
        watermark_column: str | None,
        dependents_of: Callable[[str], list[str]],
        db: Any,
        name: str,
        probe_type: str | None = None,
        debounce_quiet: float = 0.0,
        debounce_max_delay: float | None = None,
        deadline_source: DeadlineSource | None = None,
        expected_events: list[str] | None = None,
        freshness_of: Callable[[str], FreshnessSubject | Awaitable[FreshnessSubject]] | None = None,
        preprocess: Callable[..., Any] | None = None,
        emit_outcomes: frozenset[str] | None = None,
        subscribers_of: Callable[[str, str], list[str]] | None = None,
        on_event: Callable[[str, str, dict], None] | None = None,
    ) -> None:
        self.node = node
        # REQ-2054: told of each ``error`` and ``quarantine`` event this node posts, once it is
        # committed, as (node, event, payload) -- what fires the triggers on the node's table.
        self._on_event = on_event
        # REQ-965: the declared downstream EMIT-outcome set (a subset of {replace, append, delta}),
        # independent of the persistence outcome. None → the default single-shape path (post one event,
        # fan to every dependent). When set, the loop resolves the demand-driven emit (declared ∩
        # subscribed) and routes each shape to its shape-matched dependents via ``subscribers_of``.
        if emit_outcomes is not None and subscribers_of is None:
            raise ValueError(
                f"{node}: a declared emit-outcome set requires a subscribers_of(node, shape) router"
            )
        self._emit_outcomes = emit_outcomes
        self._subscribers_of = subscribers_of
        # REQ-957: the one optional user hook preprocess(rows, ctx) -> rows, run after produce and
        # before land. None = identity. Honored by the variant handle, which threads it into the
        # produce→land closure so it runs between the two.
        self._preprocess = preprocess
        self.change_signal = change_signal
        self.watermark_column = watermark_column
        self.probe_type = (
            probe_type  # REQ-982: input-probe method → drives the injected event shape
        )
        self._dependents_of = dependents_of
        self._db = db
        self.name = name
        # The claim's deadline SOURCE (REQ-961/962/963): periodic (calendar boundary + lateness) or
        # live (trailing-edge debounce with mandatory cap) — both feed the SAME REQ-959 claim
        # primitive; only the deadline derivation differs. An explicit ``deadline_source`` wins;
        # otherwise a ``debounce_quiet > 0`` builds the live source (mandatory max_delay cap). None =
        # real-time / event-driven fire.
        if deadline_source is not None:
            self._deadline: DeadlineSource | None = deadline_source
        elif debounce_quiet > 0:
            if debounce_max_delay is None:
                raise ValueError(
                    f"{node}: live debounce (quiet>0) requires a max_delay staleness cap"
                )
            self._deadline = LiveDebounce(quiet=debounce_quiet, max_delay=debounce_max_delay)
        else:
            self._deadline = None
        # REQ-961 freshness contract: the declared expected-events input list (verified fresh-through
        # window.end at fire) + the per-input freshness-state reader. None = no contract (live/event
        # nodes verify nothing). Requires a window (periodic) to be meaningful.
        self._expected_events = expected_events
        self._freshness_of = freshness_of

    # -- lifecycle -------------------------------------------------------------
    async def stop(self) -> None:
        """Tear down the listener / schedule job. Overridden where a resource must be released."""

    # -- ingestion patterns (common; a node uses one by its change_signal) -----
    def register_poll_job(
        self,
        scheduler: Any,
        *,
        seconds: int,
        probe_factory: Callable[[], injector.Probe],
        org_id: str,
    ) -> None:
        """POLL pattern (ttl/probe/ttl_probe): register an interval job on the embedded scheduler
        (APScheduler) that runs the injector action at the node's cadence. ``probe_factory`` yields a
        fresh probe per fire. One job per node, replace-existing (idempotent re-register).

        REQ-1266: ``org_id`` namespaces the job id and binds the org's ``current_org`` ContextVar for
        the fire, so a per-org poll never clobbers another org's job and its injector resolves the
        right runtime -- the deployment's own org included: a job fires with nothing bound.

        REQ-1730 follow-up: every node registered in the same boot/registration pass shares the same
        IntervalTrigger anchor (now), so with no jitter they all fire in lockstep at every multiple of
        the cadence -- an org with many tables on the same cache TTL turns each tick into a thundering
        herd, all serialized through the engine's single connection/lock, stalling a concurrent
        registration's own rebuild for the full herd's real fetch+land work. Jitter desynchronizes
        firings over time without touching cadence semantics; skipped for short (<10s) intervals used
        by fast-poll/CDC-cadence tests that assert near-exact timing."""
        from apscheduler.triggers.interval import IntervalTrigger

        jitter = min(seconds // 5, 30) if seconds >= 10 else None

        from provisa.core.request_context import reset_current_org, set_current_org

        async def _fire() -> None:
            tok = set_current_org(org_id)
            try:
                await self.inject(probe_factory())
            finally:
                reset_current_org(tok)

        scheduler.add_job(
            _fire,
            trigger=IntervalTrigger(seconds=seconds, jitter=jitter),
            id=poll_job_id(self.node, org_id),
            replace_existing=True,
        )

    async def consume_kafka(self, consumer: Any) -> None:
        """KAFKA-PUSH pattern (change_signal=kafka/debezium): drain the push stream — each message IS
        a change, so post this node's ``delta`` event (payload = the message's changed rows) and fan
        out, no probe. Runs until the consumer ends or ``stop`` closes it. ``consumer`` is any async
        iterator of message dicts."""
        async with self._db.acquire() as conn:
            async for message in consumer:
                event_id = await queue.post_event(
                    conn, source_table=self.node, event_type="delta", payload=message
                )
                await queue.fan_out(conn, event_id, self._dependents_of(self.node))

    # -- injector side (this node changed → post) ------------------------------
    async def inject(self, probe: injector.Probe) -> int | None:
        """Poll-job / listener entry: probe for change and, if changed, post this node's event and
        fan out (token-gated). Delegates to the injector action so poll and push share one path."""
        async with self._db.acquire() as conn:
            return await injector.check_node(
                conn,
                node=self.node,
                change_signal=self.change_signal,
                watermark_column=self.watermark_column,
                probe=probe,
                dependents=self._dependents_of(self.node),
                probe_type=self.probe_type,
                on_unchanged=self._on_unchanged(conn),
            )

    def _on_unchanged(self, conn: Any) -> Callable[[], Awaitable[None]] | None:
        """What an unchanged probe tells: nothing, for a node that keeps no copy to verify."""
        return None

    # -- processor side (claim → handle → complete → re-post) ------------------
    async def process_pending(self, conn: Any) -> int | None:
        """:meth:`_process_pending`, unless this process is stopping (``core.refresh_gate``): the
        work then stays pending, unclaimed, for the next one."""
        with refresh_gate.refresh() as admitted:
            return await self._process_pending(conn) if admitted else None

    async def _process_pending(self, conn: Any) -> int | None:
        """Claim this node's pending work (exactly-once via the lease), coalesce, ``handle`` it,
        complete the drained set, and — if the node's table actually changed — re-post the node's OWN
        change event to its dependents (self-feeding DAG). Returns the re-posted event id, or None.

        The content-hash output gate (REQ-981): the prior land's hash is read and passed to ``handle``,
        which returns the new hash alongside its change; a replace whose hash matches prior returns None
        from ``handle`` (unchanged → no land, no ripple). A returned hash is persisted as the new
        baseline before re-posting."""
        now = _now()
        # REQ-959 reassert-on-restart: resume any claim this processor still owns from a prior
        # (crashed) run before taking new work, and refresh its lease so the reaper does not race us.
        # Resumed work is already owned → it is processed regardless of the debounce gate below.
        resumed = await queue.resume_claims(
            conn, dependent_table=self.node, processor_name=self.name
        )
        if resumed:
            await queue.heartbeat(
                conn, dependent_table=self.node, processor_name=self.name, now=now
            )
        elif not await queue.has_forced_pending(conn, dependent_table=self.node):
            # REQ-968: a forced-regen event BYPASSES the defer/existence gates below — claim it
            # immediately (an on-demand replay recomputes regardless of change, quiet, or holiday).
            # Only NON-forced new work is gated.
            # REQ-962 existence gate: a business-day grain on a holiday has NO window → the periodic
            # MV deterministically does not fire and raises no alarm. Applies only to NEW work; a
            # resumed in-flight claim already opened its window.
            if self._deadline is not None and self._deadline.gated(now):
                return None
            # REQ-958/963 window/debounce gate: peek the unclaimed fan-ins WITHOUT claiming; if the
            # deadline (calendar boundary+lateness, or debounce quiet/max_delay) has not passed, defer
            # (leave them unclaimed so more fan-ins coalesce into ONE recompute — fan-in collapse).
            peeked = await queue.peek_pending(conn, dependent_table=self.node)
            if not peeked:
                return None
            if not self._ready(peeked, now):
                return None
        newly = await queue.claim(
            conn,
            dependent_table=self.node,
            processor_name=self.name,
            now=now,
            deadline=self._claim_deadline(now),
        )
        claimed = sorted(set(resumed) | set(newly))
        if not claimed:
            return None
        pending = await queue.get_events(conn, claimed)
        # REQ-957 pre-produce poison short-circuit (a built-in, NOT the hook): a claimed upstream
        # ``error`` event skips produce entirely — this node emits its own error and fans it forward
        # (poison propagation) without landing. Distinct from a preprocess-raised error.
        if any(e["event_type"] == "error" for e in pending):
            upstream = sorted({e["source_table"] for e in pending if e["event_type"] == "error"})
            return await self._emit_error(
                conn, claimed, now, {"poison": True, "upstream": upstream}
            )
        prior = await queue.get_node_state(conn, self.node)
        prior_hash = prior["content_hash"] if prior else None
        # REQ-968: a forced regen skips the output gate and, for a WINDOW scope, pegs the recompute to
        # the addressed period instead of the just-closed window.
        forced_payload = _forced_payload(pending)
        # REQ-958: open the processing window this fire is pegged to (calendar-addressable for a
        # periodic node; None for a live node with no peg). ``produce`` reads as-of window.end and the
        # result lands keyed on window_id.
        window = self._forced_window(forced_payload) if forced_payload else None
        if window is None and self._deadline is not None:
            window = self._deadline.window(now)
        ctx = NodeContext(
            node=self.node,
            kind=self.kind,
            claimed=[
                {"id": e["id"], "event_type": e["event_type"], "source_table": e["source_table"]}
                for e in pending
            ],
            prior_hash=prior_hash,
            forced=forced_payload is not None,
            window=(window.start, window.end) if window is not None else None,
            window_id=window.window_id if window is not None else None,
        )
        # REQ-961: the freshness CONTRACT — a PULL against per-input freshness at fire time (NOT
        # event receipt). A listed input not fresh-through window.end is an outage → warn/hold, no
        # seal, no ripple (never a silent skip). Only meaningful with a window (periodic).
        if window is not None and self._expected_events is not None:
            if await self._contract_outage(conn, window, claimed, now, ctx):
                return None
        # LAND runs inside ``handle`` against the STORE database — outside the control-plane
        # transaction below (different DB, no shared txn) and idempotent on the node key, so a
        # re-run after a crash re-lands harmlessly. (event_type, payload, content_hash|None) | None.
        # REQ-957/REQ-1165: the preflight check runs inside handle (after produce, before land). An
        # ABORT verdict (or a raise) surfaces as PreprocessError → fatal error event + poison; a
        # QUARANTINE verdict surfaces as PreflightQuarantine → non-fatal hold; ctx.warn accumulates
        # advisory reasons on ctx.
        try:
            result = await self.handle(pending, prior_hash=prior_hash, ctx=ctx)
        except PreprocessError as exc:
            return await self._emit_error(conn, claimed, now, {"error": str(exc)})
        except PreflightQuarantine as exc:
            return await self._emit_quarantine(conn, claimed, now, exc.reason)
        except Exception as exc:  # noqa: BLE001 - the fetch's error type is the adapter's own
            # REQ-1662: a produce that raises for any other reason (an adapter whose endpoint
            # refuses the connection, a store that rejects the land) is this node's outage, not
            # the loop's. It is logged with its traceback and recorded exactly as an ABORT is --
            # error event fanned to dependents, ok=False stamp, claim completed -- so the tick
            # goes on to the next node instead of dying here and starving every node after it.
            log.exception("event loop: %s failed to produce", self.node)
            return await self._emit_error(
                conn, claimed, now, {"error": f"{type(exc).__name__}: {exc}"}
            )
        # REQ-960: post + fan_out + complete run AFTER land in ONE control-plane transaction,
        # post-BEFORE-complete. A crash between land and this commit re-claims and re-runs (the
        # land is idempotent), so the downstream ripple is never lost and the claim never orphaned.
        # REQ-959: each complete is an ownership CAS (processor_name = self); a lost CAS raises
        # OwnershipLost → the whole commit rolls back (a peer took over → no double effect).
        try:
            if result is None:
                async with conn.transaction():
                    # Gate hit / preprocess []-no-op (content unchanged / nothing landed): no ripple,
                    # but advisory warns still emit and the claimed events are completed. A clean
                    # no-change refresh IS fresh (REQ-961) — stamp the observed refresh state so a
                    # downstream periodic MV's contract sees this input fresh-through its boundary.
                    if self._refreshes_here():
                        await queue.record_refresh(conn, self.node, at=now, ok=True)
                    await self._emit_warns(conn, ctx, now)
                    await self._complete_all(conn, claimed, now)
                await self._refreshed(None)
                return None
            event_type, payload, new_hash = result
            async with conn.transaction():
                if new_hash is not None:
                    await queue.set_node_state(conn, self.node, content_hash=new_hash)
                # REQ-961: a successful land is fresh-through now — record it for the freshness contract.
                if self._refreshes_here():
                    await queue.record_refresh(conn, self.node, at=now, ok=True)
                my_event = await self._post_and_route(conn, event_type, payload)
                await self._emit_warns(conn, ctx, now)
                await self._complete_all(conn, claimed, now)
            await self._refreshed((event_type, payload))
        except OwnershipLost:
            return None
        return my_event

    def _refreshes_here(self) -> bool:
        """Whether handling this node's events refreshes its table, so that the handling's end is
        the node's refresh (REQ-961). Not so of a node that only asks for a build."""
        return True

    async def _refreshed(self, change: tuple[str, dict] | None) -> None:
        """What a committed refresh of this node tells, after its commit: ``change`` the node's
        event -- its change, or ``("error", payload)`` when it failed -- or None when its content
        was unchanged. Nothing, for a node no read path serves from by its refresh state."""
        return None

    async def post_landed(self, conn: Any, event_type: str, payload: dict) -> int | None:
        """A landing into this node's table that its processor did not run (a push listener's batch,
        a store pipeline's batch): post and route it as the processor posts its own change, and stamp
        the node's refresh (REQ-961), on ``conn`` inside the caller's transaction."""
        eid = await self._post_and_route(conn, event_type, payload)
        await queue.record_refresh(conn, self.node, at=datetime.now(timezone.utc), ok=True)
        return eid

    async def _post_and_route(self, conn: Any, event_type: str, payload: dict) -> int | None:
        """Post this node's change and fan it to the right dependents. Two modes:

        - default single-shape (``emit_outcomes`` None): post ONE ``event_type`` event, fan to EVERY
          dependent (``dependents_of``) — the pre-REQ-965 behavior, unchanged.
        - REQ-965 demand-driven emit set: resolve the shapes actually produced this fire = the
          declared set ∩ the shapes some dependent SUBSCRIBES to (pay-per-consumer), then post each
          produced shape and route it ONLY to its shape-matched dependents. Emit-NONE (no produced
          shape) posts nothing — the MV persisted but tells no one. Returns the last posted event id
          (drives drain propagation), or None when nothing was emitted."""
        if self._emit_outcomes is None:
            eid = await queue.post_event(
                conn, source_table=self.node, event_type=event_type, payload=payload
            )
            await queue.fan_out(conn, eid, self._dependents_of(self.node))
            return eid
        from provisa.events import outcomes

        assert self._subscribers_of is not None  # guaranteed by __init__ when emit_outcomes is set
        subscribed = {
            shape for shape in outcomes.EMIT_OUTCOMES if self._subscribers_of(self.node, shape)
        }
        last: int | None = None
        for shape in outcomes.resolve_emitted(self._emit_outcomes, subscribed):
            eid = await queue.post_event(
                conn, source_table=self.node, event_type=shape, payload=payload
            )
            await queue.fan_out(conn, eid, self._subscribers_of(self.node, shape))
            last = eid
        return last

    async def _emit_error(
        self, conn: Any, claimed: list[int], now: datetime, payload: dict
    ) -> int | None:
        """REQ-957: emit this node's ``error`` event and fan it to dependents (poison propagation),
        then complete the claimed set — all in one REQ-960 CAS-guarded transaction (post-before-
        complete, no land). Returns the error event id (so a drain keeps propagating), or None when a
        peer had reclaimed the work (OwnershipLost)."""
        try:
            async with conn.transaction():
                event_id = await queue.post_event(
                    conn, source_table=self.node, event_type="error", payload=payload
                )
                await queue.fan_out(conn, event_id, self._dependents_of(self.node))
                # REQ-961: a failed produce is NOT fresh — record ok=False so a downstream periodic
                # MV's contract treats this input as an outage, never assuming stale-but-fresh.
                await queue.record_refresh(conn, self.node, at=now, ok=False)
                await self._complete_all(conn, claimed, now)
        except OwnershipLost:
            return None
        if self._on_event is not None:
            self._on_event(self.node, "error", payload)
        await self._refreshed(("error", payload))
        return event_id

    async def _emit_quarantine(
        self, conn: Any, claimed: list[int], now: datetime, reason: str | None
    ) -> int | None:
        """REQ-1165: emit this node's ``quarantine`` event and complete the claimed set — the
        non-fatal HOLD path. Unlike ``error`` it is NOT fanned to dependents (a hold does not poison
        the DAG) and unlike a clean no-change it records the node NOT-fresh, so a downstream periodic
        contract treats this input as held rather than fresh. No land, one REQ-960 CAS-guarded
        transaction (post-before-complete). Returns the event id, or None on OwnershipLost."""
        try:
            async with conn.transaction():
                event_id = await queue.post_event(
                    conn,
                    source_table=self.node,
                    event_type="quarantine",
                    payload={"reason": reason},
                )
                await self._complete_all(conn, claimed, now)
        except OwnershipLost:
            return None
        if self._on_event is not None:
            self._on_event(self.node, "quarantine", {"reason": reason})
        return event_id

    async def _emit_warns(self, conn: Any, ctx: NodeContext, now: datetime) -> None:
        """REQ-957: if the hook called ctx.warn, post ONE advisory ``warn`` event about the node
        (recorded in the event log for a quality MV to read; not fanned — a warn does not poison
        dependents). Runs inside the same commit transaction as the land's ripple. ``now`` is unused
        here but kept for a uniform commit-helper signature."""
        del now
        if ctx.warns:
            await queue.post_event(
                conn, source_table=self.node, event_type="warn", payload={"reasons": ctx.warns}
            )

    def _forced_window(self, forced_payload: dict) -> Window | None:
        """REQ-968: the calendar-addressable window a forced WINDOW-scope regen recomputes. Built from
        the payload's ``as_of`` instant (a deterministic instant inside the period) via the deadline
        source. Fails LOUD when the addressed window does not exist (a live node has no address, or a
        business-day grain on a holiday) or when the built window's id disagrees with the requested
        ``window_id`` — a mismatched address is never silently recomputed as a different period."""
        as_of = forced_payload.get("as_of")
        if as_of is None or self._deadline is None:
            return None  # a source/node-scope forced regen has no window peg
        window = self._deadline.window_for_instant(datetime.fromisoformat(as_of))
        if window is None:
            raise ValueError(
                f"{self.node}: window regen — no calendar window exists for as_of {as_of}"
            )
        requested = forced_payload.get("window_id")
        if requested is not None and window.window_id != requested:
            raise ValueError(
                f"{self.node}: window regen — as_of {as_of} resolves to window "
                f"{window.window_id!r}, not the requested {requested!r}"
            )
        return window

    def _ready(self, peeked: list[dict], now: datetime) -> bool:
        """True when the deadline SOURCE says fire now (deadline passed, or no source → real-time);
        False → defer so more fan-ins coalesce into the SAME recompute (REQ-958 fan-in collapse /
        REQ-961 calendar boundary / REQ-963 debounce)."""
        if self._deadline is None:
            return True
        deadline = self._deadline.deadline(now, peeked)
        return deadline is None or now >= deadline

    def _claim_deadline(self, now: datetime) -> datetime | None:
        """The per-claim fire-by stamped on the claim for the REQ-959 reaper — derived from the
        deadline source (calendar boundary+lateness, or now+max_delay); None with no source."""
        return None if self._deadline is None else self._deadline.claim_deadline(now)

    async def _contract_outage(
        self, conn: Any, window: Window, claimed: list[int], now: datetime, ctx: NodeContext
    ) -> bool:
        """REQ-961: verify the expected-events freshness contract by a PULL against per-input
        freshness at fire time. Every listed input fresh-through window.end → trusted (return False,
        proceed to seal). Any not fresh-through → an OUTAGE: emit a warn (expected-but-absent) and
        HOLD — complete the claim with NO land and NO ripple, never a silent skip (return True)."""
        assert self._expected_events is not None  # guarded by the caller
        if self._freshness_of is None:
            raise ValueError(
                f"{self.node}: an expected-events freshness contract requires a freshness_of reader"
            )
        # Resolve each input's freshness subject up front so ``evaluate_contract`` stays a PURE
        # decision (no I/O). The reader may be sync (a test double) or async (the real DB reader that
        # PULLs per-node refresh state) — await the latter. This read is OUTSIDE the seal transaction.
        states: dict[str, FreshnessSubject] = {}
        for inp in self._expected_events:
            subject = self._freshness_of(inp)
            if inspect.isawaitable(subject):
                subject = await subject
            states[inp] = subject
        result = evaluate_contract(
            self._expected_events, lambda i: states[i], window.end.timestamp()
        )
        if result.trusted:
            return False
        ctx.warn(
            f"outage: inputs not fresh-through {window.window_id}: {', '.join(result.outages)}"
        )
        try:
            async with conn.transaction():
                await self._emit_warns(conn, ctx, now)
                await self._complete_all(conn, claimed, now)
        except OwnershipLost:
            return True
        return True

    async def _complete_all(self, conn: Any, claimed: list[int], now: datetime) -> None:
        """Complete every claimed item under the REQ-959 ownership CAS. A failed CAS on ANY item means
        a peer reclaimed this work → raise OwnershipLost to abort the commit (no partial completion,
        no ripple)."""
        for eid in claimed:
            ok = await queue.complete(
                conn,
                event_id=eid,
                dependent_table=self.node,
                processor_name=self.name,
                now=now,
            )
            if not ok:
                raise OwnershipLost(self.node)

    @abstractmethod
    async def handle(
        self, pending: list[dict], *, prior_hash: str | None, ctx: NodeContext | None = None
    ) -> tuple[str, dict, str | None] | None:
        """Do the node's work from its claimed events (land / generate). Return ``(event_type, payload,
        content_hash)`` when the node's table changed → re-post; None when unchanged. ``content_hash``
        is the digest of the landed replace-shaped content (None for append/CDC deltas, which are new
        by definition). ``prior_hash`` is the last land's digest — a replace matching it returns None
        (the REQ-981 output gate). ``ctx`` is the REQ-957 envelope; when a preprocess hook is set the
        variant threads it into the produce→land closure (raising surfaces as PreprocessError)."""


class SourceTableProcessor(TableProcessor):
    """Lands a data source's rows into the materialization store (the write face)."""

    kind = "source"

    def __init__(
        self,
        *args: Any,
        land: Callable[..., Any] | None = None,
        probe_factory: Callable[[], injector.Probe] | None = None,
        probe_decides: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        # REQ-855: the node's probe, and not its TTL, says when its copy is rebuilt: a change it
        # finds is work for this node, whose handle asks for the build.
        if probe_decides and probe_factory is None:
            raise ValueError(f"{self.node}: a node whose probe decides its builds needs its probe")
        self._probe_factory = probe_factory
        self.probe_decides = probe_decides
        # None is valid for a push-only (kafka/debezium) source that drains via consume_kafka and
        # never reaches handle; a poll/land source supplies the write-face callable.
        self._land = land  # async (pending, *, prior_hash) -> (event_type, payload, hash) | None

    def _built_apart(self) -> bool:
        """Whether this node's copy is built by the data replicator (handlers make_source_build):
        the build, and not this node's handling, refreshes it and sets its probe baseline."""
        return getattr(self._land, "replica_key", None) is not None

    def _refreshes_here(self) -> bool:
        return not self._built_apart()  # the build stamps it (replica_builds.run_build)

    @property
    def has_probe(self) -> bool:
        """Whether this node's copy is one its probe is asked about: polled, and built apart."""
        return self._probe_factory is not None and self._built_apart()

    async def source_token(self) -> str | None:
        """What this node's probe answers now; None when it has none, or none to give. A probe
        that fails gives no token (REQ-982: the source cannot produce one this call, which asks
        for a refresh rather than trusting the copy), and is logged with its cause."""
        if self._probe_factory is None:
            return None
        try:
            return await self._answer(self._probe_factory())
        except FreshnessUnknown:
            # REQ-858: the copy about to be built is kept with no token, so the command's next
            # answer is a change; its failure is recorded where it was asked.
            return None

    async def _answer(self, probe: injector.Probe) -> str | None:
        try:
            return await probe()
        except FreshnessUnknown:
            raise  # REQ-858: not a probe with no token, which would ask for a refresh
        except Exception as failed:  # noqa: BLE001 - REQ-982: the error type is the transport's own
            log.warning("probe of %s failed, so it gives no token: %s", self.node, failed)
            return None

    async def inject(self, probe: injector.Probe) -> int | None:
        """The poll job's tick. Where the probe decides (REQ-855), a change it finds -- or no token
        to say there is none -- is fanned to THIS node, which asks for its build; the views over
        the table follow from the completed build. Fanned to the views instead, no build was ever
        asked for, and the views were rebuilt from the old copy. Any other node tells its
        dependents: its own copy, if it has one, is on the TTL clock. A command that could not say
        (REQ-858) is neither a change nor its absence: nothing is posted, and the copy is not
        taken as verified."""
        try:
            token = await (self._answer(probe) if self.probe_decides else probe())
        except FreshnessUnknown:
            return None  # its error is kept for the table's page (freshness_command)

        async def answer() -> str | None:
            return token

        async with self._db.acquire() as conn:
            return await injector.check_node(
                conn,
                node=self.node,
                change_signal=self.change_signal,
                watermark_column=self.watermark_column,
                probe=answer,
                dependents=([self.node] if self.probe_decides else self._dependents_of(self.node)),
                probe_type=self.probe_type,
                on_unchanged=self._on_unchanged(conn),
                keeps_token=not self._built_apart(),
            )

    def _on_unchanged(self, conn: Any) -> Callable[[], Awaitable[None]] | None:
        # REQ-855: a source whose copy is a replica has it stamped verified (handlers
        # make_source_build's ``verified``); a land that keeps no replica record has nothing to.
        verified = getattr(self._land, "verified", None)
        if verified is None or self.probe_type != COMMAND:
            return verified

        async def verified_when_asked() -> None:
            # REQ-858: the answer may be one given earlier, within the command's minimum interval.
            from provisa.federation.freshness_command import asked_at

            await verified(await asked_at(conn, self.node))

        return verified_when_asked

    async def handle(
        self, pending: list[dict], *, prior_hash: str | None, ctx: NodeContext | None = None
    ) -> tuple[str, dict, str | None] | None:
        """Coalesce the claimed events, land the source's rows via the write face, and report the
        landing shape as this node's change event (append/delta/replace) with the content hash — or
        None if nothing landed or (replace) the content matched ``prior_hash`` (REQ-981 gate). When a
        preprocess hook is set it is threaded into the land closure (REQ-957: after fetch, before
        land)."""
        assert self._land is not None, "SourceTableProcessor.handle requires a land callable"
        forced = ctx.forced if ctx is not None else False  # REQ-968: bypass the output gate
        if self._preprocess is None:
            return await self._land(pending, prior_hash=prior_hash, forced=forced)
        return await self._land(
            pending, prior_hash=prior_hash, ctx=ctx, preprocess=self._preprocess, forced=forced
        )


class MVTableProcessor(TableProcessor):
    """Generates an MV by running its SQL on the engine and landing the result."""

    kind = "mv"

    def __init__(
        self,
        *args: Any,
        generate: Callable[..., Any],
        on_refreshed: Callable[[tuple[str, dict] | None], Awaitable[None]] | None = None,
        on_started: Callable[[], Awaitable[bool]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._generate = (
            generate  # async (pending, *, prior_hash) -> (event_type, payload, hash) | None
        )
        # What the read path serves this view by: its refresh recorded where a read asks whether
        # the view is fresh (the MV registry), wired by the app. None where nothing reads that.
        self._on_refreshed = on_refreshed
        # Told each time the view is about to be built, before its definition is read: it answers
        # whether the rows held are of another definition, so are rebuilt whole and never kept --
        # never gated on the hash of another definition's rows, nor upserted or appended to.
        self._on_started = on_started

    async def _refreshed(self, change: tuple[str, dict] | None) -> None:
        if self._on_refreshed is not None:
            await self._on_refreshed(change)

    async def inject(self, probe: injector.Probe) -> int | None:
        """A view's own cadence (its poll job): a request to recompute THE VIEW. The tick is fanned
        to the view itself, which claims it, recomputes, and re-posts its own change to its
        dependents. Fanned to its dependents instead, a view that no input signals — every input
        read in place, so no source node ripples into it — was never built on its schedule."""
        async with self._db.acquire() as conn:
            return await injector.check_node(
                conn,
                node=self.node,
                change_signal=self.change_signal,
                watermark_column=self.watermark_column,
                probe=probe,
                dependents=[self.node],
                probe_type=self.probe_type,
            )

    async def handle(
        self, pending: list[dict], *, prior_hash: str | None, ctx: NodeContext | None = None
    ) -> tuple[str, dict, str | None] | None:
        """Generate the MV (engine runs its SQL) and land the result; report the resulting change as
        this node's event (replace) with the content hash — or None if the recomputed output matched
        ``prior_hash`` (REQ-981 gate: an unchanged MV does not ripple its dependents). When a
        preprocess hook is set it is threaded into the generate closure (REQ-957: after the MV SQL,
        before land)."""
        forced = ctx.forced if ctx is not None else False  # REQ-968: bypass the output gate
        # A view told when it starts is told, each time, whether to build whole.
        told: dict[str, bool] = {}
        if self._on_started is not None:
            whole = await self._on_started()
            told["whole"] = whole
            forced = forced or whole
        # Always thread ctx so a generate that needs the window peg (REQ-1166/1167: a periodic
        # bitemporal seal stamps by ctx.window.end) sees it; make_mv_generate ignores it when no
        # preprocess hook is set, so this is backward-compatible.
        if self._preprocess is None:
            return await self._generate(
                pending, prior_hash=prior_hash, ctx=ctx, forced=forced, **told
            )
        return await self._generate(
            pending,
            prior_hash=prior_hash,
            ctx=ctx,
            preprocess=self._preprocess,
            forced=forced,
            **told,
        )
