# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3f9c25-1d6e-4b80-9e4c-2f8b5d17a6c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The query path's residency prep (REQ-1661, REQ-1915): a table a query reads from a
whole-table replica has that replica built and fresh before the read.

Replicas are built by the build runner (``replica_builds``), which every node that does
background work runs; a build is requested when the model declares a replica. This module is
the read's backstop for the query that arrives before a build has finished or after a replica
has gone stale for its reader: before the execute terminal runs a plan, each table the
statement reads from a replica is checked against its record in the state store
(``replica_state``) and, when stale, its build is requested and the read waits on the record.
A read never copies a table itself.

Stale means: the table has no completed build, its last build failed, or its replica has
outrun THE READER's effective TTL on that table, max(cache_ttl, role_ttl(role)) (REQ-1907) —
each table against its own TTL, so readers with a larger tolerance serve the existing replica
and never ask for a build. A source with ``freshness_gate`` set is judged by its own predicate
(REQ-860). A ``load_protected`` table is built on a read only when it has never been built
(REQ-1141: the runner is its sole refresher).

Concurrent stale reads of one table share one build: the request is one conditional write in
the state store, and every reader waits on the same record. The wait is an await inside the
request's own coroutine, bounded by the request's deadline (``ReplicaBuilding``), or by the
table's own limit while nothing of it has landed (``read_wait``, REQ-2224).

A build that fails is recorded on the replica and fails the query with the build's own cause;
the query never reads what the failed build left (REQ-1661, amended 2026-09-30). A read does
not ask again until the build's retry wait (``replica_state.RetryPolicy``) has passed.

Only a table whose reads are guaranteed fresh (``freshness_gate``, its own value else its source's)
waits for a refresh of a replica it already holds (REQ-860,
amended 2026-11-09). Without the guarantee the reader is answered from the current copy, and the
refresh it asked for runs in the background.
"""

# Requirements: REQ-1661, REQ-860, REQ-855, REQ-1141, REQ-1907, REQ-1915, REQ-2224

from __future__ import annotations

import asyncio
import functools
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from provisa.core.models import SourceType
from provisa.federation.execution_auth import system_auth
from provisa.federation.model_answers import answers_in_force, model_answers, served_from_replica
from provisa.security.source_errors import source_errors

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.federation.replica_state import ReplicaKey, RetryPolicy


log = logging.getLogger(__name__)


def _node(table: Any) -> str:
    """The event-graph node of a registered table (``provisa.events.nodes.source_node``) — the key
    its freshness state is held under."""
    from provisa.events.nodes import source_node

    return source_node(table.source_id, table.schema_name, table.table_name)


def _row_cache_ttls(table: Any, source: Any, reader_role: str | None) -> tuple[int, int]:
    """(effective TTL for this reader, reap horizon) for a row_materialize table (REQ-1865,
    REQ-1907). Freshness is judged per reader against each row's landed-at stamp; the stamped
    ``_row_expires_at`` is only the reaper's horizon -- the longest TTL any reader accepts -- so a
    cold-row sweep never deletes a row a long-TTL class still serves."""
    from provisa.federation.role_ttl import declared_cache_ttl, effective_ttl, max_accepted_ttl

    if declared_cache_ttl(table, source) is None:
        raise ValueError(
            f"row-materialize table {table.table_name!r}: no resolved cache_ttl at fetch time "
            "(registration should have rejected this)"
        )
    return effective_ttl(table, source, reader_role), max_accepted_ttl(table, source)


# Change signals whose rows the event loop's own change path lands as they change (REQ-929): the
# CDC consumer for a pushed change, the poll node for a probe. For such a table that change path IS
# its freshness check, and the replica it keeps is current as of the last observed change.
_PUSH_SIGNALS = frozenset({"native", "debezium", "kafka"})
_PROBE_SIGNALS = frozenset({"probe", "ttl_probe"})
# REQ-1149: a triggered table is re-pulled when its trigger fires, and fresh until then -- the
# same as a probed one, whose verdict the trigger stands in for (core.change_signal: ``signal``
# is "a change-detector (a probe verdict)"). It may declare no cache_ttl (role_ttl.floor_ttl).
_TRIGGER_SIGNALS = frozenset({"signal"})


def change_signal_of(table: Any, source: Any) -> str:
    """The table's change signal, inheriting its source's (REQ-929)."""
    return table.change_signal if table.change_signal is not None else source.change_signal


def replica_rule(source: Any, table: Any, reader_role: str | None) -> Any:
    """How ``reader_role``'s tolerance of age applies to ``table``'s replica, as the replica facts
    judge a read of it (``provisa._encoders.freshness.Rule``, REQ-2404): exactly the verdict
    :func:`is_stale_of` gives a copy that is in this engine's store, fits the model and was last
    built without failing. A ``freshness_gate`` source is judged by its own predicate, which is
    Python's (REQ-860); a table kept current by its change path, or that never expires
    (REQ-2031), is fresh at any age; any other is fresh until the reader's effective TTL
    (REQ-1907)."""
    from provisa._encoders.freshness import Rule
    from provisa.federation.role_ttl import effective_ttl, never_expires
    from provisa.freshness.source_gate import reads_gated

    if reads_gated(source, table):
        return Rule.python()
    if never_expires(table, source) or change_signal_of(table, source) in (
        _PUSH_SIGNALS | _PROBE_SIGNALS | _TRIGGER_SIGNALS
    ):
        return Rule.standing()
    return Rule.timed(float(effective_ttl(table, source, reader_role)))


def freshness_verdict(
    source: Any, table: Any, stamp: float | None, ok: bool, now: float
) -> bool | None:
    """The table's freshness check (REQ-1907, amended 2026-09-30): True = fresh, False = not
    fresh, None = the table has no freshness check (it replicates on its TTL alone).

    A ``freshness_gate`` source is judged by its own read-time predicate (REQ-860). A table whose
    change signal is pushed, probed or triggered (REQ-1149) is kept current by its change path
    (the CDC consumer, the poll node, the trigger), so its replica is fresh as of the last observed
    change: role_ttl
    limits only read-triggered refreshes and never holds back that feed. A ``ttl`` table has no
    check beyond its cache_ttl (None: the TTL alone decides). A ``ttl`` / ``ttl_probe`` table with
    no table or source cache_ttl is a configuration error and raises."""
    from provisa.federation.role_ttl import require_landing_ttl

    require_landing_ttl(table, source)
    from provisa.freshness.source_gate import gate_source, reads_gated, source_subject

    if reads_gated(source, table):
        return gate_source(source, source_subject(stamp, ok=ok), now, table).is_fresh
    if change_signal_of(table, source) in _PUSH_SIGNALS | _PROBE_SIGNALS | _TRIGGER_SIGNALS:
        return True
    return None


def is_stale_of(
    sources: list[Any],
    tables_by_source: dict[str, list[Any]],
    states: dict[str, dict | None],
    now: float,
    *,
    reader_role: str | None,
    fresh_of: Any = None,
) -> Any:
    """The staleness oracle the residency plan consults (REQ-1661, REQ-1907). A source needs a
    land when any table of it the query reads:

    - was never landed, or its last land failed (always), or
    - has a replica older than the reader's effective TTL on THAT table,
      max(cache_ttl, role_ttl(role)), AND its freshness check (``fresh_of``) does not report it
      fresh. A table with no freshness check (``fresh_of`` returns None) lands on the TTL alone.

    Both halves are a gate: a reader whose TTL has not passed never lands, whatever changed
    upstream; a replica the freshness check reports fresh is never re-landed on the clock.
    ``fresh_of`` defaults to :func:`freshness_verdict`.

    Raises ValueError when a table it would judge has change_signal ttl / ttl_probe and no table or
    source cache_ttl (REQ-1907, amended 2026-09-30): such a table has no refresh clock."""
    from provisa.federation.role_ttl import effective_ttl, never_expires, require_landing_ttl

    by_id = {s.id: s for s in sources}
    for s in sources:
        for t in tables_by_source.get(s.id, []):
            require_landing_ttl(t, s)
    check = fresh_of if fresh_of is not None else freshness_verdict

    def _table_stale(source: Any, table: Any) -> bool:
        state = states.get(_node(table))
        at = state.get("last_refresh_at") if state else None
        ok = bool(state.get("last_refresh_ok", True)) if state else True
        if at is None or not ok:
            return True
        if never_expires(table, source):
            return False  # REQ-2031: landed once, never stale after
        if now - float(at) <= float(effective_ttl(table, source, reader_role)):
            return False
        return check(source, table, float(at), ok, now) is not True

    def is_stale(source_id: str) -> bool:
        tables = tables_by_source.get(source_id, [])
        if not tables:
            return True  # a source with no registered table has nothing resident
        return any(_table_stale(by_id[source_id], t) for t in tables)

    return is_stale


def _load_protected(source: Any, tables: list[Any]) -> bool:
    """Whether this source's read is load-protected: the source's own value, or any of the tables
    the statement reads turning it on (a table value of None inherits the source's, REQ-1141)."""
    from provisa.core.replicate import resolved_load_protected

    return bool(source.load_protected) or any(resolved_load_protected(source, t) for t in tables)


def _replicated(state: Any, tables: list[Any]) -> bool:
    """Whether the operator's settings put any of the tables the statement reads on its replica
    (REQ-826): judged per table, from the floored tables published with the replica routes
    (``replica_routing.table_floor``), the same answer routing gives for the statement."""
    floored = state.replica_routes.floored
    return any(t.id in floored for t in tables)


@dataclass(frozen=True)
class JudgedReplica:
    """What a read of one replica asks the replica facts (``freshness.Table.judge``, REQ-2404):
    ``facts`` the org environment's table, ``rule`` how its reader's tolerance of age applies
    (:func:`replica_rule`), ``protected`` whether the read is load-protected (REQ-1141), and
    ``store`` the identity of the store the engine reads."""

    facts: Any  # freshness.Table
    key: ReplicaKey
    rule: Any  # freshness.Rule
    protected: bool
    store: str


@dataclass(frozen=True)
class Residency:
    """What :func:`ensure_resident` did for one statement.

    ``built``: the (source_id, table_name) pairs it waited for a build of. ``replicas_read``:
    every replica the statement reads — found fresh or waited for — with the completion time
    (UTC) of the build its read is answered from; a table read live is not in it. The audit
    record's data age (REQ-1915) is read from it."""

    built: list[tuple[str, str]] = field(default_factory=list)
    replicas_read: dict[ReplicaKey, datetime] = field(default_factory=dict)
    #: REQ-1920: the stored views read from the copy another region keeps, by name, each with the
    #: completion time (UTC) of the build read.
    views_read: dict[str, datetime] = field(default_factory=dict)
    #: REQ-1922: the region whose data answers the statement when it reads only what that one
    #: other region keeps, in place there; None when this node's region answers it.
    answered_in: str | None = None
    #: REQ-2224: the tables this statement reads as empty, because nothing of them has landed.
    no_rows: NoRows | None = None
    #: REQ-2404: how the replica facts judge this read, one for each replica read, when they alone
    #: decide the next one like it: a read kept for the compiled adapter is judged so on each
    #: request. None when more decides it: a replica kept in another region, a source gated on
    #: freshness, a table read live while its replica is built, or one read as empty.
    by_facts: tuple[JudgedReplica, ...] | None = ()
    #: REQ-860 (amended 2026-12-14): the replicas read from their last completed copy because
    #: the build that was to refresh them failed, each with the time its copy is current as of.
    #: The answer says so in a statement warning, and its audit record that it is past freshness.
    past_freshness: dict[ReplicaKey, datetime] = field(default_factory=dict)


#: The statement warning of a read answered from a copy whose refresh failed (REQ-860, REQ-1350).
OLD_COPY_CODE = "statement.old_copy_served"

#: REQ-860 (amended 2026-12-14): "Row-by-row keyed fetches, live API and RSS fetches and a union
#: with an unreachable remote keep refusing (REQ-1661)". The source types among those whose
#: whole copy a read lands: a feed that fails is never answered from what it gave before.
_FETCH_FAILURE_REFUSES = frozenset({SourceType.rss.value})


def refuses_after_failure(source: Any) -> bool:
    """Whether a read of ``source`` past a refresh that failed is refused, never answered from the
    copy before it."""
    return source.type.value in _FETCH_FAILURE_REFUSES


def old_copy_warning(key: ReplicaKey, current_as_of: datetime) -> Any:
    """What an answer read from ``key``'s last completed copy, after the build that was to
    refresh it failed, says about itself (REQ-860, amended 2026-12-14): the table and the time
    the copy is current as of. Never the build's own error: that is the operator's, on the
    replica's record and in the build log."""
    return _old_copy_warning(key, current_as_of.astimezone(UTC).isoformat())


def old_copy_warning_around(key: ReplicaKey) -> list[str]:
    """The same warning as an answer's ``extensions.warnings`` holds it, cut where it says the time
    (UTC, ISO 8601): the compiled adapter writes there the time the facts say (REQ-2404)."""
    from provisa.api.json_response import dumps

    # No identifier holds a NUL, so the time's places are the only ones.
    return dumps(_old_copy_warning(key, "\0").as_dict()).decode().split("\\u0000")


def _old_copy_warning(key: ReplicaKey, as_of: str) -> Any:
    from provisa.core.statement_warnings import ServerWarning

    table = ".".join(key)
    return ServerWarning(
        code=OLD_COPY_CODE,
        params={"table": table, "current_as_of": as_of},
        message=(
            f"{table} was read from its copy current as of {as_of}: the refresh of that copy "
            "failed, and it is being retried."
        ),
    )


@dataclass(frozen=True)
class NoRows:
    """The replicas a statement reads as empty (REQ-2224): each replica's name, with the columns
    (name, type) its landing will give it, and the dialect of the statement that names them."""

    dialect: str
    columns: dict[str, list[tuple[str, str]]]


def read_as_empty(tree: exp.Expr, no_rows: NoRows) -> exp.Expr:
    """The physical statement ``tree`` with each replica of ``no_rows`` read as a relation of its
    columns and no rows, changed in place and answered: the statement stays the statement, so its
    joins, aggregates and result columns are the engine's answer over an empty table, on every
    surface."""
    import sqlglot.expressions as exp

    from provisa.compiler.join_groups import put_in_place

    for node in list(tree.find_all(exp.Table)):
        columns = no_rows.columns.get(node.name)
        if columns is None:
            continue
        empty = exp.select(
            *(
                exp.alias_(
                    exp.cast(exp.null(), exp.DataType.build(type_, no_rows.dialect, udt=True)),
                    name,
                    quoted=True,
                )
                for name, type_ in columns
            )
        ).where(exp.false())
        put_in_place(node, empty.subquery(exp.to_identifier(node.alias_or_name, quoted=True)))
    return tree


def put_on_plan(plan: Any, residency: Residency) -> None:
    """Put what ``residency`` says the statement was answered from on ``plan``, where its audit
    record reads it: the replicas and views read (its data age) and the region whose data
    answered it. A statement that reads a table with nothing landed (REQ-2224) is run reading it as
    empty, and its answer is not kept: the next read after the landing has rows to find."""
    plan.replicas_read = residency.replicas_read
    plan.views_read = residency.views_read
    plan.answered_in = residency.answered_in
    plan.replicas_by_facts = residency.by_facts
    plan.replicas_past_freshness = residency.past_freshness
    if residency.past_freshness:
        # REQ-860 (amended 2026-12-14): on the plan's own warnings, which every surface answering
        # from the plan reads, and the request's where one is open. A warned answer is never kept
        # in the response cache, so none outlives the refresh that recovers the copy.
        from provisa.core.statement_warnings import tell

        for key, as_of in sorted(residency.past_freshness.items()):
            tell(old_copy_warning(key, as_of), plan.warnings)
    if residency.no_rows is not None:
        _answer_empty(plan, residency.no_rows)


def _answer_empty(plan: Any, no_rows: NoRows) -> None:
    """``plan``'s statement, run reading what ``no_rows`` names as empty (REQ-2224)."""
    # REQ-913: the plan's physical tree is the one its statement is written from at execute
    # time; it is kept with the governed statement, so it is read as empty on a copy.
    from provisa.transpiler.transpile import written

    tree = read_as_empty(plan.physical_tree.copy(), no_rows)
    text = written(tree.copy(), no_rows.dialect)
    if plan.engine_explain is not None:
        from provisa.executor.explain import wrap_explain

        text = wrap_explain(text, no_rows.dialect, analyze=plan.engine_explain)
    plan.physical_tree, plan.physical_sql = tree, text
    plan.no_rows_yet = True


async def make_resident(state: Any, plan: Any, *, from_source: bool = False) -> None:
    """Have every replica and stored view ``plan`` reads there to be read (:func:`ensure_resident`),
    and put on it what it is answered from, for its audit record. Every table the governed
    statement reads is judged (``plan.read_table_ids``), a row rule's included (REQ-1366): a
    replica only a rule reads is built, waited for and judged fresh for the reader before the rule
    decides access, and listed among the replicas read. ``from_source``: the source itself answers
    ``plan``, which then reads no replica of this region."""
    assert plan.read_table_ids is not None, "a plan built without the tables it reads"
    put_on_plan(
        plan,
        await ensure_resident(
            state,
            plan.sources,
            reader_role=plan.role_id,
            table_ids=plan.read_table_ids,
            from_source=from_source,
        ),
    )
    await note_stored_views(state, plan)


async def note_stored_views(state: Any, plan: Any) -> None:
    """REQ-1920: when the build of each stored view of this region ``plan`` reads completed, put on
    it. Read from the region's record on every such read, not from this process's registry: any
    worker of the region may have built the view since this one did. A view each process builds
    for itself (``consistency: distributed``) has no such record: its own build is read.

    REQ-2224: one never built, whose own setting is to answer no rows, is read as empty. REQ-860:
    the rebuild of each that is out of date is started, and not waited for. REQ-2066: one outside
    its load management window is refused, a view the statement names or one read through it.
    REQ-2281: an entity view's first build runs after the model that registers it is served, so a
    request that reads the view before it has ended waits for it (:func:`_first_builds_awaited`)."""
    if not plan.stored_views:
        return
    from provisa.mv.load_window import refuse_stored_outside_window

    refuse_stored_outside_window(state, plan.stored_views)
    mvs = []
    for mv_id in plan.stored_views:
        mv = state.mv_registry.get(mv_id)
        if mv is None:
            raise ViewAgeUnknown(mv_id)  # removed since the statement was planned
        mvs.append(mv)
    from provisa.mv.view_rebuild import build_first, no_rows_yet, rebuild_stale

    completed = await builds_completed(state, mvs)
    undated = [mv for mv in mvs if mv.id not in completed]
    empty = await no_rows_yet(state, undated) if undated else {}
    if undated:
        await build_first(state, undated)
    rebuild_stale(state, mvs)
    unanswered = [mv for mv in undated if mv.stored_table().name not in empty]
    if unanswered:
        completed |= await _first_builds_awaited(state, unanswered)
    for mv in mvs:
        at = completed.get(mv.id)
        if at is not None:
            plan.views_read[mv.name] = at
        elif mv.stored_table().name not in empty:
            raise ViewAgeUnknown(mv.name)
    if empty:
        _answer_empty(plan, NoRows(state.federation_engine.dialect, empty))


#: Whether a read that finds an entity view not built yet is refused at once.
_FIRST_BUILDS_NOT_AWAITED: ContextVar[bool] = ContextVar("first_builds_not_awaited", default=False)


@contextmanager
def first_builds_not_awaited() -> Generator[None]:
    """For a request that runs many statements and answers for each apart (the graph page's counts,
    REQ-392): one that reads an entity view not built yet is refused at once, where its wait would
    spend the time of every statement after it."""
    token = _FIRST_BUILDS_NOT_AWAITED.set(True)
    try:
        yield
    finally:
        _FIRST_BUILDS_NOT_AWAITED.reset(token)


async def _first_builds_awaited(state: Any, unbuilt: list[Any]) -> dict[str, datetime]:
    """When the first build of each of ``unbuilt``, views with no completed build, completed, by
    view id, once the request has waited for those under way: up to the view's own read wait
    (REQ-2224), else the request's deadline, as a read waits for a replica's build. A view is left
    out, and its read refused, when its build failed, when none is coming, or when the wait is over.

    Only entity views are waited for (REQ-2281): any other view never built is refused (REQ-1922).
    Only a request waits: a build that reads a view has no deadline to end its wait, and the view's
    own build may be queued behind it."""
    from provisa.core import request_deadline
    from provisa.federation.registry_view import registered_tables
    from provisa.mv.view_rebuild import first_build_coming

    budget = request_deadline.remaining()
    if (
        budget is None
        or _FIRST_BUILDS_NOT_AWAITED.get()
        or any(mv.entity_view is None for mv in unbuilt)
    ):
        return {}
    limits = {
        (t.schema_name, t.table_name): float(t.read_wait)
        for t in await registered_tables(state)
        if t.read_wait is not None
    }
    own = {mv.id: limits.get((mv.view_schema, mv.view_table)) for mv in unbuilt}
    started = time.monotonic()
    # REQ-2224: while a view's own limit bounds the wait, the wait is not the request's to time.
    bounds = [limit for limit in own.values() if limit is not None]
    with request_deadline.clock_stopped(max(bounds, default=0.0)):
        while True:
            # Asked before the record is read: a build that ends in between has recorded itself. By
            # id, as registered now: a build may load the model again.
            now = [state.mv_registry.get(mv.id) for mv in unbuilt]
            coming = {mv.id for mv in now if mv is not None and first_build_coming(state, mv)}
            completed = await builds_completed(state, unbuilt)
            waited = time.monotonic() - started
            left = [mv.id for mv in unbuilt if mv.id not in completed]
            if not left or any(
                mv_id not in coming or _wait_over(own[mv_id], budget, waited) for mv_id in left
            ):
                return completed
            await asyncio.sleep(_BUILD_POLL_S)


async def builds_completed(state: Any, mvs: list[Any]) -> dict[str, datetime]:
    """REQ-1920: when the build of each of ``mvs``' stored rows completed, by view id, as a read
    of them finds it: a ``shared`` view's by its region's record (any worker of the region may
    have built it), any other's by this process's own build. A view with no completed build is
    left out: its stored rows are not read (:class:`ViewAgeUnknown`)."""
    from provisa.mv.coordination import built_at

    shared = [mv.id for mv in mvs if mv.consistency == "shared"]
    recorded = await built_at(state.tenant_db, shared) if shared else {}
    out: dict[str, datetime] = {}
    for mv in mvs:
        at = recorded.get(mv.id)
        if mv.consistency != "shared" and mv.built_at is not None:
            at = datetime.fromtimestamp(mv.built_at, UTC)
        if at is not None:
            out[mv.id] = at.astimezone(UTC)
    return out


class ViewAgeUnknown(RuntimeError):
    """A statement reads a view's stored rows and the record has no completion time for their
    build. The read is not answered, as a replica's is not (:class:`ReplicaAgeUnknown`)."""

    def __init__(self, view: str) -> None:
        self.view = view
        super().__init__(
            f"the stored rows of the view {view} are read but their build has no completion time "
            "in its region's record"
        )


class ReplicaAgeUnknown(RuntimeError):
    """A statement reads a replica whose build has no completion time in this store. The read
    is not answered: the audit record would otherwise claim live data for a replica read."""

    def __init__(self, replica: str) -> None:
        self.replica = replica
        super().__init__(
            f"the replica of {replica} is read but its build has no completion time in this "
            "engine's store"
        )


async def require_home_replica(state: Any, table: Any, home: str) -> Any:
    """The record of the replica this calling region reads of ``table``, kept in region ``home``,
    once it is built there (REQ-1921, REQ-1922). Each calling region reads a replica of its own,
    recorded in the home region's state store; a read that finds it missing, retired or failed
    requests its build there -- the home region's coordinator alone builds it -- and waits for it
    as any replicated read waits for its build: up to the table's own read wait, else the
    request's deadline (``query.replica_building``); a build that failed and may not be asked
    again yet refuses the read with its error (``query.replica_build_failed``). A built replica
    is read as it stands while the home region keeps it fresh. Only a home store that cannot be
    reached refuses the read naming the region (``query.home_region_unavailable``)."""
    from provisa.core import process_region, request_deadline
    from provisa.federation import replica_state
    from provisa.federation.replica_converge import filter_digest

    region = state.foreign_regions[home]  # bound with the org: a table names a selected region
    # REQ-1921: the replica this calling region reads, its own in the home region's store.
    key = replica_state.replica_key(
        table.source_id,
        table.schema_name,
        table.table_name,
        for_region=process_region.region(),
    )
    asked = _HomeAsk(
        key,
        _home_columns(state, region, table),
        filter_digest(table.landing_filter),
        state.model_stamp,
        replica_state.retry_policy(),
    )
    record = await _ask_home(region, table, home, asked)
    if _home_answers(record, asked):
        return record
    own = None if table.read_wait is None else float(table.read_wait)
    started = time.monotonic()
    budget = request_deadline.remaining()
    # REQ-2224: while the table's own limit bounds the wait, the wait is not the request's to time.
    with request_deadline.clock_stopped(0.0 if own is None else own):
        while True:
            waited = time.monotonic() - started
            if _wait_over(own, budget, waited):
                raise _not_built_in_time(key, home, record, waited)
            await asyncio.sleep(_BUILD_POLL_S)
            record = await _ask_home(region, table, home, asked)
            if _home_answers(record, asked):
                return record


def _not_built_in_time(key: Any, home: str, record: Any, waited: float) -> Exception:
    """What a read waiting for ``key``'s build in region ``home`` answers when its wait is over: the
    build goes on there, or no node of that region has started it since it was requested -- logged,
    since no build runs to log anything of its own."""
    from provisa.federation import replica_state

    name = ".".join(key)
    if record is None or record.build_state != replica_state.REQUESTED:
        return replica_state.ReplicaBuilding(name, waited)
    unstarted = replica_state.ReplicaBuilding(
        name,
        (datetime.now(UTC) - record.requested_at).total_seconds(),
        unstarted_in=home,
    )
    log.warning("read not answered: %s (requested by: %s)", unstarted, record.requested_reason)
    return unstarted


@dataclass(frozen=True)
class _HomeAsk:
    """What a read asks of its calling region's replica in a home region."""

    key: ReplicaKey
    #: The columns a build there would land for this model; None while one has no resolved type.
    columns: list[tuple[str, str]] | None
    #: The landing filter it would land under (``replica_converge.filter_digest``).
    kept_by: str | None
    stamp: int | None  #: the stamp of the model the read runs under
    retry: RetryPolicy


def _home_columns(state: Any, region: Any, table: Any) -> list[tuple[str, str]] | None:
    """The columns the build in ``region``, ``table``'s home, lands of this calling region's
    replica (``calling_region_build``): those the administrator is served, typed for the engine of
    that region, by the model the regions share."""
    from provisa.federation.calling_region_build import served_columns
    from provisa.federation.replica_routing import judging_engine
    from provisa.federation.residency import declared_columns

    columns = declared_columns(table, judging_engine(region.engine_kind).dialect)
    return None if columns is None else served_columns(state, table, columns)


def _home_answers(record: Any, asked: _HomeAsk) -> bool:
    """Whether a calling region's replica in the home region answers a read: it is built, kept
    (not retired), its last build did not fail (REQ-1661: a failed build's leavings are never
    read), and it can answer the model the read runs under, as a replica of this region must."""
    from provisa.federation.replica_state_view import answers_model

    return (
        record is not None
        and record.exists
        and record.retired_at is None
        and record.last_error is None
        and answers_model(record, asked.columns, asked.kept_by, stamp=asked.stamp)
    )


async def _ask_home(region: Any, table: Any, home: str, asked: _HomeAsk) -> Any:
    """Read the calling region's replica record ``asked.key`` in ``region``'s state store and, when it
    does not answer a read and no build of it is requested or running, request one there (a
    retired one is kept again first: a read declares it). Returns the record as it then stands.
    Raises ``ReplicaBuildFailed`` for a failed build the retry policy holds back, and
    ``HomeRegionUnavailable`` when the store cannot be reached."""
    from sqlalchemy.exc import SQLAlchemyError

    from provisa.core.region_stores import HomeRegionUnavailable
    from provisa.federation import replica_state

    key = asked.key
    try:
        async with region.state_db.acquire() as conn:
            record = await replica_state.read(conn, key)
            if not _home_answers(record, asked) and not _build_coming(record):
                if record is not None and record.retired_at is not None:
                    await replica_state.unretire(conn, key)
                await replica_state.request_for_read(
                    conn, key, record, retry=asked.retry, model_stamp=asked.stamp
                )
                record = await replica_state.read(conn, key)
            if not _home_answers(record, asked):
                # REQ-2031: the read waits on this build; the home region's runner takes it first.
                await replica_state.mark_awaited(conn, [key], at=datetime.now(UTC))
    except (SQLAlchemyError, OSError) as exc:
        raise HomeRegionUnavailable(table.table_name, home, "cannot be reached") from exc
    if record is not None and record.build_state == replica_state.FAILED:
        raise replica_state.ReplicaBuildFailed(".".join(key), record.last_error)
    return record


def _wait_over(own: float | None, budget: float | None, waited: float) -> bool:
    """Whether a read's wait for a build is over: its table's own limit ``own`` when it has one,
    else the request's ``budget``. The request answers with ReplicaBuilding before its own
    deadline cuts it off with a timeout that says nothing about why."""
    if own is not None:
        return waited >= own
    return budget is not None and waited + _BUILD_POLL_S + _ANSWER_RESERVE_S >= budget


def require_preview_in_its_region(table_name: str, home: str | None) -> None:
    """A table that names a region is read in that region. One in service is read there from
    its replica (:func:`require_home_replica`); a withdrawn table has no replica (REQ-1921), so
    its steward's preview reads it live, and only by the cluster of its own region -- refused
    elsewhere as a table in service whose replica is not there is refused
    (``query.home_region_unavailable``). One that names no region is read where the caller is."""
    from provisa.core import process_region
    from provisa.core.region_stores import HomeRegionUnavailable

    if home and home != process_region.region():
        raise HomeRegionUnavailable(
            table_name, home, "a withdrawn table does not have: preview it from that region"
        )


async def read_home_replica(state: Any, backend: Any, table: Any, home: str) -> Any:
    """Make the read of ``table`` from its replica in region ``home`` possible (REQ-1922): that
    replica is built there (``require_home_replica``), and the engine has attached it for that
    build. Returns the replica's record there. A store that cannot be attached refuses the read like one that cannot be reached."""
    import asyncio

    from provisa.core import process_region
    from provisa.core.region_stores import HomeRegionUnavailable
    from provisa.federation.backend import RegionStoreUnreachable

    record = await require_home_replica(state, table, home)
    address = backend.replica_address(  # where the home region wrote it (REQ-1922)
        state,
        source_id=table.source_id,
        schema_name=table.schema_name,
        table_name=table.table_name,
        region=home,
        for_region=process_region.region(),  # REQ-1921: this calling region's own replica
    )
    build = (record.definition_hash, repr(record.built_columns))
    try:
        await asyncio.to_thread(
            backend.attach_region_read,
            state,
            state.foreign_regions[home],
            address.schema,
            address.table,
            build,
        )
    except RegionStoreUnreachable as exc:
        raise HomeRegionUnavailable(table.table_name, home, "cannot be reached") from exc
    return record


@dataclass(frozen=True)
class HomeView:
    """A view read from the copy another region keeps: the region, the view's name and when the
    build read completed (UTC)."""

    region: str
    name: str
    built_at: datetime


async def read_home_views(state: Any, backend: Any, table_ids: Iterable[int]) -> list[HomeView]:
    """Make the read of each view in ``table_ids`` that names another region possible (REQ-1921,
    A VIEW MAY NAME A REGION): such a view is read only from its copy there — refused naming the
    region while that copy is not built (that region's record) or its store cannot be reached,
    else that region's views store is attached for it. Returns the copies read."""
    from provisa.compiler.view_expand import view_key
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.registry_view import registered_tables
    from provisa.federation.replica_converge import builds_here
    from provisa.mv.view_read import build_of

    ids = frozenset(table_ids)
    if getattr(state, "mv_registry", None) is None or not ids:
        return []
    read: list[HomeView] = []
    for t in await registered_tables(state):
        if t.id not in ids or t.source_id != DERIVED_SOURCE_ID:
            continue
        mv = build_of(view_key(t.schema_name, t.table_name), state)
        if mv is None or builds_here(mv.region):
            continue
        assert mv.region is not None  # builds_here is True for a view naming no region
        built_at = await read_home_view(state, backend, mv, t.table_name)
        read.append(HomeView(mv.region, mv.name, built_at.astimezone(UTC)))
    return read


async def read_home_view(state: Any, backend: Any, mv: Any, view: str) -> datetime:
    """The copy of ``mv`` (view ``view``) its region keeps is built there, of the view as it is
    defined now, and attached here. A copy whose rows that region's record says are of another
    definition, or of none while a build replaces them, is refused by name until it is rebuilt:
    the reader's rules are judged on the definition of now. Rows copied in with a record that names
    none are of the definition the model gives the view (``view_rebuild.settle``). Returns when
    that build completed, by that region's record."""
    import asyncio

    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from provisa.core.region_stores import HomeRegionUnavailable
    from provisa.core.schema_org import mv_build_state
    from provisa.federation.backend import RegionStoreUnreachable
    from provisa.federation.replica_address import active_org_id, mv_schema

    home = mv.region
    region = state.foreign_regions[home]  # bound with the org: a view names a selected region
    try:
        async with region.state_db.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(
                        mv_build_state.c.last_refresh_at,
                        mv_build_state.c.materialized_definition_version,
                        mv_build_state.c.built_at,
                    ).where(mv_build_state.c.mv_id == mv.id)
                )
            ).fetchone()
    except (SQLAlchemyError, OSError) as exc:
        raise HomeRegionUnavailable(view, home, "cannot be reached", kept_as="copy") from exc
    if row is None or row[0] is None:
        raise HomeRegionUnavailable(view, home, "is not built", kept_as="copy")
    if row[1] is not None and row[1] != mv.definition.version:
        raise HomeRegionUnavailable(
            view, home, "holds rows of another definition until it is rebuilt", kept_as="copy"
        )
    if row[2] is None:
        raise ViewAgeUnknown(mv.name)
    try:
        await asyncio.to_thread(
            backend.attach_region_read,
            state,
            region.views(),
            mv_schema(active_org_id(state), region=home),
            mv.target_table,
            row[0],
        )
    except RegionStoreUnreachable as exc:
        raise HomeRegionUnavailable(view, home, "cannot be reached", kept_as="copy") from exc
    return row[2]


async def home_view_builds(state: Any, mvs: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """The build of each of ``mvs`` another region keeps, by view id, as that region records it:
    ``status``, ``last_refresh_at``, ``row_count`` and ``last_error``. Such a view is never built
    here, so this process's registry knows nothing of it (REQ-1921). A region that cannot be
    reached is the view's error, as a read of it is refused; the others are still told."""
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from provisa.core.region_stores import HomeRegionUnavailable
    from provisa.core.schema_org import mv_build_state as built
    from provisa.federation.replica_converge import builds_here

    kept: dict[str, list[Any]] = {}
    for mv in mvs:
        if not builds_here(mv.region):
            kept.setdefault(mv.region, []).append(mv)
    out: dict[str, dict[str, Any]] = {}
    for home, views in sorted(kept.items()):
        unbuilt = {"status": "stale", "last_refresh_at": None, "row_count": None}
        out.update({mv.id: {**unbuilt, "last_error": None} for mv in views})
        try:
            async with state.foreign_regions[home].state_db.acquire() as conn:
                rows = (
                    await conn.execute_core(
                        select(
                            built.c.mv_id,
                            built.c.status,
                            built.c.last_refresh_at,
                            built.c.row_count,
                            built.c.last_error,
                        ).where(built.c.mv_id.in_([mv.id for mv in views]))
                    )
                ).fetchall()
        except (SQLAlchemyError, OSError):
            for mv in views:
                name = mv.view_table or mv.target_table
                why = HomeRegionUnavailable(name, home, "cannot be reached", kept_as="copy")
                out[mv.id] = {**unbuilt, "last_error": str(why)}
            continue
        for row in rows:
            at = row.last_refresh_at
            out[row.mv_id] = {
                "status": row.status,
                "last_refresh_at": None if at is None else at.timestamp(),
                "row_count": row.row_count,
                "last_error": row.last_error,
            }
    return out


def other_region_read_catalogs(state: Any) -> set[str]:
    """The catalogs a statement may name to read the org's other regions' stores — each region's
    replicas store and views store, as this engine names them (REQ-1922): the catalog of
    ``backend.region_read_address``. Empty with no other region, or on an engine that addresses
    them under its own store's catalog — or that reads no other region at all, whose reads of one
    are refused by name where they are attached (``read_home_replica``, ``read_home_view``)."""
    from provisa.federation.backend import EngineReadsNoOtherRegion

    regions = getattr(state, "foreign_regions", None) or {}
    if not regions:
        return set()
    backend = state.federation_engine.engine.backend
    catalogs: set[str] = set()
    for region in regions.values():
        for store in (region, region.views()):
            try:
                catalog = backend.region_read_address(state, store, "_", "_")[0]
            except EngineReadsNoOtherRegion:
                continue
            if catalog is not None:
                catalogs.add(catalog)
    return catalogs


def home_view_read(state: Any, mv: Any) -> str | None:
    """A read of the copy of ``mv`` another region keeps — the view names that region — at the
    address this engine reads that region's views store by; None for a view built here."""
    from provisa.federation.replica_address import active_org_id, mv_schema
    from provisa.federation.replica_converge import builds_here
    from provisa.federation.sql_nodes import select_all, table

    if builds_here(mv.region):
        return None
    backend = state.federation_engine.engine.backend
    address = backend.region_read_address(
        state,
        state.foreign_regions[mv.region].views(),
        mv_schema(active_org_id(state), region=mv.region),
        mv.target_table,
    )
    return select_all(table(*address)).sql()


async def ensure_resident(
    state: Any,
    source_ids: Iterable[str],
    *,
    reader_role: str | None,
    table_ids: Iterable[int],
    from_source: bool = False,
) -> Residency:
    """Have every replica a query reads built and fresh before it reads (REQ-1661, REQ-1915).
    Returns the builds it waited for and every replica the statement reads with the completion
    time of the build it is answered from (:class:`Residency`). A no-op without an engine,
    config or tenant store, or when every replica the statement reads is fresh for its reader:
    a fresh replica's completion time is this process's copy of its record, with no
    control-plane read.

    This is the read's backstop, not where replicas are built: builds are requested when the
    model declares a replica, and run by the build runner (``replica_builds``). A read that
    finds a replica missing or stale for its reader asks for the build in the state store
    (``replica_state.request_build``) and waits on the record until the build has completed —
    it never copies a table on its own thread. A build that failed fails the read
    (:class:`ReplicaBuildFailed`), except where the source gives no freshness guarantee and holds
    a whole copy the engine can read and the model can use: that copy answers at once, with a
    statement warning naming the table and the time it is current as of (REQ-860, amended
    2026-12-14; ``Residency.past_freshness``). Either way the build is asked for again only after
    its retry wait (``replica_state.RetryPolicy``). A read whose deadline passes while the build is still
    running raises :class:`ReplicaBuilding`; the build goes on. A source without
    ``freshness_gate`` that holds a built replica does not wait for its refresh (REQ-860): the
    read asks for the build and is answered from the replica it holds.

    REQ-2224: a table's ``read_wait`` says what a read does while nothing of it has landed: waits
    up to that long, in place of the request's timeout, or (``READ_WAIT_NO_ROWS``) asks for the
    landing and reads the table as empty (``Residency.no_rows``). A replica that has landed and
    gone stale is waited for as before, bounded by the request.

    ``table_ids`` are the registered tables the READ reads, each table a row rule reads included
    (REQ-826, REQ-1366): only those are judged and waited for. A read that reads one table of a
    source does not wait on the source's other tables, and is not moved onto a replica by a
    setting on a table it does not read.

    ``from_source``: the source's own driver answers the read, so it reads no replica this region
    keeps: none is judged, asked for, waited for or a reason to refuse it. What the home region of
    a table or view it reads decides (REQ-1921, REQ-1922) is still asked.

    ``reader_role`` is the governed role the query runs as (REQ-1907): staleness is judged against
    its effective TTL per table. None is a caller with no reader (it uses each table's cache_ttl).

    Only a WHOLE COPY is built for a read (``replica_converge.whole_copy``). A table with a
    parameter column is a function of its arguments and is never built. A table replicated ROW
    BY ROW (the row_materialize flag on an engine that cannot attach its source, REQ-1865,
    settled: an engine that reads the source in place ignores the flag)
    has no whole-table replica and is never built here. Its rows are fetched by key —
    ``ensure_rows_resident`` for a key the statement binds, ``pushdown_row_materialize`` for a key
    a join supplies — and a federated statement that binds neither is refused at planning
    (REQ-1915, ``pgwire._pipeline._row_level_bounds``), so no read reaches this function needing
    the whole table.
    The whole-table path that used to live here (load the entire source table into the worker,
    upsert it one row at a time) is gone with that rule."""
    wanted = {s for s in source_ids if s}
    read = frozenset(table_ids)
    engine = getattr(state, "federation_engine", None)  # the EngineRuntime (write face + engine)
    backend = getattr(getattr(engine, "engine", None), "backend", None)
    config = getattr(state, "config", None)
    # REQ-1922: the registry is read from the model store (registry_view); what is built and
    # promoted is this region's state (replica_state), read and written through ``db``.
    model_db = getattr(state, "model_db", None)
    db = getattr(state, "tenant_db", None)
    if wanted and all(x is not None for x in (backend, config, model_db, db)):
        # REQ-2403: the model, its routes and its engine say which tables a read may wait on; a
        # statement that reads none of them reads every table live in this region.
        if (await model_answers(state)).judged.isdisjoint(read):
            return Residency()
    # REQ-1921: a view the statement reads that names another region is read from its copy there.
    home_views = await read_home_views(state, backend, read) if backend is not None else []
    views_read = {view.name: view.built_at for view in home_views}
    view_homes = {view.region for view in home_views}
    only_there = next(iter(view_homes)) if len(view_homes) == 1 else None
    if (
        not wanted
        or engine is None
        or backend is None
        or config is None
        or model_db is None
        or db is None
    ):
        return Residency(views_read=views_read, answered_in=only_there)
    from provisa.federation.registry_view import registered_sources, tables_a_read_judges

    # REQ-1674: the registry, not the config file — see registry_view. A built-in source
    # (provisa-admin, ...) is never landed and is not in it: a statement's read of one of its
    # tables is not judged here.
    sources = [s for s in await registered_sources(state) if s.id in wanted]
    if not sources:
        return Residency(views_read=views_read, answered_in=only_there)
    wanted = {s.id for s in sources}
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    _attached_types = {s.id: engine_attaches(engine, reach_type(s, engine)) for s in sources}
    by_id = {s.id: s for s in sources}
    routes = state.replica_routes

    def _lands(t: Any) -> bool:
        """Whether this statement's read of ``t`` is served from a whole-table replica. A table
        the engine reads live beside a replica-served sibling of the same source is left alone —
        it is neither landed nor asked for a replication clock."""
        return served_from_replica(
            t, by_id[t.source_id], routes, attached=_attached_types[t.source_id]
        )

    from provisa.federation.replica_converge import builds_here, home_region, whole_copy
    from provisa.federation.replica_routing import home_keeps_by_key, home_keeps_replica

    tables_by_source: dict[str, list[Any]] = {}
    elsewhere: list[tuple[Any, str]] = []
    read_here = 0  # tables this statement reads in this region (live or from its own replica)
    for t in await tables_a_read_judges(state):
        if t.source_id not in wanted or t.id not in read:
            continue
        home = home_region(t)
        if not builds_here(home):
            # REQ-1922: kept in another region and never built here. Where that region keeps a
            # replica it is read from it, never live (the address seam routes the read); where
            # it keeps none — its engine reads the source in place — it is read in place here
            # too, under the reader's governance (REQ-1921). Here it must be readable in place:
            # a copy here would be one kept outside its region.
            assert home is not None  # builds_here is True for a table naming no region
            if home_keeps_by_key(by_id[t.source_id], t, state.foreign_regions[home]):
                from provisa.core.region_stores import HomeRegionUnavailable

                raise HomeRegionUnavailable(
                    t.table_name,
                    home,
                    "holds only the rows that region's own reads fetched by key, so it is not "
                    "read from another region",
                )
            if home_keeps_replica(by_id[t.source_id], t, state.foreign_regions[home]):
                elsewhere.append((t, home))
                continue
            read_here += 1
            if not from_source and _lands(t):
                from provisa.core.region_stores import HomeRegionUnavailable

                raise HomeRegionUnavailable(
                    t.table_name,
                    home,
                    "that region does not keep (its engine reads the source in place), and this "
                    "region's engine cannot read the source in place",
                )
            continue
        read_here += 1
        if from_source or not _lands(t):
            continue
        # Only a whole copy is built for a read: not a row-level table's (its rows come by
        # key) and not a parameterized table's (a function of its arguments has no whole).
        if whole_copy(by_id[t.source_id], t, engine):
            tables_by_source.setdefault(t.source_id, []).append(t)
    # The replicas the statement reads, those another region keeps among them, each with when its
    # build completed there.
    replicas_read: dict[ReplicaKey, datetime] = {}
    for t, home in elsewhere:
        record = await read_home_replica(state, backend, t, home)
        replicas_read[(t.source_id, t.schema_name, t.table_name)] = record.completed_at
    homes = {home for _t, home in elsewhere} | view_homes
    answered_in = next(iter(homes)) if len(homes) == 1 and read_here == 0 else None
    # REQ-826 / REQ-1141: a table the operator's settings put on its replica moves its source's
    # read there for this statement, even where the engine could attach the source.
    replicated_by = {s.id: _replicated(state, tables_by_source.get(s.id, [])) for s in sources}
    protected_of = {s.id: _load_protected(s, tables_by_source.get(s.id, [])) for s in sources}

    from provisa.core import request_deadline
    from provisa.core.models import READ_WAIT_NO_ROWS
    from provisa.core.request_context import current_org
    from provisa.federation import freshness_command, replica_builds, replica_probe, replica_state
    from provisa.federation.freshness_command import asks_command
    from provisa.federation.replica_probe import gated_by_probe
    from provisa.federation.replica_routing import live_while_building
    from provisa.federation.replica_state_view import view_for
    from provisa.federation.role_ttl import never_expires, require_landing_ttl
    from provisa.freshness.source_gate import gate_source, reads_gated, source_subject

    # What a replicated source's replica is written into: the engine's own store, or (Trino) the
    # store it reads through its connector. The plan asks for it only for a source the
    # operator's setting moves onto its replica (REQ-846).
    _materialization_backend = (
        engine.engine.replica_store_backend()
        if any(replicated_by.values()) or any(protected_of.values())
        else None
    )

    org_id = current_org.get(None)
    view = view_for(state)

    def _plan(source: Any, is_stale: Any, resident_of: Any) -> bool:
        """The residency plan's own decision for ``source`` (``EngineBackend.pending_lands``):
        whether a read of it must have a replica built first."""
        return bool(
            backend.pending_lands(
                [source],
                is_stale=is_stale,
                replicated_of=lambda sid: replicated_by[sid],
                load_protected_of=lambda sid: protected_of[sid],
                resident_of=resident_of,
                materialization_backend=_materialization_backend,
                # REQ-1907: a freshness_gate source's predicate is folded into ``is_stale`` (the
                # TTL AND freshness gate); the plan must not re-decide it alone.
                freshness_subject_of=None,
                now=time.time(),
            )
        )

    _resolved_store: list[str] = []

    def _store() -> str:
        """The identity of the store this engine's replicas are in, resolved on first use: a
        statement that reads no replica never asks."""
        if not _resolved_store:
            _resolved_store.append(replica_builds.store_identity(state))
        return _resolved_store[0]

    def _replicates(source: Any) -> bool:
        """Whether this engine serves ``source`` from a replica for this statement at all —
        asked for the worst case (nothing built). False: the engine reads it in place and no
        replica, TTL or freshness gate applies to it (REQ-1907, amended 2026-09-30)."""
        return _plan(source, lambda sid: True, None)

    def _stale(source: Any, table: Any, record: Any) -> bool:
        """Whether ``table``'s replica must be built before this read: it was never built, its
        last build failed, or it is older than the reader's effective TTL and its freshness
        check does not report it fresh (REQ-1907; the whole gate is ``is_stale_of``). The plan
        applies the rest: a load-protected table that has a replica is never rebuilt by a read
        (REQ-1141: its refresh is the runner's alone)."""
        if reads_gated(source, table) and record is not None and record.partial:
            # A replica read while its first build fills it holds only the parts landed so
            # far. A source whose reads are gated on freshness promises more than that: its
            # reader waits for the pass in progress, as for any build.
            return True
        node = _node(table)
        key_ = (source.id, table.schema_name, table.table_name)
        # A standing replica that can no longer answer the model (a column was added or
        # retyped) is one never built, until a build of the model's definition lands.
        state_ = _freshness_state(record, _store()) if view.serves(org_id, key_, record) else None
        is_stale = is_stale_of(
            [source], {source.id: [table]}, {node: state_}, time.time(), reader_role=reader_role
        )
        resident = state_ is not None and state_["last_refresh_at"] is not None
        return _plan(source, is_stale, lambda sid: resident)

    def _asks_probe(source: Any, table: Any, key_: ReplicaKey, record: Any) -> bool:
        """REQ-855, REQ-860: whether a read that finds the copy past its reader's tolerance asks
        the source's probe before it asks for a build: the source's reads are gated on a probe,
        and the copy can answer the read and has the token it was built from. A copy that is
        missing, unusable, failed or already being rebuilt is one to build, whatever a probe
        says."""
        return (
            gated_by_probe(source, table)
            and record is not None
            # REQ-858: a command is asked of a copy kept with no token too. If it cannot answer
            # the read is refused; building again would take "unknown" for "stale".
            and (record.source_token is not None or asks_command(table))
            and record.build_state == replica_state.IDLE
            and record.exists_in(_store())
            and view.serves(org_id, key_, record)
        )

    def _verified_since(source: Any, table: Any, key_: ReplicaKey, record: Any) -> bool:
        """Whether a probe asked since this read began found the copy unchanged (REQ-855): that
        answer is this read's, whatever its TTL, and so is one another reader of a burst got."""
        return (
            _asks_probe(source, table, key_, record)
            and record.verified_at is not None
            and record.verified_at >= asked_at
        )

    async def _unchanged_at(source: Any, table: Any, record: Any) -> datetime | None:
        """REQ-855: when the source was asked, if it still holds what the copy was built from
        (the gate's own predicate, REQ-860, given the probe's token and the copy's); the copy is
        current as of then. None when it changed, or its probe gave no token. Raises
        FreshnessUnknown where a command answers for the table and could not (REQ-858)."""
        asked = datetime.now(UTC)
        token: str | None
        if asks_command(table):
            answer = await freshness_command.ask(state, source, table)
            token, asked = answer.token, answer.asked_at
        else:
            token = await replica_probe.source_token(state, source, table, sources)
        if token is None:
            return None
        subject = source_subject(
            record.current_at.timestamp(), token=token, baseline=record.source_token
        )
        return asked if gate_source(source, subject, asked.timestamp(), table).is_fresh else None

    def _may_ask(source: Any, table: Any, key_: ReplicaKey, record: Any) -> bool:
        """REQ-2031: whether a read asks for a build at all. Of a table that never expires, only
        when a copy has landed that cannot answer the model any more: its first landing is the
        model's to ask for (``replica_converge``), and it is asked for once, whoever asks."""
        return not never_expires(table, source) or (
            record is not None
            and record.exists_in(_store())
            and not view.serves(org_id, key_, record)
        )

    async def _request(conn: Any, key_: ReplicaKey, record: Any) -> None:
        """Ask for the build of ``key_``, whose record this read judged as ``record``, under the
        model this read is governed by."""
        await replica_state.request_for_read(
            conn, key_, record, retry=retry, model_stamp=state.model_stamp
        )

    async def _request_if_stale(
        conn: Any, source: Any, table: Any, key_: ReplicaKey, record: Any
    ) -> Any:
        """Ask for the build of a copy past its reader's tolerance, and its record as it then
        stands; ``record`` as it is when the copy needs none."""
        if not _stale(source, table, record) or not _may_ask(source, table, key_, record):
            return record
        await _request(conn, key_, record)
        return await replica_state.read(conn, key_)

    def _old_copy_serves(source: Any, table: Any, key_: ReplicaKey, record: Any) -> bool:
        """REQ-860 (amended 2026-12-14): whether a read of a replica whose last build failed is
        answered from the last completed copy, with a warning, while the build is retried
        (``replica_state.RetryPolicy``) and without waiting for it. Only without the freshness
        guarantee, never for an RSS feed (its fetches keep refusing, REQ-1661), and only for a
        whole copy this engine can read and the model can use: in this
        engine's store, of the model's definition, and never written to in place by a pass that
        did not end (``ReplicaRecord.written_in_place``: a first build that failed part way, or
        a refresh that kept parts in place, may have left a copy of two builds)."""
        return (
            not reads_gated(source, table)
            and not refuses_after_failure(source)
            and record is not None
            and record.last_error is not None
            and record.exists_in(_store())
            and view.serves(org_id, key_, record)
            and not record.written_in_place
        )

    def _answers_while_refreshing(source: Any, table: Any, key_: ReplicaKey, record: Any) -> bool:
        """Whether a read of a replica past its freshness is answered from the copy it holds
        while the refresh runs (REQ-860): the source gives no freshness guarantee and there is a
        built copy this engine can read and the model can use. A copy whose last build failed is
        :func:`_old_copy_serves`'s, answered with a warning (``last_error`` lasts until a build
        completes)."""
        return (
            not reads_gated(source, table)
            and record is not None
            and record.last_error is None
            and record.exists_in(_store())
            and view.serves(org_id, key_, record)
        )

    retry = replica_state.retry_policy()
    waiting: list[tuple[Any, Any, replica_state.ReplicaKey]] = []
    refreshing = False
    facts_decide = not elsewhere
    judged: list[JudgedReplica] = []
    past_freshness: dict[ReplicaKey, datetime] = {}

    def _read_old_copy(key: ReplicaKey, record: Any) -> None:
        """The statement reads the last completed copy of a replica whose refresh failed."""
        _read_from(key, record)
        past_freshness[key] = record.current_at

    # REQ-2224: each table's limit of its own on this read's wait, and those read as empty.
    own_wait: dict[ReplicaKey, float] = {}
    empty: dict[str, list[tuple[str, str]]] = {}

    def _nothing_landed(key: ReplicaKey, record: Any) -> bool:
        """Whether this engine's store holds nothing of the replica a read could answer from."""
        return (
            record is None or not record.exists_in(_store()) or not view.serves(org_id, key, record)
        )

    def _read_from(key: ReplicaKey, record: Any) -> None:
        """The statement reads this replica: keep when its build completed (REQ-1920)."""
        if record is None or not record.exists_in(_store()):
            raise ReplicaAgeUnknown(".".join(key))
        replicas_read[key] = record.completed_at

    from provisa._encoders import freshness

    def _judged(source: Any, table: Any, key: ReplicaKey, rule: Any) -> bool:
        """REQ-2404: whether the replica facts this process holds answer the read of ``key``
        (``freshness.Table.judge``), with no control-plane read; the statement reads it if so.
        Fresh, it reads the copy; old, it reads the copy, with the warning when its last refresh
        failed, and the background reader asks for the refresh after (``replica_state_view.keep``). A source gated on freshness is judged by its own predicate
        (:func:`replica_rule`), on the record the facts hold. Otherwise Python's path decides."""
        verdict, record = view.judge(
            org_id, key, rule, protected=protected_of[source.id], store=_store(), now=time.time()
        )
        if verdict == freshness.FRESH:
            _read_from(key, record)
            return True
        if verdict == freshness.OLD:
            _read_from(key, record)
            return True
        if verdict == freshness.OLD_WARNED:
            _read_old_copy(key, record)
            return True
        if reads_gated(source, table):
            known, record = view.known(org_id, key)
            if known and not _stale(source, table, record):
                _read_from(key, record)
                return True
        return False

    # When the read began, before it first looks at any record: a landing after this answers
    # it whatever its TTL (_landed_since). Taken later, a build that lands between the read's
    # look (still building) and its wait would be one the read never counts, and a table with a
    # cache_ttl of 0 (REQ-2003), stale the moment it lands, would be waited for to the deadline.
    asked_at = datetime.now(UTC)
    for source in sources:
        tables = tables_by_source.get(source.id)
        if not tables:
            # Nothing of this source is served from a whole-table replica for this statement:
            # its tables are read live through the engine's attach, or replicated row by row.
            continue
        if not _replicates(source):
            continue
        # REQ-1907 (amended 2026-09-30): a ttl / ttl_probe table served from a replica with no
        # table or source cache_ttl has no refresh clock — fail the read before anything else.
        for t in tables:
            require_landing_ttl(t, source)
        for t in tables:
            key = (source.id, t.schema_name, t.table_name)
            # Before the replica is judged: whether its copy fits is judged by this read's model.
            view.model_declares(
                org_id, key, source, t, platform=backend.dialect, stamp=state.model_stamp
            )
            rule = replica_rule(source, t, reader_role)
            if reads_gated(source, t):
                facts_decide = False  # judged by its own predicate, on every read (REQ-860)
            judged.append(
                JudgedReplica(view.facts(org_id), key, rule, protected_of[source.id], _store())
            )
            # REQ-1661 (amended 2026-10-01), REQ-2404: decided in memory first, by the replica
            # facts. A replica they say is fresh for this reader is served with no control-plane
            # read, and so is one whose old copy answers, its refresh asked for after.
            if _judged(source, t, key, rule):
                continue
            # Unknown by the copy, or stale and not to be read so: re-read this ONE record, and
            # ask for the build, under the replica's lock — a burst of stale reads makes one read
            # and one request.
            async with view.lock(org_id, key):
                if _judged(source, t, key, rule):
                    # Another reader of this process re-read it while this one waited.
                    continue
                known, record = view.known(org_id, key)
                if known and _verified_since(source, t, key, record):
                    _read_from(key, record)  # another reader's probe answered this one too
                    continue
                if not (known and _joins(record, view.age(org_id, key))):
                    async with db.acquire() as conn:
                        record = await replica_state.read(conn, key)
                        view.read(org_id, key, record)
                        if _judged(source, t, key, rule):
                            # What the process did not know: the copy answers as it stands.
                            continue
                        unchanged_at: datetime | None = None
                        probed = _stale(source, t, record) and _asks_probe(source, t, key, record)
                        if not probed:
                            record = await _request_if_stale(conn, source, t, key, record)
                    if probed:
                        # No control-plane connection is held while the source is asked.
                        unchanged_at = await _unchanged_at(source, t, record)
                        async with db.acquire() as conn:
                            if unchanged_at is not None:
                                await replica_state.record_verified(conn, key, now=unchanged_at)
                                record = await replica_state.read(conn, key)
                            else:
                                record = await _request_if_stale(conn, source, t, key, record)
                    view.read(org_id, key, record)
                    # A command's answer may have been given before this read began, within its
                    # minimum interval (REQ-858); it is this read's all the same.
                    if _verified_since(source, t, key, record) or (
                        unchanged_at is not None and _asks_probe(source, t, key, record)
                    ):
                        _read_from(key, record)
                        continue
            if not _stale(source, t, record):
                _read_from(key, record)
                continue
            failed = record is not None and record.build_state == replica_state.FAILED
            if failed and _old_copy_serves(source, t, key, record):
                # In the retry wait: answered at once from the copy it holds, with a warning.
                _read_old_copy(key, record)
                refreshing = True
                continue
            if never_expires(t, source) and (
                record is None
                or record.build_state not in (replica_state.REQUESTED, replica_state.BUILDING)
            ):
                # REQ-2031: a read never asks for the first landing of a table that never expires:
                # it is the model's (replica_converge); a read waits only on that build.
                if record is not None and record.build_state == replica_state.FAILED:
                    raise replica_state.ReplicaBuildFailed(".".join(key), record.last_error)
                raise replica_state.ReplicaNotLanded(".".join(key))
            if record is not None and record.build_state == replica_state.FAILED:
                # Failed too recently to ask again (replica_state.RetryPolicy), and no copy to
                # answer from (_old_copy_serves): the read fails with the build's own error. It
                # never reads what the failed build left.
                raise replica_state.ReplicaBuildFailed(".".join(key), record.last_error)
            if _old_copy_serves(source, t, key, record):
                # The retry of a failed build is requested or running: not waited for.
                _read_old_copy(key, record)
                refreshing = True
                continue
            if _answers_while_refreshing(source, t, key, record):
                _read_from(key, record)
                refreshing = True
                continue
            if live_while_building(source, t, engine.engine):
                # No copy to answer from yet: read live while the build runs, which is requested,
                # not awaited. The next read may find the replica built, which no facts of this
                # one say.
                facts_decide = False
                continue
            if t.read_wait is not None and _nothing_landed(key, record):
                if t.read_wait == READ_WAIT_NO_ROWS:
                    address = backend.replica_address(
                        state,
                        source_id=source.id,
                        schema_name=t.schema_name,
                        table_name=t.table_name,
                    )
                    empty[address.table] = resolve_landing_args_for(
                        source, t, backend.dialect
                    ).columns
                    continue
                own_wait[key] = float(t.read_wait)
            waiting.append((source, t, key))
    no_rows = NoRows(engine.dialect, empty) if empty else None
    if waiting:
        # REQ-2031: the builds this read waits on are taken ahead of builds nobody awaits.
        async with db.acquire() as conn:
            await replica_state.mark_awaited(
                conn, [key for _s, _t, key in waiting], at=datetime.now(UTC)
            )
    if waiting or refreshing or no_rows is not None:
        replica_builds.kick(org_id)

    if not waiting and no_rows is None:
        return Residency(
            replicas_read=replicas_read,
            views_read=views_read,
            answered_in=answered_in,
            by_facts=tuple(judged) if facts_decide else None,
            past_freshness=past_freshness,
        )
    built = [(key[0], key[2]) for _source, _table, key in waiting]
    started = time.monotonic()
    budget = request_deadline.remaining()

    def _out_of_time(key: ReplicaKey, waited: float) -> bool:
        """Whether this table's wait is over: its own limit, or the request's. The request answers
        with ReplicaBuilding before its own deadline cuts it off with a timeout that says nothing
        about why."""
        return _wait_over(own_wait.get(key), budget, waited)

    # REQ-2224: while a table's own limit bounds the wait, the wait is not the request's to time.
    with request_deadline.clock_stopped(max(own_wait.values(), default=0.0)):
        while waiting:
            still: list[tuple[Any, Any, replica_state.ReplicaKey]] = []
            asked_again = False
            async with db.acquire() as conn:
                for source, t, key in waiting:
                    record = await replica_state.read(conn, key)
                    view.read(org_id, key, record)
                    if record is not None and record.build_state == replica_state.FAILED:
                        raise replica_state.ReplicaBuildFailed(".".join(key), record.last_error)
                    # A landing answers the read whatever its TTL, but not one that lacks what the
                    # model asks: a build that began before the node running it loaded the model.
                    landed = _landed_since(record, asked_at) and view.serves(org_id, key, record)
                    if _stale(source, t, record) and not landed:
                        if not _build_coming(record) and _may_ask(source, t, key, record):
                            # The build this read joined landed before the read began (its
                            # copy of the record was a moment old): none is coming, so it asks.
                            await _request(conn, key, record)
                            await replica_state.mark_awaited(conn, [key], at=datetime.now(UTC))
                            asked_again = True
                        still.append((source, t, key))
                    else:
                        _read_from(key, record)
            if asked_again:
                replica_builds.kick(org_id)
            waiting = still
            if not waiting:
                break
            waited = time.monotonic() - started
            late = next((key for _s, _t, key in waiting if _out_of_time(key, waited)), None)
            if late is not None:
                # The build goes on.
                raise replica_state.ReplicaBuilding(".".join(late), waited)
            await asyncio.sleep(_BUILD_POLL_S)
    if built:
        log.info("query residency: %s built before the read", built)
    return Residency(
        built=built,
        replicas_read=replicas_read,
        views_read=views_read,
        answered_in=answered_in,
        no_rows=no_rows,
        by_facts=tuple(judged) if facts_decide and no_rows is None else None,
        past_freshness=past_freshness,
    )


def _build_coming(record: Any) -> bool:
    """Whether a build of ``record``'s replica is requested or running."""
    from provisa.federation.replica_state import BUILDING, REQUESTED

    return record is not None and record.build_state in (REQUESTED, BUILDING)


def _landed_since(record: Any, asked_at: datetime) -> bool:
    """Whether ``record``'s replica landed after ``asked_at``, when the read began waiting for it:
    that landing answers the read whatever its TTL. A cache_ttl of 0 (REQ-2003) makes a replica
    stale the moment it lands, so a read that waited only for a current one would never be
    answered."""
    from provisa.federation.replica_state import BUILDING, REQUESTED

    if record is None or record.build_state in (REQUESTED, BUILDING):
        return False
    completed = record.completed_at
    if completed is None:
        return False
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=UTC)  # every completion is stamped in UTC
    return completed >= asked_at


#: How often a read waiting for a build looks at its record.
_BUILD_POLL_S = 0.2
#: A waiting read answers with ReplicaBuilding this long before its own deadline, so the
#: answer names the cause instead of losing the race to a timeout that names nothing.
_ANSWER_RESERVE_S = 0.5


def _joins(record: Any, age: float | None) -> bool:
    """Whether a reader joins the build this process's copy already shows requested or running,
    without reading the record or asking again: the copy was read within the last poll interval
    by another reader of the same burst. An older copy is read again — a build this process did
    not watch may have finished."""
    from provisa.federation.replica_state import BUILDING, REQUESTED

    return (
        record is not None
        and record.build_state in (REQUESTED, BUILDING)
        and age is not None
        and age < _BUILD_POLL_S
    )


def _freshness_state(record: Any, store: str) -> dict | None:
    """A replica's record in the shape the staleness oracle reads: when it was last built in
    the store this engine reads (``store``) and whether its last build succeeded. None: no
    record, never built. A replica built in another store is one never built here."""
    from provisa.federation.replica_state import FAILED

    if record is None:
        return None
    return {
        # REQ-855: a copy its probe found unchanged is current as of that finding.
        "last_refresh_at": record.current_at.timestamp() if record.exists_in(store) else None,
        "last_refresh_ok": record.build_state != FAILED,
    }


def row_cache_address(
    state: Any, backend: Any, *, source_id: str, schema_name: str, table_name: str, version: int
) -> Any:
    """REQ-1914: where the row cache of ``source_id``'s table is kept for ``version`` of its
    source's connection: the table's replica address, under its name for that version
    (``replica_address.row_cache_table_name``). The reads of a model are routed to it
    (``replica_routing.replica_routes``) and its rows are landed in it (:func:`row_cache_version`)."""
    from provisa.federation.replica_address import ReplicaAddress, row_cache_table_name

    address = backend.replica_address(
        state, source_id=source_id, schema_name=schema_name, table_name=table_name
    )
    return ReplicaAddress(address.schema, row_cache_table_name(address.table, version))


def row_cache_version(state: Any, source_id: str) -> int:
    """REQ-1914: the version of ``source_id``'s connection the rows this work lands or reads are of:
    as the model it is governed by reads it (``SourcesRead.version_of``), refused once the source
    has moved past that model. 0 for work under no model (``api_source.fill_cache`` likewise)."""
    from provisa.api.org_runtime import sources_of

    read = sources_of(state)
    return 0 if read is None else read.version_of(source_id)


def row_cache_version_known(state: Any, source_id: str) -> int:
    """REQ-1914: the version of ``source_id``'s connection this worker knows, for the routes of the
    model being built (which reads its sources once this worker knows their versions,
    ``OrgRuntime.take_source_rows``): the version :func:`row_cache_version` gives the model's work.
    0 for a state under no model, as :func:`row_cache_version`."""
    from provisa.api.org_runtime import sources_of

    read = sources_of(state)
    return 0 if read is None else read.runtime.source_versions_now.get(source_id, 0)


async def active_row_materialize_tables(state: Any) -> list[Any]:
    """The registered tables row_materialize APPLIES to (REQ-1865, amended 2026-09-30): the flag is
    set AND the bound engine declares it cannot direct-attach the table's source type.

    row_materialize is the reach for a source the engine cannot attach. When the engine DECLARES it
    can attach the source (``strategy.engine_attaches_source`` -- its connector reads in place), the engine
    attaches and reads the source live; the flag is ignored, by design, not as a fallback. A failed
    attach is then an error, never a detour through the row cache. Every row-materialize consumer
    (bound extraction, key pushdown, row fetch, background refresh/reap wiring) selects its tables
    here, so a declared-attach engine never pays a probe, a keyed fetch or a cache land it would
    not read.

    REQ-1921/1922: only a table this region keeps rows of. One that names another region never has
    a row fetched into this region's store; its read is judged by ``ensure_resident`` — refused
    naming its home when that region keeps its rows by key, read in place when it reads the source
    in place."""
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.federation.replica_converge import builds_here, home_region
    from provisa.federation.strategy import engine_attaches_source

    flagged = [
        t
        for t in await registered_tables(state)
        if getattr(t, "row_materialize", False) and builds_here(home_region(t))
    ]
    if not flagged:
        return []
    engine = getattr(state, "federation_engine", None)
    # tables.source_id is a NOT NULL foreign key to sources.id (core/schema_org.py), so a missing
    # source is a KeyError, not a skip.
    sources_by_id = {s.id: s for s in await registered_sources(state)}
    return [t for t in flagged if not engine_attaches_source(engine, sources_by_id[t.source_id])]


async def row_materialized_tables_by_name(state: Any) -> dict[str, Any]:
    """table reference name -> registered Table, restricted to ``row_materialize=True`` tables
    (REQ-1865). Used by ``pk_bounds.extract_pk_bounds`` to know which tables in a statement's AST
    are even eligible for the row cache — the registry, not the config file, same posture as every
    other residency lookup in this module (REQ-1674).

    Keyed by BOTH the bare physical ``table_name`` and the semantic alias
    (``apply_sql_name(t.alias)``, the same authority ``compiler.sql_rewrite.semantic_table_name``
    uses to build ``display_name``), when an alias is registered -- a table's own AST reference can
    appear under either spelling depending on the surface: a GraphQL-compiled query's domain.
    field_name resolution rewrites it to the alias, but a plain raw-SQL statement (pgwire, Flight)
    references it by its own bare physical name verbatim, never rewritten. Keying by only one form
    silently matched nothing for a statement using the other -- extract_pk_bounds never errors on a
    miss (by design), so this was never a crash, just a permanently-empty result: confirmed live,
    cypher_cross_engine's own literal customer_id predicate against bench_customer_node (aliased
    "Customer") resolved zero bounds under alias-only keying, since its raw SQL text names the
    table bench_customer_node directly."""
    from provisa.compiler.naming import apply_sql_name

    # REQ-1865 (amended): a plain raw-SQL statement (pgwire, Flight) references a table by its own
    # bare physical name (e.g. "bench_customer_node") -- it is never rewritten to the table's
    # semantic alias the way a GraphQL-compiled query's domain.field_name resolution is. Keying by
    # alias ONLY silently matched nothing for every such statement -- confirmed live: pk_bounds
    # came back empty for cypher_cross_engine's own literal customer_id predicate against
    # bench_customer_node, which does have an alias ("Customer"). Key by BOTH the alias (when set,
    # for the compiled/GraphQL path) and the bare table_name (for a raw-SQL statement) so
    # extract_pk_bounds matches whichever form the statement's own AST actually uses.
    out: dict[str, Any] = {}
    for t in await active_row_materialize_tables(state):
        out[apply_sql_name(t.table_name)] = t
        if t.alias:
            out[apply_sql_name(t.alias)] = t
    return out


async def _read_cached(
    conn: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
) -> dict[tuple[Any, ...], datetime]:
    """key -> landed-at (``_row_cached_at``) for every key of ``keys`` currently present in the row
    cache -- the OLDEST stamp when a key column repeats, so a key is fresh only while every cached
    row of it is (REQ-1907). A key absent from the result is simply not cached yet (never an
    error)."""
    from sqlalchemy import select, tuple_

    if not keys:
        return {}
    pk_cols = [table.c[c] for c in pk_columns]
    cond = pk_cols[0].in_([k[0] for k in keys]) if len(pk_cols) == 1 else tuple_(*pk_cols).in_(keys)
    stmt = select(*pk_cols, table.c["_row_cached_at"]).where(cond)
    result = await conn.execute_core(stmt)
    out: dict[tuple[Any, ...], datetime] = {}
    for row in result.fetchall():
        cached_at = row[len(pk_columns)]
        # SQLite (a supported store dialect) has no true timezone-aware column type -- a
        # DateTime(timezone=True) round-trips as a naive value there. Every _row_cached_at this
        # module ever writes is UTC (land_rows stamps datetime.now(UTC)), so a naive value read
        # back is always UTC too; normalize it before comparing against an aware `now`.
        if cached_at.tzinfo is None:
            cached_at = cached_at.replace(tzinfo=UTC)
        key = tuple(row[: len(pk_columns)])
        out[key] = min(out[key], cached_at) if key in out else cached_at
    return out


def _rows_follow_changes(table: Any, source: Any) -> bool:
    """Whether a change to a row of ``table`` at its source has its cached row fetched again
    (REQ-1865 section 5): its change events name the row, and are landed by key
    (``events.push_wiring``). They are on a CDC transport (``debezium``, ``kafka``), or are the
    messages of a push source. The ``native`` feed of any other source (MongoDB, Cosmos DB,
    PostgreSQL) says only that the table changed, which has a whole-table replica built and no
    row fetched: such a table's rows are judged by their TTL."""
    from provisa.core.change_signal import PUSH_SOURCE_TYPES

    signal = change_signal_of(table, source)
    if signal == "native":
        return (source.type.value if hasattr(source.type, "value") else str(source.type)) in (
            PUSH_SOURCE_TYPES
        )
    return signal in _PUSH_SIGNALS


def _row_stale(
    cached_at: datetime, now: datetime, reader_ttl: int, change_fed: bool = False
) -> bool:
    """Whether what was fetched at ``cached_at`` is fetched again for a reader (REQ-1907): it is
    older than the reader's effective TTL, and no change event refreshes it
    (:func:`_rows_follow_changes`, asked for a cached row). A set of rows -- those a filter
    selects, or those holding a value a join reads by -- is judged on the TTL alone: a change to
    a row that is not cached is dropped, so no event says a row has joined the set. A TTL that
    never expires (-1) keeps everything it has (REQ-2031)."""
    from provisa.core.cache_ttl import NEVER_EXPIRES

    if reader_ttl == NEVER_EXPIRES:
        return False
    return (now - cached_at).total_seconds() > reader_ttl and not change_fed


async def _tombstone_keys(
    conn: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]], fetched_at: datetime
) -> None:
    """Delete the cached rows of ``keys`` landed before the fetch begun at ``fetched_at`` said they
    are gone. What that fetch itself landed, or a later one, is left."""
    from provisa.federation.materialize_exec import _ROW_CACHED_AT, LAND_BATCH_ROWS

    for start in range(0, len(keys), LAND_BATCH_ROWS):
        await conn.execute_core(
            table.delete()
            .where(_named(table, pk_columns, keys[start : start + LAND_BATCH_ROWS]))
            .where(table.c[_ROW_CACHED_AT] < fetched_at)
        )


def _named(table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]) -> Any:
    """The rows of ``table`` holding one of ``keys``."""
    from sqlalchemy import tuple_

    pk = [table.c[c] for c in pk_columns]
    return pk[0].in_([k[0] for k in keys]) if len(pk) == 1 else tuple_(*pk).in_(keys)


def _same_form(key: Iterable[Any]) -> tuple[Any, ...]:
    """A key as it is compared with the store's own: a source may give a numeric as a float where
    the store gives a Decimal, or a uuid as an object where the store gives its text."""
    return tuple(
        Decimal(str(v)) if isinstance(v, float) else str(v) if isinstance(v, uuid.UUID) else v
        for v in key
    )


async def _land_unless_newer(
    conn: Any,
    table: Any,
    pk_columns: list[str],
    rows: list[dict],
    *,
    fetched_at: datetime,
    reap_horizon: int,
) -> None:
    """Upsert ``rows``, which a fetch begun at ``fetched_at`` returned, but a row the cache holds
    from a fetch begun later: that copy is the newer one, and the record of what the later fetch
    brought counts on it (REQ-1865)."""
    from sqlalchemy import select

    from provisa.federation.materialize_exec import (
        _ROW_CACHED_AT,
        LAND_BATCH_ROWS,
        land_rows,
        lock_landing,
    )

    # REQ-2087: the rows are not yet read by the role's rules, here and in each landing below.
    with source_errors(of_a_role=True):
        async with conn.transaction():
            await lock_landing(conn, table)
            for start in range(0, len(rows), LAND_BATCH_ROWS):
                batch = rows[start : start + LAND_BATCH_ROWS]
                keys = [tuple(row.get(c) for c in pk_columns) for row in batch]
                newer = await conn.execute_core(
                    select(*[table.c[c] for c in pk_columns])
                    .where(_named(table, pk_columns, keys))
                    .where(table.c[_ROW_CACHED_AT] > fetched_at)
                )
                kept = {_same_form(row) for row in newer.fetchall()}
                await land_rows(
                    conn,
                    table,
                    pk_columns,
                    [
                        row
                        for row, key in zip(batch, keys, strict=True)
                        if _same_form(key) not in kept
                    ],
                    resolved_cache_ttl=reap_horizon,
                    now=fetched_at,
                )


async def replace_fetched(
    conn: Any,
    table: Any,
    pk_columns: list[str],
    *,
    selected: list[Any],
    batches: Callable[[], Iterable[list[dict]]],
    asked: list[tuple[Any, ...]],
    record: Any,
    recorded: list[tuple[str, str]],
    fetched_at: datetime,
    reap_horizon: int,
) -> list[tuple[Any, ...]]:
    """``store_connection._replace_fetched`` on a store written through SQLAlchemy, inside the
    caller's transaction: put the rows one fetch, begun at ``fetched_at``, returned (``batches``,
    read twice) in the place of the cached rows it asked for (``selected``, each a condition), or
    change nothing and answer the keys of those it did not return, which are to be ``asked`` for by
    key first: a fetch by one value never takes away a row that now holds another."""
    from sqlalchemy import or_, select

    from provisa.federation.materialize_exec import _ROW_CACHED_AT, lock_landing
    from provisa.federation.row_filter import record_fetched

    await lock_landing(conn, table)
    known = {_same_form(key) for key in asked}
    for batch in batches():
        known.update(_same_form(row.get(c) for c in pk_columns) for row in batch)
    pk = [table.c[c] for c in pk_columns]
    not_newer = table.c[_ROW_CACHED_AT] <= fetched_at
    left: dict[tuple[Any, ...], None] = {}
    for condition in selected:
        held = await conn.execute_core(select(*pk).where(condition).where(not_newer))
        rows = map(tuple, held.fetchall())
        left.update((key, None) for key in rows if _same_form(key) not in known)
    # A row with no key cannot be asked for by it: what the fetch returned stands for it.
    unasked = [key for key in left if None not in key]
    if unasked:
        return unasked
    for condition in selected:
        keyless = or_(*(c.is_(None) for c in pk))
        await conn.execute_core(table.delete().where(condition).where(keyless).where(not_newer))
    await _tombstone_keys(conn, table, pk_columns, asked, fetched_at)
    for batch in batches():
        await _land_unless_newer(
            conn, table, pk_columns, batch, fetched_at=fetched_at, reap_horizon=reap_horizon
        )
    await record_fetched(conn, record, recorded, fetched_at)
    return []


async def land_whole(
    state: Any,
    loader: Any,
    source: Any,
    table: Any,
    pk_columns: list[str],
    land: Callable[[list[Any], list[tuple[Any, ...]]], Awaitable[list[tuple[Any, ...]]]],
    *,
    asked: list[tuple[Any, ...]],
) -> None:
    """Land a fetch with ``land(refetched, asked)``, which changes nothing and answers the keys of
    the cached rows the fetch did not return while there are any (REQ-1865): each may hold another
    value now, which another record counts on, so the source is asked for it by key -- with no lock
    of the store held -- and the fetch is landed with what it says. ``refetched`` are Arrow tables,
    ``asked`` every key asked for by itself so far."""
    from provisa.api.org_runtime import refuse_moved
    from provisa.core import request_deadline
    from provisa.federation.region_rows import admit_rows, fetch_predicate

    async def landed() -> list[tuple[Any, ...]]:
        with source_errors(of_a_role=True):  # REQ-2087
            return await land(refetched, asked)

    refetched: list[Any] = []
    while left := await landed():
        request_deadline.check()
        rows = await loader.load_keys_arrow(
            source, table, pk_columns, left, admit=fetch_predicate(state, table)
        )
        refuse_moved(state, [source.id])  # REQ-1914: its rows of another place are not kept
        refetched.append(admit_rows(state, table, rows))
        asked = [*asked, *left]


def _join_key_column(join: Any, target_alias: str) -> tuple[str, Any] | None:
    """For a ``JOIN ... ON target.col = other_expr`` (or reversed) equality, return
    ``(target_col_name, other_side_expr)`` -- ``None`` for anything else (composite ON, a
    non-equality, an OR, a literal on either side): never guessed. Such a join does not bind the
    table (REQ-1915): planning refuses the statement unless a key predicate binds it."""
    import sqlglot.expressions as exp

    on = join.args.get("on")
    if not isinstance(on, exp.EQ):
        return None
    left, right = on.left, on.right
    if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
        return None
    if left.table == target_alias and right.table != target_alias:
        return left.name, right
    if right.table == target_alias and left.table != target_alias:
        return right.name, left
    return None


def join_key_column(join: Any) -> tuple[str, Any] | None:
    """``_join_key_column`` for the item ``join`` reads, by its own alias, with the target's column
    named as its table's: a governed relation (REQ-039) is read as the table it reads, and its
    column as the table column it serves as it is. None when that column is masked or computed --
    its value is not the key's."""
    from provisa.compiler.governed_relation import read_through

    found = _join_key_column(join, join.this.alias_or_name)
    relation = read_through(join.this)
    if found is None or relation is None:
        return found
    physical = relation.column(found[0])
    return None if physical is None else (physical, found[1])


def _pushdown_alias(table: Any) -> str:
    """The probe's output column carrying a row-level table's join keys: named for the table's
    registered name, a plain identifier whatever its replica is called."""
    return f"__pushdown_{table.table_name}"


def resolve_landing_args_for(source: Any, table: Any, dialect: str | None) -> Any:
    from provisa.federation.residency import resolve_landing_args

    return resolve_landing_args(source, table, platform=dialect)


@dataclass(frozen=True)
class _PendingJoin:
    """A row-level table whose rows are not fetched yet, as :func:`_key_probe` reads it."""

    join: Any
    key: Any  #: the column it is joined to
    alias: str  #: the name to answer the key's values under
    numeric: bool  #: whether its own join column is a number
    same_type: Callable[[], bool]  #: whether both columns of the join are known to be of one type


def _compares_numbers(term: exp.Expr, own: set[tuple[str, str]], params: list[Any]) -> bool:
    """Whether ``term`` only compares the columns ``own`` (relation, column) with numbers, and so
    reads the same of any column equal to them, whatever its type."""
    import numbers

    import sqlglot.expressions as exp

    logic = (exp.And, exp.Or, exp.Not, exp.Paren, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
    parts = (*logic, exp.In, exp.Between, exp.Is, exp.Null, exp.Neg, exp.Identifier)

    def reads_number(node: Any) -> bool:
        if isinstance(node, exp.Column):
            return (node.table, node.name) in own
        if isinstance(node, exp.Literal):
            return not node.is_string
        if isinstance(node, exp.Parameter):
            at = node.this
            value = params[int(at.this) - 1] if isinstance(at, exp.Literal) else None
            return isinstance(value, numbers.Number) and not isinstance(value, bool)
        return isinstance(node, parts)

    return all(reads_number(node) for node in term.walk())


def _key_probe(
    select: exp.Select, pending: dict[str, _PendingJoin], params: list[Any]
) -> list[str]:
    """Make ``select``, a copy of a statement, ask for the join keys alone of the row-level tables
    ``pending`` (by replica), ``params`` the values it binds, and return the ones it asks for: each
    whose key is on a relation wholly here. A key on a table that is itself still pending, or
    joined after one, waits for the next pass: some of its rows may be cached already, and their
    keys are not all of them.

    Nothing of a pending table may be here yet, so nothing it would decide may hide a key: its
    join is an outer one, as is each later join on a column of it, and a condition that reads any
    of them is left out, with the statement's grouping, order and limit. A condition on the join
    column alone (``o.customer_id = 5``) is asked of the column it equals instead (``c.id = 5``),
    so it still narrows the keys, where it means the same there: the two are of one type, or it
    compares numbers (``o.code LIKE '5%'`` cannot be asked of a number equal to the code). What is left asks for no key too few; one too many is a fetch,
    and the statement itself still filters what it reads."""
    import sqlglot.expressions as exp

    from provisa.compiler.pk_bounds import _flatten_and

    absent: set[str] = set()
    #: An absent table's join column -> the column it equals. Not of an outer join, whose
    #: unmatched rows hold NULL there.
    equals: dict[tuple[str, str], Any] = {}
    joined_by: dict[tuple[str, str], _PendingJoin] = {}

    def as_equal(node: Any) -> Any:
        if isinstance(node, exp.Column) and (node.table, node.name) in equals:
            return equals[(node.table, node.name)].copy()
        return node

    def carried(term: Any) -> Any:
        own = {(c.table, c.name) for c in term.find_all(exp.Column)} & set(equals)
        if not own:
            return term
        same = all(joined_by[c].same_type() for c in own) or (
            all(joined_by[c].numeric for c in own) and _compares_numbers(term, own, params)
        )
        return term.copy().transform(as_equal) if same else term

    def reads_absent(node: Any) -> bool:
        # An unqualified column of the statement's own may be an absent table's.
        return node is not None and any(
            c.table in absent
            if c.table
            else bool(absent) and c.find_ancestor(exp.Select) in (None, select)
            for c in node.find_all(exp.Column)
        )

    for join in select.args.get("joins") or []:
        first = next((p for p in pending.values() if p.join is join), None)
        # USING and NATURAL name columns of the left side without saying whose: an absent table's
        # may be one of them.
        natural = (join.method or "").upper() == "NATURAL"
        merged = bool(absent) and (natural or bool(join.args.get("using")))
        if not first and not merged and not reads_absent(join):
            continue
        alias = join.this.alias_or_name
        side = (join.side or "").upper()
        on = _join_key_column(join, alias) if first and not side else None
        if first and on is not None:
            equals[(alias, on[0])] = on[1].copy()
            joined_by[(alias, on[0])] = first
        absent.add(alias)
        if first or side != "FULL":
            join.set("side", "FULL" if side == "RIGHT" and not first else "LEFT")
            join.set("kind", None)
        if join.args.get("on") is None and not join.args.get("using") and not natural:
            join.set("on", exp.true())  # a cross join, or one on a value it takes from the left
    where = select.args.get("where")
    if where is not None:
        terms = [carried(c) for c in _flatten_and(where.this)]
        kept = [c for c in terms if not reads_absent(c)]
        select.set("where", exp.Where(this=exp.and_(*kept)) if kept else None)
    for clause in ("group", "having", "qualify", "windows", "order", "limit", "offset", "locks"):
        select.set(clause, None)
    asked = {
        name: exp.alias_(p.key.copy(), p.alias)
        for name, p in pending.items()
        if not reads_absent(p.key)
    }
    select.set("expressions", list(asked.values()))
    select.set("distinct", exp.Distinct())
    return list(asked)


def _pending_join(
    select: exp.Select,
    join: Any,
    key: Any,
    table: Any,
    column: str,
    registered: Callable[[str], list[Any]],
) -> _PendingJoin:
    """``join`` of ``select``, which reads the row-level ``table`` by its ``column``, joined to
    ``key``. ``registered`` gives the registered tables a name of the statement may be of: the
    type of ``key`` is known where each of them holds the column at one type."""
    from provisa.compiler.aggregate_gen import _is_numeric
    from provisa.compiler.governed_relation import base_table, read_through

    own = next(c.data_type for c in table.columns if c.name == column)

    def same_type() -> bool:
        items = [select.args["from_"].this, *(j.this for j in select.args.get("joins") or [])]
        item = next((i for i in items if i.alias_or_name == key.table), None)
        read = base_table(item)
        if read is None:
            return False
        relation = read_through(item)
        name = key.name if relation is None else relation.column(key.name)
        types = {
            next((c.data_type for c in t.columns if c.name == name), None)
            for t in registered(read.name)
        }
        return own is not None and types == {own}

    alias = _pushdown_alias(table)
    return _PendingJoin(join, key, alias, own is not None and _is_numeric(own), same_type)


def _probe_values(probe: exp.Expr, params: list[Any]) -> list[Any]:
    """The values ``probe`` binds, its parameters numbered anew from ``$1``: a condition left out
    of it (:func:`_key_probe`) may have taken one, and a driver refuses a value no parameter
    takes."""
    import sqlglot.expressions as exp

    bound = [p for p in probe.find_all(exp.Parameter) if isinstance(p.this, exp.Literal)]
    kept = sorted({int(p.this.this) for p in bound})
    if len(kept) == len(params):
        return params
    renumbered = {n: at for at, n in enumerate(kept, start=1)}
    for p in bound:
        p.set("this", exp.Literal.number(renumbered[int(p.this.this)]))
    return [params[n - 1] for n in kept]


async def pushdown_row_materialize(
    state: Any,
    physical: exp.Expr,
    params: list[Any] | None = None,
    *,
    reader_role: str | None,
) -> set[str]:
    """REQ-1865 key pushdown: land exactly the rows a JOIN-reached row_materialize table needs,
    without a full-table land, and without hand-walking the join graph symbolically.

    Mechanism: ask the engine for the join keys the statement's other tables hold
    (:func:`_key_probe`: the statement's own joins and conditions, less what the rows not fetched
    yet would decide). The target table's own join column, read off the OTHER (real) side of the
    row, IS the actual key set -- no symbolic propagation. Fetch and land the rows of those keys,
    then the caller's already-scheduled REAL (unmodified) query runs normally afterward and finds
    the rows it needs.

    Iterates (bounded by the number of pending tables) because a later hop's connecting column may
    itself live on a table only resolved by an earlier pushdown pass in THIS SAME call (e.g.
    bench_product_node's join key lives on bench_contains_edge, which is itself unresolved on the
    first pass) -- each pass reverts any table landed in a prior pass back to its original join
    kind, so a real (not NULL) value flows through for the next pass's still-pending tables.

    A key whose rows are held and fresh is dropped before the fetch, so a repeat query with the
    same key set does zero live-source work, and a query mixing fresh and new/stale keys fetches
    only the reduced subset. Where the join is on the table's primary key, the cached row says so.
    On any other column a cached row says nothing of the other rows holding its value (order 42,
    read by its key, is not every order of customer 5), so what says so is the record that every
    row of the value was fetched, and when (``row_filter.value_fetch``), judged by its TTL alone.

    Never guesses: a table whose join key can't be read from a single column-to-column ON
    equality (``_join_key_column`` returns None) is left off this pass. REQ-1915: planning
    (``pgwire._pipeline._pk_bounds_inputs``) counts a table as bound by pushdown only under the
    conditions this function acts on, and refuses a statement that binds it no other way, so a
    table left off here is one a key predicate bound and ``ensure_rows_resident`` fetched.

    ``physical`` is the statement's physical tree (``EngineRuntime.physical_tree``), not changed;
    each probe is written from a copy of it (REQ-913).

    ``params`` is the statement's own bind-parameter values, ``$1`` first -- REQUIRED whenever
    ``physical`` still carries a ``$N`` parameter (Bolt/Cypher-transport: the predicate value is
    never inlined, unlike the SQL-transport's own literal-inlined text). The probe runs the
    statement's own conditions, parameter included, bound by the engine's driver --
    without binding it, an unbound ``$N`` compares as NULL and the WHERE clause never matches,
    silently returning zero rows for every statement using a bound parameter. Confirmed live: a
    Bolt query for a customer with real, confirmed data (12 rows via the SQL transport's literal-
    inlined equivalent) returned zero rows over Bolt until this was threaded through."""
    import sqlglot.expressions as exp

    from provisa.events.app_wiring import (
        build_adapter_loaders,
        build_keyed_adapter_loaders,
        build_keyed_arrow_loaders,
    )
    from provisa.api.org_runtime import refuse_moved
    from provisa.events.source_loader import SourceRowLoader
    from provisa.federation.registry_view import registered_sources, registered_tables

    engine = getattr(state, "federation_engine", None)
    backend = getattr(getattr(engine, "engine", None), "backend", None)
    if engine is None or backend is None:
        return set()

    row_level = await active_row_materialize_tables(state)
    if not row_level:
        return set()
    # REQ-1912: ``physical`` addresses a row-level table at its replica, so a join is matched
    # to its table by the replica's name.
    tables_by_name = {
        row_cache_address(
            state,
            backend,
            source_id=t.source_id,
            schema_name=t.schema_name,
            table_name=t.table_name,
            version=row_cache_version(state, t.source_id),
        ).table: t
        for t in row_level
    }
    sources_by_id = {s.id: s for s in await registered_sources(state)}

    from provisa.transpiler.pg_forms_geometric import RoutinesHead

    # REQ-913: Trino's physical tree is its statement under the writer node that writes the
    # routines it calls (``Backend.lower_physical``); the joins are the statement's, and each probe
    # keeps the head so the routines it calls are written with it.
    headed = isinstance(physical, RoutinesHead)
    tree = physical.this if headed else physical
    if not isinstance(tree, exp.Select):
        return set()

    from provisa.compiler.governed_relation import base_table

    def joined(join: Any) -> str:
        read = base_table(join.this)  # REQ-039: a governed relation is read as its table
        return read.name if read is not None else ""

    # The statement's own joins: one inside a subquery or a CTE reads relations the probe's SELECT
    # does not, and planning never counts it as bound by pushdown.
    own_joins = tree.args.get("joins") or []
    all_joins = {joined(j): j for j in own_joins if joined(j) in tables_by_name}
    if not all_joins:
        return set()

    # The probe reads every row-level replica the statement names, the pending ones LEFT-joined:
    # each must exist before it is read, empty when nothing has landed it yet. On a cold store a
    # replica reached only through a join had no table at all (ensure_rows_resident creates only
    # the ones a key predicate binds), and the probe failed with "Table ... does not exist" --
    # live on the bench, cypher_cross_engine on DuckDB (bench_placed_edge).
    cache_tables: dict[str, Any] = {}
    for name in sorted({t.name for t in tree.find_all(exp.Table)} & set(tables_by_name)):
        table = tables_by_name[name]
        source = sources_by_id.get(table.source_id)
        if source is None:
            raise LookupError(
                f"{table.table_name}: row-level replica's source {table.source_id!r} is not registered"
            )
        address = row_cache_address(
            state,
            backend,
            source_id=source.id,
            schema_name=table.schema_name,
            table_name=table.table_name,
            version=row_cache_version(state, source.id),
        )
        cache_tables[name] = await _ensure_row_cache_table(
            engine,
            backend,
            state,
            address.schema,
            address.table,
            resolve_landing_args_for(source, table, backend.dialect).columns,
        )

    registered = await registered_tables(state)

    def names_of(name: str) -> list[Any]:
        # A table stands in the physical tree at its own name, or at its replica's.
        return [
            t
            for t in registered
            if name == t.table_name
            or name
            == backend.replica_address(
                state,
                source_id=t.source_id,
                schema_name=t.schema_name,
                table_name=t.table_name,
            ).table
        ]

    landed_this_call: set[str] = set()
    keyless: set[str] = set()  # asked for, and joined to no value: nothing to fetch
    remaining = set(all_joins)
    loader = SourceRowLoader(
        engine,
        adapter_loaders=build_adapter_loaders(state, engine),
        keyed_adapter_loaders=build_keyed_adapter_loaders(state, engine),
        keyed_arrow_loaders=build_keyed_arrow_loaders(engine),
    )

    for _pass in range(len(all_joins)):
        still_pending = {name for name in remaining if name not in landed_this_call | keyless}
        if not still_pending:
            break

        pass_tree = tree.copy()
        probe_tree = RoutinesHead(this=pass_tree) if headed else pass_tree
        joins_by_name = {joined(j): j for j in pass_tree.args.get("joins") or []}
        key_cols: dict[str, tuple[str, Any]] = {}
        skip: set[str] = set()
        for name in still_pending:
            # _join_key_column matches against the join's OWN alias (e.g. "ce"), not the bare
            # table name ("bench_contains_edge") -- an aliased join's ON-condition columns are
            # always alias-qualified, never re-qualified back to the physical table name.
            kc = join_key_column(joins_by_name[name])
            keyed = [c for c in tables_by_name[name].columns if c.is_primary_key]
            if kc is None or len(keyed) != 1:
                skip.add(name)  # never guessed -- bound by a key predicate (REQ-1915)
                continue
            key_cols[name] = kc
        for name in skip:
            still_pending.discard(name)
        if not still_pending:
            break

        asked = _key_probe(
            pass_tree,
            {
                name: _pending_join(
                    pass_tree,
                    joins_by_name[name],
                    other_expr,
                    tables_by_name[name],
                    target_col,
                    names_of,
                )
                for name, (target_col, other_expr) in key_cols.items()
            },
            params or [],
        )
        if not asked:
            break
        # A failed probe propagates, same as a failed keyed fetch below: breaking out left every
        # pending table unlanded with no error surfaced.
        probe = engine.bound(probe_tree, _probe_values(pass_tree, params or []))
        result = await engine.execute_engine(
            probe, authorization=system_auth("row replication", probe.text)
        )

        made_progress = False
        for name in asked:
            target_col, _ = key_cols[name]
            alias = _pushdown_alias(tables_by_name[name])
            if alias not in result.column_names:
                continue
            idx = result.column_names.index(alias)
            values = sorted({row[idx] for row in result.rows if row[idx] is not None})
            if not values:
                keyless.add(name)
                made_progress = True
                continue
            table = tables_by_name[name]
            source = sources_by_id.get(table.source_id)
            if source is None:
                continue
            real_pk = next(c.name for c in table.columns if c.is_primary_key)
            args = resolve_landing_args_for(source, table, backend.dialect)
            reader_ttl, reap_horizon = _row_cache_ttls(table, source, reader_role)
            address = row_cache_address(
                state,
                backend,
                source_id=source.id,
                schema_name=table.schema_name,
                table_name=table.table_name,
                version=row_cache_version(state, source.id),
            )
            schema, cache_name = address.schema, address.table
            now = datetime.now(UTC)
            whole: dict[Any, tuple[str, str]] = {}
            if target_col == real_pk:
                _table, held = await _ensure_and_read_row_cache(
                    engine,
                    backend,
                    state,
                    schema,
                    cache_name,
                    args.columns,
                    [target_col],
                    [(v,) for v in values],
                )
                follows = _rows_follow_changes(table, source)
                stale_or_missing = [
                    v
                    for v in values
                    if (v,) not in held or _row_stale(held[(v,)], now, reader_ttl, follows)
                ]
            else:
                # REQ-1865: only the record that every row holding the value was fetched says it
                # is served from the cache; a row of it cached by its key, or by another filter,
                # says nothing of the others.
                from provisa.federation.row_filter import filters_fetched_at, value_fetch

                whole = {v: value_fetch(target_col, v) for v in values}
                recorded = await filters_fetched_at(
                    state,
                    backend,
                    engine,
                    schema,
                    cache_name,
                    [digest for digest, _ in whole.values()],
                )
                stale_or_missing = [
                    v
                    for v, (digest, _) in whole.items()
                    if digest not in recorded or _row_stale(recorded[digest], now, reader_ttl)
                ]
            if not stale_or_missing:
                landed_this_call.add(name)
                made_progress = True
                continue
            # A failed keyed fetch propagates: swallowing it left the table unlanded and the
            # query answered from whatever the row cache already held -- confirmed live,
            # large_federated_join returned 3030 rows instead of ~3.03M with no error.
            # REQ-1921/1922: only what this region's administrator may keep is landed here — asked
            # of the source where its fetch takes a predicate, and judged after the fetch always.
            from provisa.federation.region_rows import admit_rows, fetch_predicate

            fetched = await loader.load_keys_arrow(
                source,
                table,
                [target_col],
                [(v,) for v in stale_or_missing],
                admit=fetch_predicate(state, table),
            )
            refuse_moved(state, [source.id])  # REQ-1914: its rows of another place are not kept
            fetched = admit_rows(state, table, fetched)
            await land_whole(
                state,
                loader,
                source,
                table,
                [real_pk],
                functools.partial(
                    _land_joined_rows,
                    engine,
                    backend,
                    state,
                    schema,
                    cache_name,
                    cache_tables[name],
                    [real_pk],
                    args.columns,
                    fetched,
                    by=target_col,
                    values=stale_or_missing,
                    recorded=[whole[v] for v in stale_or_missing] if whole else [],
                    fetched_at=now,
                    reap_horizon=reap_horizon,
                ),
                asked=[] if whole else [(v,) for v in stale_or_missing],
            )
            landed_this_call.add(name)
            made_progress = True

        if not made_progress:
            break

    return landed_this_call


def _is_duckdb_store(backend: Any, state: Any) -> bool:
    """True when the replica STORE is an embedded DuckDB file, reached through the store broker.
    The engine's dialect does not say so: a DuckDB engine may keep its replicas in Postgres, and
    then the row cache goes through the store write face like any other engine's."""
    if getattr(backend, "dialect", None) != "duckdb":
        return False
    return _duckdb_runtime(backend, state)._store_is_duckdb()


def _duckdb_runtime(backend: Any, state: Any) -> Any:
    """The live ``DuckDBFederationRuntime`` behind ``backend`` (a ``NativeEngineBackend``) -- the
    object that actually holds the engine's single DuckDB file connection (REQ-989)."""
    return backend._runtime_for(state)


async def _ensure_row_cache_table(
    engine: Any, backend: Any, state: Any, schema: str, name: str, columns: list[tuple[str, str]]
) -> Any:
    """CREATE SCHEMA/TABLE IF NOT EXISTS for a row-materialize cache table, dispatching to DuckDB's
    single-writer native connection (REQ-989) when the store is DuckDB -- ``store_writer.
    store_connection``'s async SQLAlchemy path has no async DuckDB driver at all (confirmed live:
    crashed every row-materialize write on this engine). Returns the SQLAlchemy ``Table`` object for
    the generic (non-DuckDB) path's later ``land_rows``/``_read_cached`` calls, or ``None`` for the
    DuckDB path (those calls are dispatched separately, see ``_read_row_cache``/``_land_row_cache``/
    ``_tombstone_row_cache`` below)."""
    from provisa.federation.materialize_exec import (
        _ROW_CACHED_AT,
        _ROW_EXPIRES_AT,
        build_row_cache_table,
    )

    if _is_duckdb_store(backend, state):
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        full_columns = list(columns) + [
            (_ROW_CACHED_AT, "timestamp"),
            (_ROW_EXPIRES_AT, "timestamp"),
        ]
        runtime._store_broker.ensure_row_cache_table(schema, name, full_columns)
        return None

    from provisa.core.database import bounded_connection
    from provisa.core.db import add_missing_columns
    from provisa.federation import store_writer
    from sqlalchemy.schema import CreateSchema

    dsn = engine.engine.materialize_store()
    store = store_writer.shared_store(dsn)
    signature = (backend.dialect, tuple(columns))
    ensured = store.ensured.get((schema, name))
    if ensured is not None and ensured[0] == signature:
        return ensured[1]
    cache_table = build_row_cache_table(schema, name, columns, (), dialect_name=backend.dialect)
    from provisa.federation.replica_guard import require_store_replica_table

    async with store_writer.shared_store_connection(dsn) as conn:
        if schema and conn.capabilities.schemas:
            await conn.execute_core(CreateSchema(schema, if_not_exists=True))
        await require_store_replica_table(conn, schema, name, action="write the row-level replica")
    # Additive reconcile (REQ-828 pattern, same as add_missing_columns's other callers): a cache
    # table already landed at this name by an OLDER row-materialize schema (missing the cache's
    # own _row_cached_at/_row_expires_at bookkeeping columns) never gets those columns from
    # CREATE TABLE IF NOT EXISTS alone -- confirmed live (UndefinedColumnError on _row_expires_at
    # against a table created before that column existed). ``add_missing_columns`` also creates
    # the table outright when absent, so this replaces the old CreateTable-only step entirely.
    with bounded_connection(store.db.engine, begin=True) as raw_conn:
        _drop_resized_cache(raw_conn, schema, name, columns)
        add_missing_columns(raw_conn, [cache_table], schema)
    # The schema and table were made over the store's own connection; an engine that reads the
    # store through an attach of its own caches the store's catalog, and its read of a schema or
    # table made since fails "schema ... does not exist" (a DuckDB engine on a PostgreSQL store:
    # the first keyed read of a source at a new version, REQ-1914). Made readable there before
    # any statement reads it, as a replica build's table is (``replica_parties``).
    await backend.after_replica_swap(state)
    # Recorded once ensured: a cold keyed read whose table already matches skips the schema/guard
    # round trip and the reflection (``add_missing_columns``, which also takes the schema's
    # advisory lock on PostgreSQL). A different column signature re-ensures; Provisa's own DDL on
    # the table forgets it (``store_writer.forget_ensured``), and a statement that fails against
    # it forgets it too (``_row_cache_connection``), so the next read re-ensures a table changed
    # or dropped since.
    store.ensured[(schema, name)] = (signature, cache_table)
    return cache_table


def _drop_resized_cache(
    raw_conn: Any, schema: str, name: str, columns: list[tuple[str, str]]
) -> None:
    """Drop a row cache that holds a decimal at another size than declared (REQ-826), with the
    record of what was fetched into it: its rows were rounded, and each is fetched again when
    a statement next asks for it. The record of one that is not there is dropped too."""
    from sqlalchemy import MetaData, Table, inspect
    from sqlalchemy.schema import DropTable
    from sqlalchemy.sql.elements import quoted_name

    from provisa.federation.replica_decimals import reflected_resized
    from provisa.federation.store_connection import filter_record_table

    # A cache dropped behind Provisa leaves its record, which would say its rows are still here.
    held = inspect(raw_conn).has_table(name, schema=schema or None)
    if held and not reflected_resized(raw_conn, schema or None, name, columns):
        return
    for dropped in (name, filter_record_table(name)):
        table = Table(quoted_name(dropped, quote=True), MetaData(), schema=schema or None)
        raw_conn.execute(DropTable(table, if_exists=True))


@asynccontextmanager
async def _row_cache_connection(dsn: str, schema: str, name: str) -> AsyncGenerator[Any]:
    """A pooled store connection for a statement against the row-cache table ``schema.name``;
    when the statement fails, the table's ensured entry is forgotten and the error raised."""
    from provisa.federation import store_writer

    try:
        async with store_writer.shared_store_connection(dsn) as conn:
            yield conn
    except BaseException:
        store_writer.shared_store(dsn).ensured.pop((schema, name), None)
        raise


async def _ensure_and_read_row_cache(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
) -> tuple[Any, dict[tuple[Any, ...], Any]]:
    """Ensure the cache table's columns and read it back. On DuckDB, does both under ONE lock
    hold (REQ-1901, ``_SyncedStore.ensure_and_read_row_cache``) to close the multi-worker race
    window a separate ensure-then-read leaves open: another worker's ordinary whole-table
    materialize land can recreate this same table (without the cache's bookkeeping columns) in
    the gap between the two calls, so the read that follows hits a table the ensure step just
    fixed and now finds broken again -- confirmed live under a real 8-worker benchmark run. The
    generic (non-DuckDB) path has no single-writer lock to hold across two round trips, so it
    simply sequences the existing two steps."""
    if _is_duckdb_store(backend, state):
        from provisa.federation.materialize_exec import _ROW_CACHED_AT, _ROW_EXPIRES_AT

        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        full_columns = list(columns) + [
            (_ROW_CACHED_AT, "timestamp"),
            (_ROW_EXPIRES_AT, "timestamp"),
        ]
        cached = runtime._store_broker.ensure_and_read_row_cache(
            schema, name, full_columns, pk_columns, keys
        )
        return None, cached
    from sqlalchemy import make_url
    from sqlalchemy.exc import DBAPIError

    from provisa.federation.store_writer import missing_table_or_column

    cache_table = await _ensure_row_cache_table(engine, backend, state, schema, name, columns)
    try:
        cached = await _read_row_cache(
            engine, backend, state, schema, name, cache_table, pk_columns, keys
        )
    except DBAPIError as exc:
        # The ensure step itself, not a fallback: the table recorded as ensured was dropped, or
        # lost a column, behind every path that forgets it (``store_writer.forget_ensured``) --
        # an operator's DROP, another process's reconcile. ``_row_cache_connection`` forgot it as
        # the read failed, so it is ensured again and read once more. Any other error, or the
        # same one again, is raised as it is.
        dsn = engine.engine.materialize_store()
        if not missing_table_or_column(exc, make_url(dsn).get_backend_name()):
            raise
        cache_table = await _ensure_row_cache_table(engine, backend, state, schema, name, columns)
        cached = await _read_row_cache(
            engine, backend, state, schema, name, cache_table, pk_columns, keys
        )
    return cache_table, cached


async def _read_row_cache(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    cache_table: Any,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
) -> dict[tuple[Any, ...], Any]:
    if _is_duckdb_store(backend, state):
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        return runtime._store_broker.read_row_cache(schema, name, pk_columns, keys)
    dsn = engine.engine.materialize_store()
    async with _row_cache_connection(dsn, schema, name) as conn:
        return await _read_cached(conn, cache_table, pk_columns, keys)


async def _land_joined_rows(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    cache_table: Any,
    pk_columns: list[str],
    columns: list[tuple[str, str]],
    data: Any,
    refetched: list[Any],
    asked: list[tuple[Any, ...]],
    *,
    by: str,
    values: list[Any],
    recorded: list[tuple[str, str]],
    fetched_at: datetime,
    reap_horizon: int,
) -> list[tuple[Any, ...]]:
    """Land the rows a join's fetch returned (``data``, Arrow) for ``values`` of the column ``by``,
    in ONE store transaction (REQ-1865), or change nothing and answer the keys of the cached rows
    holding one of the values that it did not return. :func:`land_whole` asks for those by key:
    ``asked``, with ``refetched`` the rows the source has of them. One the source no longer has
    goes, the fetched rows are upserted by ``pk_columns``, stamped landed at ``fetched_at`` and
    reapable after ``reap_horizon``, the longest TTL any reader accepts (REQ-1907), and each of ``recorded``
    (``row_filter.value_fetch``) is recorded as fetched whole. On a DuckDB store the rows stay
    columnar, never per-row events (~3M keyed rows spent ~45s as Python rows live). A declared
    column the fetch did not return lands NULL. Stamps are naive UTC: the DuckDB store's TIMESTAMP
    carries no zone and every reader treats it as UTC."""
    if _is_duckdb_store(backend, state):
        from provisa.federation.materialize_exec import _ROW_CACHED_AT, _ROW_EXPIRES_AT

        full = list(columns) + [(_ROW_CACHED_AT, "timestamp"), (_ROW_EXPIRES_AT, "timestamp")]
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        return runtime._store_broker.replace_joined_rows(
            schema,
            name,
            full,
            pk_columns,
            by=by,
            values=values,
            parts=[
                stamped_rows(part, columns, fetched_at, reap_horizon) for part in (data, *refetched)
            ],
            asked=asked,
            recorded=recorded,
            fetched_at=fetched_at.replace(tzinfo=None),
        )
    from provisa.federation.materialize_exec import LAND_BATCH_ROWS
    from provisa.federation.replica_guard import require_store_replica_table
    from provisa.federation.row_filter import (
        _ensure_record_table,
        _record_table,
        _store_dialect,
    )

    dsn = engine.engine.materialize_store()
    record = _record_table(schema, name, _store_dialect(dsn))
    async with _row_cache_connection(dsn, schema, name) as conn:
        await require_store_replica_table(conn, schema, name, action="write the row-level replica")
        async with conn.transaction():
            await _ensure_record_table(conn, schema, record)
            rows = [part.to_pylist() for part in (data, *refetched)]
            return await replace_fetched(
                conn,
                cache_table,
                pk_columns,
                selected=[
                    cache_table.c[by].in_(values[start : start + LAND_BATCH_ROWS])
                    for start in range(0, len(values), LAND_BATCH_ROWS)
                ],
                batches=lambda: rows,
                asked=asked,
                record=record,
                recorded=recorded,
                fetched_at=fetched_at,
                reap_horizon=reap_horizon,
            )


def stamped_rows(
    rows: Any, columns: list[tuple[str, str]], fetched_at: datetime, reap_horizon: int
) -> Any:
    """The Arrow table or batch ``rows`` with the replica's own columns in order (a declared column the
    source did not return lands NULL) and the row cache's stamps: landed at ``fetched_at``,
    reapable after ``reap_horizon``."""
    import pyarrow as pa

    from provisa.core.cache_ttl import expires_after
    from provisa.federation.materialize_exec import _ROW_CACHED_AT, _ROW_EXPIRES_AT

    n = rows.num_rows
    landed_at = fetched_at.replace(tzinfo=None)
    stamp = pa.timestamp("us")
    names = rows.schema.names
    arrays = [rows.column(names.index(c)) if c in names else pa.nulls(n) for c, _ in columns]
    arrays += [
        pa.array([landed_at] * n, stamp),
        pa.array([expires_after(landed_at, reap_horizon)] * n, stamp),  # REQ-2031: -1 never
    ]
    return type(rows).from_arrays(
        arrays, names=[c for c, _ in columns] + [_ROW_CACHED_AT, _ROW_EXPIRES_AT]
    )


async def reap_row_cache(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    *,
    node: str,
    landed_before: datetime,
    expired_before: datetime,
    batch_size: int,
) -> int:
    """Delete the row cache's rows that landed before ``landed_before`` and expired before
    ``expired_before``, with every record of a fetch made before ``landed_before``
    (REQ-1865): the records first, so rows that are gone are never taken as fetched, whatever TTL
    is set next. Returns the rows deleted; 0 for a cache nothing was ever fetched into. A DuckDB
    store does it in one statement each; any other in batches of ``batch_size``, each under its
    rows' locks. The DELETE carries the condition itself: a join's fetch takes no row lock, and a
    row it landed again since is kept."""
    if _is_duckdb_store(backend, state):
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        return runtime._store_broker.reap_row_cache(
            schema,
            name,
            landed_before=landed_before.replace(tzinfo=None),
            expired_before=expired_before.replace(tzinfo=None),
        )
    from contextlib import AsyncExitStack

    from sqlalchemy import and_, select, tuple_

    from provisa.events.row_lock import row_lock
    from provisa.federation.materialize_exec import (
        _ROW_CACHED_AT,
        _ROW_EXPIRES_AT,
        build_row_cache_table,
    )
    from provisa.federation.row_filter import _record_table, _store_dialect

    dsn = engine.engine.materialize_store()
    table = build_row_cache_table(schema, name, columns, pk_columns, dialect_name=backend.dialect)
    record = _record_table(schema, name, _store_dialect(dsn))
    async with _row_cache_connection(dsn, schema, name) as conn:
        if not await conn.has_table(name, schema or None):
            return 0
        if await conn.has_table(record.name, schema or None):
            await conn.execute_core(record.delete().where(record.c.fetched_at < landed_before))
    old = and_(table.c[_ROW_CACHED_AT] < landed_before, table.c[_ROW_EXPIRES_AT] < expired_before)
    pk = [table.c[c] for c in pk_columns]
    deleted = 0
    while True:
        async with _row_cache_connection(dsn, schema, name) as conn:
            found = await conn.execute_core(select(*pk).where(old).limit(batch_size))
            keys = [tuple(row) for row in found.fetchall()]
        if not keys:
            return deleted
        async with AsyncExitStack() as held:
            for key in sorted(keys):
                await held.enter_async_context(row_lock(node, key))
            named = pk[0].in_([k[0] for k in keys]) if len(pk) == 1 else tuple_(*pk).in_(keys)
            async with _row_cache_connection(dsn, schema, name) as conn:
                gone = await conn.execute_core(table.delete().where(and_(named, old)))
        deleted += gone.rowcount
        if len(keys) < batch_size:
            return deleted


async def _land_row_cache(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    cache_table: Any,
    pk_columns: list[str],
    columns: list[tuple[str, str]],
    rows: list[dict],
    reap_horizon: int,
    fetched_at: datetime,
) -> None:
    """Upsert the rows a fetch begun at ``fetched_at`` returned, stamped landed then and
    ``_row_expires_at`` ``reap_horizon`` later (the reaper's horizon; freshness is judged per reader
    off ``_row_cached_at``, REQ-1907). A row landed by a fetch begun after it is left as it is."""
    if not rows:
        return
    with source_errors(of_a_role=True):  # REQ-2087
        if _is_duckdb_store(backend, state):
            from provisa.federation.materialize_exec import (
                _ROW_CACHED_AT,
                _ROW_EXPIRES_AT,
                _UpsertEvent,
            )

            runtime = _duckdb_runtime(backend, state)
            runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
            from provisa.core.cache_ttl import expires_after

            # Naive UTC: a stamp with a zone is stored in the zone of the machine the store is on, and
            # read back as UTC it would be hours old, or hours ahead.
            now = fetched_at.replace(tzinfo=None)
            expires_at = expires_after(now, reap_horizon)  # REQ-2031: -1 never
            stamped = [{**r, _ROW_CACHED_AT: now, _ROW_EXPIRES_AT: expires_at} for r in rows]
            full_columns = list(columns) + [
                (_ROW_CACHED_AT, "timestamp"),
                (_ROW_EXPIRES_AT, "timestamp"),
            ]
            runtime._store_broker.apply_cdc(
                schema, name, full_columns, pk_columns, [_UpsertEvent(r) for r in stamped]
            )
            return
        dsn = engine.engine.materialize_store()
        from provisa.federation.replica_guard import require_store_replica_table

        async with _row_cache_connection(dsn, schema, name) as conn:
            await require_store_replica_table(
                conn, schema, name, action="write the row-level replica"
            )
            await _land_unless_newer(
                conn,
                cache_table,
                pk_columns,
                rows,
                fetched_at=fetched_at,
                reap_horizon=reap_horizon,
            )


async def _tombstone_row_cache(
    engine: Any,
    backend: Any,
    state: Any,
    schema: str,
    name: str,
    cache_table: Any,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
    fetched_at: datetime,
) -> None:
    if not keys:
        return
    if _is_duckdb_store(backend, state):
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()  # REQ-1901: resolves runtime._store_broker
        runtime._store_broker.tombstone_row_cache(
            schema, name, pk_columns, keys, fetched_at.replace(tzinfo=None)
        )
        return
    dsn = engine.engine.materialize_store()
    from provisa.federation.replica_guard import require_store_replica_table

    async with _row_cache_connection(dsn, schema, name) as conn:
        await require_store_replica_table(conn, schema, name, action="write the row-level replica")
        await _tombstone_keys(conn, cache_table, pk_columns, keys, fetched_at)


async def ensure_rows_resident(
    state: Any, pk_bounds: Iterable[Any], *, reader_role: str | None, force: bool = False
) -> list[tuple[str, str, int]]:
    """Serve exactly the rows ``pk_bounds`` names from the row cache, fetching from source only the
    missing/stale ones (REQ-1865). A ``FilterBound`` (REQ-1915, a non-key filter) is served by
    ``row_filter.ensure_filtered_rows_resident``. Returns (source_id, table_name, n_rows_fetched) per bound
    touched. A no-op for a bound with no values (``extract_pk_bounds`` already filters those out) or
    when the named table is not ``row_materialize`` (defensive: a stale/mismatched bound is just
    skipped, since the compiler is the sole authority on which tables qualify). ``force=True`` (used
    only by the CDC background-refresh caller, section 5/6b) treats every ALREADY-CACHED key in the
    bound as stale regardless of its age, without ever adding a key that isn't already cached --
    the one behavioral difference between a query-driven call and a CDC-driven one.

    A cached row is fresh for ``reader_role`` while its landed-at stamp (``_row_cached_at``) is
    within the reader's effective TTL on the table, max(cache_ttl, role_ttl(role)) (REQ-1907)."""
    from contextlib import AsyncExitStack

    from provisa.events.app_wiring import build_adapter_loaders, build_keyed_adapter_loaders
    from provisa.events.row_lock import row_lock
    from provisa.api.org_runtime import refuse_moved
    from provisa.events.source_loader import SourceRowLoader
    from provisa.federation.registry_view import registered_sources
    from provisa.federation.residency import resolve_landing_args

    from provisa.compiler.pk_bounds import FilterBound

    every = list(pk_bounds)
    # REQ-1915: a read through a filter that is not a key is served by its own path.
    filters = [b for b in every if isinstance(b, FilterBound)]
    bounds = [b for b in every if not isinstance(b, FilterBound) and b.values]
    results: list[tuple[str, str, int]] = []
    if filters:
        from provisa.federation.row_filter import ensure_filtered_rows_resident

        results += await ensure_filtered_rows_resident(state, filters, reader_role=reader_role)
    if not bounds:
        return results
    engine = getattr(state, "federation_engine", None)
    backend = getattr(getattr(engine, "engine", None), "backend", None)
    if engine is None or backend is None:
        return results

    sources_by_id = {s.id: s for s in await registered_sources(state)}
    # The tables row-level applies to here — the one selector every row-level consumer shares.
    tables_by_name = {t.table_name: t for t in await active_row_materialize_tables(state)}
    loader = SourceRowLoader(
        engine,
        adapter_loaders=build_adapter_loaders(state, engine),
        keyed_adapter_loaders=build_keyed_adapter_loaders(state, engine),
    )

    now = datetime.now(UTC)

    for bound in bounds:
        table = tables_by_name.get(bound.table_name)
        if table is None:
            continue
        source = sources_by_id.get(bound.source_id)
        if source is None:
            continue

        args = resolve_landing_args(source, table, platform=backend.dialect)
        reader_ttl, reap_horizon = _row_cache_ttls(table, source, reader_role)
        change_fed = _rows_follow_changes(table, source)

        address = row_cache_address(
            state,
            backend,
            source_id=source.id,
            schema_name=table.schema_name,
            table_name=table.table_name,
            version=row_cache_version(state, source.id),
        )
        schema, name = address.schema, address.table
        # The table's node — the key its row lock is taken under here and by the row-refresh
        # lifecycle (``events.row_materialize_lifecycle``), so the two serialize the same rows.
        node = _node(table)
        pk_columns = list(bound.pk_columns)
        cache_table, cached = await _ensure_and_read_row_cache(
            engine, backend, state, schema, name, args.columns, pk_columns, list(bound.values)
        )

        stale_or_missing = [
            key
            for key in bound.values
            if key not in cached or force or _row_stale(cached[key], now, reader_ttl, change_fed)
        ]
        if not stale_or_missing:
            results.append((source.id, table.table_name, 0))
            continue

        async with AsyncExitStack() as held:
            # Deterministic order, not iteration order: two concurrent calls needing an
            # overlapping multi-key set (e.g. the same IN-list, or two overlapping IN-lists) must
            # acquire their shared keys in the SAME global order, or they can circular-wait on
            # each other (A holds key1 waiting on key2; B holds key2 waiting on key1) -- a real
            # deadlock, not just contention. Sorting by the tuple's own natural order is stable
            # and cheap; every PK-tuple element here already came from a single column's own
            # comparable literal type (int/str/etc, per pk_bounds._literal_value), so a stray
            # cross-type comparison never arises within one column's values.
            for key in sorted(stale_or_missing):
                await held.enter_async_context(row_lock(node, key))

            # Re-check after acquiring: a concurrent fetch for the same key(s) may have already
            # refreshed them while this call waited on the lock (section 4's re-check rule).
            recheck = await _read_row_cache(
                engine, backend, state, schema, name, cache_table, pk_columns, stale_or_missing
            )
            still_needed = [
                k
                for k in stale_or_missing
                if force or k not in recheck or _row_stale(recheck[k], now, reader_ttl, change_fed)
            ]
            if not still_needed:
                results.append((source.id, table.table_name, 0))
                continue

            # REQ-1921/1922: only what this region's administrator may keep is landed here — asked
            # of the source where its fetch takes a predicate, and judged after the fetch always;
            # a key it does not admit is tombstoned below like one the source no longer has.
            from provisa.federation.region_rows import admit_row_dicts, fetch_predicate

            # The rows are as of no earlier than this: a fetch begun later has the newer copy.
            fetched_at = datetime.now(UTC)
            fetched = await loader.load_keys(
                source, table, pk_columns, still_needed, admit=fetch_predicate(state, table)
            )
            refuse_moved(state, [source.id])  # REQ-1914: its rows of another place are not kept
            with source_errors(of_a_role=True):  # REQ-2087
                fetched = admit_row_dicts(state, table, fetched)
            fetched_keys = {tuple(row.get(pk) for pk in pk_columns) for row in fetched}
            # Tombstone: a requested key the source returned no row for (section 6a) -- deleted
            # synchronously, inline, here, never deferred.
            tombstoned = [k for k in still_needed if k not in fetched_keys]
            if not fetched:
                log.warning(
                    "row-level replica %s.%s: keys %s asked for, %s stale or missing, %s still "
                    "needed after the lock; the source returned no row for them",
                    schema,
                    name,
                    list(bound.values),
                    stale_or_missing,
                    still_needed,
                )

            await _land_row_cache(
                engine,
                backend,
                state,
                schema,
                name,
                cache_table,
                pk_columns,
                args.columns,
                fetched,
                reap_horizon,
                fetched_at,
            )
            await _tombstone_row_cache(
                engine,
                backend,
                state,
                schema,
                name,
                cache_table,
                pk_columns,
                tombstoned,
                fetched_at,
            )

            results.append((source.id, table.table_name, len(fetched)))

    return results


async def prepare_engine_residency(state: Any, plan: Any) -> None:
    """Land ENGINE-route residency in ONE coroutine (REQ-1887).

    ``ensure_rows_resident`` must run before ``pushdown_row_materialize`` (REQ-1865: the
    key-pushdown probe needs directly-bound row_materialize tables populated first), and
    ``pushdown_row_materialize``'s result feeds ``ensure_resident`` — a real data dependency
    chain, but not a cross-thread one: all three already run on the main loop, so folding them
    here cuts three ``run_coroutine_threadsafe``/``_run_on_loop`` dispatches to one without
    changing order or arguments.

    Shared by Flight SQL (``provisa/api/flight/server.py``) and pgwire
    (``provisa/pgwire/server.py``) — both dispatch ``plan``/``governed`` objects of the same
    ``provisa.pgwire._pipeline._Plan`` type across their own worker-thread bridge. Living here,
    in the lower-layer module both already import ``ensure_resident``/``ensure_rows_resident``/
    ``pushdown_row_materialize`` from, avoids a Flight<->pgwire cross-import (``provisa.api.flight``
    already imports ``provisa.pgwire._pipeline``; a pgwire import of ``provisa.api.flight.server``
    would create a mutual package dependency import-linter has no contract for today but the
    layering does not want)."""
    from provisa.core.read_live import ReadNotLive, live

    if live() and await _reads_row_level(state, plan.physical_tree):
        # REQ-2471: a table replicated row by row is read from its row cache, whether the model
        # answers the plan or not.
        raise ReadNotLive(
            "it reads a table replicated row by row, whose rows are read from its row cache, so "
            "it cannot be read from the source itself"
        )
    answers = answers_in_force(state)
    if answers is not None and not answers.asks_residency(plan):
        # REQ-2403: the model answers it: every table the plan reads is read live here, or from a
        # stored view.
        await note_stored_views(state, plan)
        return
    await ensure_rows_resident(state, plan.pk_bounds, reader_role=plan.role_id)
    await pushdown_row_materialize(
        state,
        plan.physical_tree,
        plan.exec_params,
        reader_role=plan.role_id,
    )
    await make_resident(state, plan)
    if await _reads_row_level(state, plan.physical_tree):
        # REQ-2404: its rows are landed by key for each read (REQ-1865), which no facts decide.
        plan.replicas_by_facts = None


async def _reads_row_level(state: Any, physical: exp.Expr) -> bool:
    """Whether ``physical`` reads a table replicated row by row (REQ-1865), at the address its
    reads are routed to: its row cache of its source's version (REQ-1914). A source that moved
    since is not refused here, where every row-level table is looked at, read or not: the plan is,
    as its statement is written (``_Plan.refuse_moved``)."""
    import sqlglot.expressions as exp

    backend = state.federation_engine.engine.backend
    row_level = await active_row_materialize_tables(state)
    if not row_level:
        return False
    addresses = {
        row_cache_address(
            state,
            backend,
            source_id=t.source_id,
            schema_name=t.schema_name,
            table_name=t.table_name,
            version=row_cache_version_known(state, t.source_id),
        ).table
        for t in row_level
    }
    return any(table.name in addresses for table in physical.find_all(exp.Table))
