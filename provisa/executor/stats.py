# Copyright (c) 2026 Kenneth Stott
# Canary: 4ecf03ff-c6d5-4527-8556-a887a9647739
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Per-request query stats accumulator (opt-in via X-Provisa-Stats header), and the request's
time in its phases (REQ-2441), measured for every GraphQL request over HTTP."""

from __future__ import annotations

import time as _time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field as _field

from provisa.core.domain_policy import without_key_marks


@dataclass
class FieldStat:
    field: str
    source: str  # source_id, or "cache"
    strategy: (
        str  # "direct:postgresql", "federated:sqlite", "api:openapi", "api:dataloader", "cache"
    )
    elapsed_ms: float
    rows: int
    cache_hit: bool = False
    physical_sql: str | None = None  # final the engine SQL sent to federation engine


@dataclass
class QueryStats:
    # REQ-1517: whether the pipeline terminal records this request's entries from the governed plan,
    # and the label it records them under. A surface that already records its own entries (the
    # GraphQL field executors, the Cypher router) leaves this off, so one statement never produces
    # two rows; the raw-SQL surfaces turn it on and record nothing themselves.
    plan_entries: bool = False
    statement_label: str = "sql"
    entries: list[FieldStat] = _field(default_factory=list)
    mermaid: str | None = None
    wall_ms: float | None = None  # true end-to-end wall-clock set by caller
    _t0: float = _field(default_factory=_time.perf_counter)

    def record(
        self,
        *,
        field: str,
        source: str,
        strategy: str,
        elapsed_ms: float,
        rows: int,
        cache_hit: bool = False,
        physical_sql: str | None = None,
    ) -> None:
        self.entries.append(
            FieldStat(
                field=field,
                source=source,
                strategy=strategy,
                elapsed_ms=elapsed_ms,
                rows=rows,
                cache_hit=cache_hit,
                # REQ-039: no internal name leaves in a request's statistics.
                physical_sql=None if physical_sql is None else without_key_marks(physical_sql),
            )
        )

    def to_dict(self) -> dict:
        if self.wall_ms is not None:
            total = self.wall_ms
        else:
            total = (_time.perf_counter() - self._t0) * 1000
        result: dict = {
            "total_elapsed_ms": round(total, 1),
            "sources": [
                {
                    "field": e.field,
                    "source": e.source,
                    "strategy": e.strategy,
                    "elapsed_ms": round(e.elapsed_ms, 1),
                    "rows": e.rows,
                    **({"cache_hit": True} if e.cache_hit else {}),
                    **({"physical_sql": e.physical_sql} if e.physical_sql else {}),
                }
                for e in self.entries
            ],
        }
        if self.mermaid:
            result["mermaid"] = self.mermaid
        return result


_ctx: ContextVar[QueryStats | None] = ContextVar("query_stats", default=None)


def begin(*, plan_entries: bool = False, statement_label: str = "sql") -> QueryStats:
    s = QueryStats(plan_entries=plan_entries, statement_label=statement_label)
    _ctx.set(s)
    return s


def current() -> QueryStats | None:
    return _ctx.get()


def record(**kwargs) -> None:
    s = _ctx.get()
    if s is not None:
        s.record(**kwargs)


#: A request's phases, in the order its answer names them (REQ-2441): prep (parse, compile or
#: plan lookup, governance), query (execution at the source or engine, the answer's rows written),
#: audit (the request's audit record) and stats (collecting the query stats).
PHASES = ("prep", "query", "audit", "stats")


class PhaseClock:
    """Where a GraphQL request's time goes, phase by phase (REQ-2441).

    Every moment of the request until its handler has its answer is prep unless a phase is
    entered (:meth:`phase`); one phase entered inside another takes its time from the outer one.
    Once the handler has its answer (:meth:`answered`), only time inside an entered phase counts:
    the rest is the answer being sent, which is the client's round trip, not the server's."""

    def __init__(self) -> None:
        self._spent: dict[str, float] = dict.fromkeys(PHASES, 0.0)
        self._open: list[str | None] = ["prep"]
        self._mark = _time.perf_counter()

    def _credit(self) -> None:
        now = _time.perf_counter()
        current = self._open[-1]
        if current is not None:
            self._spent[current] += now - self._mark
        self._mark = now

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Time the block as ``name``."""
        if name not in PHASES:
            raise ValueError(f"no phase {name!r}: {PHASES}")
        self._credit()
        self._open.append(name)
        try:
            yield
        finally:
            self._credit()
            self._open.pop()

    def answered(self) -> None:
        """The handler has its answer: what is not inside a phase from here on is not counted."""
        self._credit()
        self._open[0] = None

    def to_dict(self) -> dict[str, float]:
        """Each phase's milliseconds, as the answer's ``extensions.timings`` carries them."""
        self._credit()
        return {f"{name}_ms": round(self._spent[name] * 1000, 3) for name in PHASES}


_phases: ContextVar[PhaseClock | None] = ContextVar("query_phases", default=None)


def begin_phases() -> PhaseClock:
    """Start timing the request's phases (REQ-2441), from now."""
    clock = PhaseClock()
    _phases.set(clock)
    return clock


def current_phases() -> PhaseClock | None:
    return _phases.get()


@contextmanager
def phase(name: str) -> Iterator[None]:
    """Time the block as phase ``name`` of the GraphQL request it serves. Outside one there is
    nothing to time: REQ-2441 measures the GraphQL requests over HTTP, and the readers and writers
    timed here serve other surfaces too."""
    clock = _phases.get()
    if clock is None:
        yield
        return
    with clock.phase(name):
        yield
