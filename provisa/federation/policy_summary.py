# Copyright (c) 2026 Kenneth Stott
# Canary: 9a3c1f70-6b28-4e51-8d04-2c7b0d4f1e69
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Plain-English refresh-policy summary, derived per (source, table, engine) (REQ-1143).

The effective serving/refresh behaviour of a table is a decision tree over reachability (per
ENGINE), replicate, load_protected, off-peak window, cadence, and probe. No steward can
read the raw config and know the outcome. This module derives a one-line human summary — and
misconfiguration warnings — from the SAME resolution the planner uses: ``federate(source, engine)``
(strategy.py) for reachability and ``resolve_refresh_policy`` (scheduled_refresh.py) for the gates.

It is computed per (source, engine) because reachability is engine-specific: the same source may be
VIRTUAL on one engine and UnreachableSource on another (REQ-826). The summary therefore may read
differently across engines; the caller passes the engine in context.

Pure: no I/O. The server renders the ``PolicySummary`` (text + optional warning + a machine
``serving`` tag) onto the table-detail payload so the UI never re-derives the tree (REQ-1143).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from provisa.federation.scheduled_refresh import OffPeakWindow, resolve_refresh_policy
from provisa.federation.strategy import Strategy, federate

if TYPE_CHECKING:
    from provisa.core.models import Source, Table
    from provisa.federation.engine import FederationEngine


class Serving(str, Enum):  # REQ-1143 — machine tag for UI styling
    LIVE = "live"  # reached directly, always fresh
    SCHEDULED = "scheduled"  # load-protected snapshot, scheduler-refreshed, zero query-path load
    CACHE = "cache"  # REQ-826 served from its replica, refreshed on staleness
    FROZEN = "frozen"  # loaded once, never refreshed (unreachable + no refresh policy)


@dataclass(frozen=True)
class PolicySummary:  # REQ-1143
    """A one-line effective-policy summary for a (source, table, engine). ``text`` is the headline;
    ``warning`` is a non-None misconfiguration note; ``serving`` is the machine tag."""

    text: str
    serving: Serving
    warning: str | None = None


@dataclass(frozen=True)
class HotView:  # REQ-826
    """What Hot replication comes to for one table in this deployment, for the summary to state:
    the settings in force, whether promotion is decided here at all, and where the table stands."""

    default_threshold: int  # replication.hot_threshold
    interval: int  # replication.hot_interval, seconds
    max_rows: int  # replication.hot_max_rows
    # False: the counts are per process (embedded Redis) and several workers serve requests, so
    # no count is the table's and nothing is promoted (replica_hot.promotion_runs).
    runs: bool = True
    promoted: bool = False  # it passed its threshold
    serving: bool = False  # ...and its replica exists: reads come from it
    # Why it is not replicated however busy: replica_hot.HOT_TIER / NOT_WHOLE / NO_CLOCK /
    # TOO_LARGE / INEXACT.
    skipped: str | None = None
    # Its columns whose type the engine cannot hold exactly, and those of them that are numerics
    # with no declared size, which a copy holds as doubles (values_cte) -- or, for one whose size
    # registration measured from its values (``measured``), with that size.
    inexact: tuple[str, ...] = ()
    unsized: tuple[str, ...] = ()
    measured: tuple[str, ...] = ()
    # Its rows are given to the engine with every statement (an API table's): it has no read that
    # computes at the source.
    inlined: bool = False


def _fmt_half(threshold: int) -> str:
    return str(threshold // 2) if threshold % 2 == 0 else f"{threshold / 2:g}"


def _named(columns: tuple[str, ...]) -> str:
    return columns[0] if len(columns) == 1 else f"{', '.join(columns[:-1])} and {columns[-1]}"


def _unsized_reason(hot: HotView) -> str:
    """Why a table with a numeric of no declared size is read live however busy it is, and what
    lets it be copied (REQ-826)."""
    if hot.inlined:  # what its filters and totals come to is said after it, live or not
        return f"It is not copied when busy: the engine cannot hold {_named(hot.inexact)} exactly."
    one = len(hot.unsized) == 1
    said = (
        f"It is not copied when busy: {_named(hot.unsized)} "
        f"{'is a numeric' if one else 'are numerics'} with no declared size, which the engine "
        "cannot hold exactly, so a filter or a total could answer differently from a copy. "
    )
    if hot.measured:
        said += (
            f"The registered size of {_named(hot.measured)} was measured from the values in the "
            "table, not declared. "
        )
    others = tuple(c for c in hot.inexact if c not in hot.unsized)
    if others:
        return f"{said}It cannot hold {_named(others)} exactly either."
    return (
        f"{said}Giving {'it' if one else 'each'} a precision and scale that fit every value it "
        "can hold lets the table be copied."
    )


def _describe_live_under_threshold(
    threshold: int, hot: HotView, *, explicit: bool
) -> PolicySummary:
    """A table read live that is replicated once busy (Default, or Hot-N when ``explicit``)."""
    from provisa.federation.replica_hot import HOT_TIER, INEXACT, NO_CLOCK, NOT_WHOLE, TOO_LARGE

    per = f"{threshold} governed statements per {_fmt_cadence(hot.interval)}"
    reason: str | None = None
    if not hot.runs:
        reason = (
            "Hot promotion needs shared Redis when more than one worker serves requests; this "
            "table stays live."
        )
    elif hot.unsized and hot.skipped in (INEXACT, HOT_TIER):
        # The hot tier's rows are not read in place of such a table's either (REQ-2171).
        reason = _unsized_reason(hot)
    elif hot.skipped == HOT_TIER:
        reason = (
            "It is not replicated when busy: the hot tier keeps it in Redis, and a table lives "
            "in one tier."
        )
    elif hot.skipped == NOT_WHOLE:
        reason = (
            "It is not replicated when busy: it is read by its parameters or row by row, so it "
            "has no whole copy to build."
        )
    elif hot.skipped == NO_CLOCK:
        reason = (
            "It is not replicated when busy: its change signal is TTL-based and neither it nor "
            "its source declares a Cache TTL, so a replica would have no refresh clock."
        )
    elif hot.skipped == INEXACT:
        reason = (
            "It is not replicated when busy: the engine cannot hold its values exactly (a numeric "
            "over 38 digits, money, an interval, an array, or a float that is NaN or infinite), "
            "and its source answers them exactly."
        )
    elif hot.skipped == TOO_LARGE:
        reason = (
            f"It is not replicated when busy: it holds more than {hot.max_rows} rows "
            "(replication.hot_max_rows)."
        )
    if reason is not None:
        # A Hot-N the operator chose that cannot take effect is a setting with no effect: flagged.
        return PolicySummary(
            f"Live — read directly from the source. {reason}",
            Serving.LIVE,
            warning=reason if explicit else None,
        )
    if hot.promoted:
        return PolicySummary(
            f"Live — it passed {per} and its replica is being built; reads stay live until the "
            "replica exists.",
            Serving.LIVE,
        )
    return PolicySummary(
        f"Live — read directly from the source. Replicated once it passes {per} (best effort), "
        f"and back to live below {_fmt_half(threshold)}.",
        Serving.LIVE,
    )


def _fmt_window(w: OffPeakWindow) -> str:
    def hhmm(m: int) -> str:
        return f"{m // 60:02d}:{m % 60:02d}"

    return f"{hhmm(w.start_minute)}–{hhmm(w.end_minute)} {w.tz}"


def _fmt_cadence(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _live_reachable(source: Source, engine: FederationEngine) -> bool:
    """Whether ``engine`` can serve ``source`` LIVE (VIRTUAL/SCAN) — reachability is engine-specific.

    Resolves the strategy WITHOUT the replicate setting (the question is capability, not policy).
    An UnreachableSource means the engine has no connector at all for this source type."""
    from provisa.federation.engine import UnreachableSource

    try:
        strat = federate(source, engine, replicated=False)
    except UnreachableSource:
        return False
    return strat in (Strategy.VIRTUAL, Strategy.SCAN)


def _describe_scheduled(policy) -> str:
    """The prose for an armed load-protected scheduled snapshot (REQ-1141 gates)."""
    clauses: list[str] = []
    if policy.window is not None:
        clauses.append(f"during {_fmt_window(policy.window)}")
    if policy.cadence is not None:
        clauses.append(f"at most every {_fmt_cadence(policy.cadence)}")
    if policy.probe_capable:
        clauses.append("only when the source has changed")
    when = ", ".join(clauses) if clauses else "on schedule"
    return f"Scheduled snapshot — refreshed {when}; queries never touch the source."


def describe_refresh_policy(
    source: Source,
    table: Table,
    engine: FederationEngine,
    default_ttl: int = 300,
    *,
    hot: HotView,
) -> PolicySummary:
    """Derive the plain-English refresh-policy summary for one (source, table, engine) (REQ-1143).

    Mirrors the planner's decision tree exactly; every branch below is the effective outcome, not a
    restatement of the raw knobs: the table's resolved ``replicate`` (REQ-826, ``core.replicate``)
    and load protection, and what THIS engine can read in place. Only Always (0) and load
    protection guarantee the replica; Never (-1) and the Hot values are best effort, and the text
    says what they come to on this engine.

    ``default_ttl`` is the global response-cache TTL (``state.response_cache_default_ttl``). It is the
    read-through refresh cadence a table gets when it sets no explicit ``cache_ttl`` — the SAME chain
    the Effective-TTL column resolves (table → source → global). ``hot``: the Hot replication
    settings in force and where this table stands (promoted, served from its replica, skipped).

    A table whose copy holds a numeric with no declared size says so (REQ-826) -- one read from a
    replica, and an API table, whose rows are given to the engine: what a query computes over that
    column is approximate."""
    summary = _describe_policy(source, table, engine, default_ttl, hot)
    if not hot.unsized or (summary.serving is Serving.LIVE and not hot.inlined):
        return summary
    return replace(summary, text=f"{summary.text} {_approximate(hot, summary.serving)}")


def _approximate(hot: HotView, serving: Serving) -> str:
    """What filters and totals come to where a copy holds the table's numerics of no declared
    size: as doubles, or rounded to the size registration measured (REQ-826)."""
    said: list[str] = []
    doubles = tuple(c for c in hot.unsized if c not in hot.measured)
    if doubles:
        one = len(doubles) == 1
        holder = "engine is given" if serving is Serving.LIVE else "replica holds"
        said.append(
            f"Filters and totals over {_named(doubles)} are approximate: "
            f"{'it is a numeric' if one else 'they are numerics'} with no declared size, which "
            f"the {holder} as {'a double' if one else 'doubles'}."
        )
    if hot.measured:
        one = len(hot.measured) == 1
        said.append(
            f"Filters and totals over {_named(hot.measured)} are approximate: "
            f"{'its size was' if one else 'their sizes were'} measured from "
            f"{'its' if one else 'their'} values, not declared, and the replica rounds a later "
            "value with more decimals."
        )
    return " ".join(said)


def _describe_policy(
    source: Source, table: Table, engine: FederationEngine, default_ttl: int, hot: HotView
) -> PolicySummary:
    """:func:`describe_refresh_policy` without what the table's columns add to it."""
    from provisa.core.replicate import NEVER, floor_of, resolved_replicate
    from provisa.federation.replica_hot import threshold_of

    policy = resolve_refresh_policy(source, table)

    # 0. Never expires (REQ-2031): landed once, read only from the replica, the source not asked
    # again.
    from provisa.core.cache_ttl import NEVER_EXPIRES

    if policy.cadence == NEVER_EXPIRES:
        return PolicySummary(
            "Never expires — landed once; reads come from the replica and the source is not "
            "asked again.",
            Serving.FROZEN,
        )

    live = _live_reachable(source, engine)

    # The effective read-through TTL: explicit cache_ttl (table→source, == policy.cadence) else the
    # global default. <= 0 means caching is disabled (never re-fetched from the cache path).
    eff_ttl = policy.cadence if policy.cadence is not None else default_ttl

    # 1. Load-protected + armed → scheduler-only refresh, zero query-path load.
    if policy.load_protected and policy.armed:
        return PolicySummary(_describe_scheduled(policy), Serving.SCHEDULED)

    replicate = resolved_replicate(source, table)

    # 2. The operator's setting puts reads on the replica: Always, load protection, or a table
    # past its threshold. The source is not read by a query on any engine.
    threshold = threshold_of(source, table, hot.default_threshold)
    if floor_of(replicate, policy.load_protected, promoted=hot.serving) is not None:
        # Replicated because it is busy: say what put it there and what takes it back.
        busy = (
            f" It passed {threshold} governed statements per {_fmt_cadence(hot.interval)}; it "
            f"returns to live below {_fmt_half(threshold)}."
            if threshold is not None
            else ""
        )
        if policy.cadence is not None:
            return PolicySummary(
                "Replicated — reads come from the replica, refreshed on access when older than "
                f"{_fmt_cadence(policy.cadence)}.{busy}",
                Serving.CACHE,
            )
        return PolicySummary(
            "Replicated — reads come from the replica. It is built once and refreshed only "
            f"when the source reports a change or the scheduler runs.{busy}",
            Serving.CACHE,
        )

    # 3. Live on this engine: Never, Hot-N below its threshold, or Default.
    if live:
        if replicate == NEVER:
            return PolicySummary(
                "Live — read directly from the source; never replicated.", Serving.LIVE
            )
        if threshold is None:
            raise AssertionError(
                f"table {table.table_name!r}: read live with replicate={replicate!r} and no "
                "threshold — Always and load protection are replicated, Never is handled above"
            )
        return _describe_live_under_threshold(threshold, hot, explicit=replicate is not None)

    # 4. This engine cannot read the source in place: the replica is the only way to reach it,
    # whatever the setting. Never is best effort, and here it cannot be met.
    if replicate == NEVER:
        when = (
            f"re-fetched on access when older than {_fmt_cadence(eff_ttl)}"
            if eff_ttl > 0
            else "loaded on first access and never re-fetched (caching disabled)"
        )
        return PolicySummary(
            "Replicated — this engine cannot read the source in place, so Never cannot apply "
            f"here (it is best effort): reads come from the replica, {when}.",
            Serving.CACHE if eff_ttl > 0 else Serving.FROZEN,
        )
    if eff_ttl > 0:
        return PolicySummary(
            f"Cached — re-fetched on access when older than {_fmt_cadence(eff_ttl)}.",
            Serving.CACHE,
        )
    return PolicySummary(
        "Snapshot — loaded on first access, never re-fetched (caching disabled).",
        Serving.FROZEN,
    )
