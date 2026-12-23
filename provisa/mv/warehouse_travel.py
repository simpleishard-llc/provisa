# Copyright (c) 2026 Kenneth Stott
# Canary: 41c7f0ab-93d2-4e6b-8f15-6a0d2be9c874
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Time travel in a warehouse's own form (REQ-372 and REQ-844, amended 2026-12-15).

A warehouse that keeps versions reads a table as it stood at a time in its own SQL. Two relations
travel so, by the ``as_recorded`` argument every relation that keeps versions takes
(:mod:`provisa.mv.time_travel`):

* a source table of the warehouse, when the statement goes straight to its source. An engine that
  reads the table through a connector, or a replica of it, reads its current rows, so such a read
  is refused by name, never answered as current (:func:`settle_sources`,
  :func:`refuse_engine_read`);
* a view stored on the warehouse the engine is (:func:`versioned_views`), whose every refresh
  changes its content in one statement, so one refresh is one version. A view's history begins
  with the first build of its definition (:func:`begin_history`).

A time before the relation's history begins -- its retention, or its creation -- is refused naming
the relation and its retention. ``when`` on a table node is this module's mark: a reference so
marked reads its table at a time.
"""

# Requirements: REQ-372, REQ-844

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.database import Database
    from provisa.mv.models import Definition, MVDefinition

log = logging.getLogger(__name__)


def _snowflake_at(node: "exp.Table", at: datetime) -> None:
    """``AT (TIMESTAMP => <at>)``, the recorded time in UTC as a TIMESTAMP_TZ, so no session time
    zone moves it."""
    from sqlglot import exp  # noqa: PLC0415

    literal = exp.Literal.string(at.strftime("%Y-%m-%d %H:%M:%S.%f+00:00"))
    instant = exp.cast(literal, exp.DataType.Type.TIMESTAMPTZ)
    node.set("when", exp.HistoricalData(this="AT", kind="TIMESTAMP", expression=instant))


#: Each warehouse whose own SQL reads a table at a time, by its source type, which is also the name
#: of the store an engine that is that warehouse keeps its views in (``native_store``).
WAREHOUSES: Mapping[str, "Callable[[exp.Table, datetime], None]"] = {"snowflake": _snowflake_at}


def read_at(node: "exp.Table", warehouse: str, at: datetime) -> None:
    """The reference ``node``, changed in place to read its table as ``warehouse`` recorded it at
    ``at`` (UTC)."""
    from provisa.compiler.sql_rewrite import READS_AT  # noqa: PLC0415

    WAREHOUSES[warehouse](node, at)
    node.meta[READS_AT] = True


def reads_at_a_time(tree: "exp.Expr") -> bool:
    """Whether any reference of the lowered statement ``tree`` reads its table at a time: rows held
    of now (a view's, the hot tier's) answer none of it."""
    from sqlglot import exp  # noqa: PLC0415

    return any(t.args.get("when") or t.args.get("version") for t in tree.find_all(exp.Table))


# -- views stored on the engine's own warehouse (REQ-844) --------------------------------------


def versioned_store(engine: Any) -> str | None:
    """The warehouse ``engine`` (an ``EngineRuntime``) is, when it keeps versions of the views it
    stores; None for any other engine."""
    store = getattr(getattr(engine, "engine", None), "native_store", None)
    return store if isinstance(store, str) and store in WAREHOUSES else None


def versioned_views(state: Any) -> "dict[str, MVDefinition]":
    """The views stored on a warehouse that keeps versions, by view key: every materialized view
    this region builds on such an engine, but a bitemporal one, which travels by its own log, and
    one Provisa builds itself (an entity or library view), whose build is several statements."""
    if versioned_store(getattr(state, "federation_engine", None)) is None:
        return {}
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415

    owned = getattr(state, "owned_view_reads", None) or set()
    return {
        mv.view: mv
        for mv in state.mv_registry.all()
        if mv.view is not None
        and mv.view in state.view_sql_map
        and mv.view not in owned
        and mv.entity_view is None
        and mv.bitemporal is None
        and builds_here(mv.region)
    }


def keeps_versions(engine: Any, mv: "MVDefinition") -> bool:
    """Whether ``engine``'s store keeps versions of ``mv``'s stored table that a read travels by.
    A bitemporal view travels by its own log, and an entity view's build is several statements."""
    return versioned_store(engine) is not None and mv.bitemporal is None and mv.entity_view is None


def begins_anew(engine: Any, mv: "MVDefinition", now: "Definition", record: str | None) -> bool:
    """Whether a build of ``now`` begins the history of ``mv``'s stored table anew: on a store that
    keeps versions, unless the rows held are known to be of ``now``. A reader's rules are applied to
    the rows of any time through the view's definition as it is now, so rows of another definition
    are no part of the view's history. ``record``: the definition version this region's record
    gives the rows (``coordination.stored_version``), which every worker's build is on; where there
    is none, what this process knows of them."""
    from provisa.mv.coordination import unfinished_build  # noqa: PLC0415

    if not keeps_versions(engine, mv):
        return False
    # Unfinished: a build of ``now`` that failed after it had begun the history (REQ-844).
    own = (now.version, unfinished_build(now.version))
    if record is not None:
        return record not in own
    if mv.built is not None:
        return mv.built != now
    return mv.recorded not in own


async def begin_history(
    engine: Any,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None,
    fill: "Callable[[str], Awaitable[Any]]",
) -> None:
    """A view's stored table made anew with its first rows in one statement, on a store that keeps
    versions: ``fill(name)`` writes them into a table beside it, of ``columns`` and ``pk_columns``,
    which then takes its place. What the table held before is out of reach of a read at any time,
    no read finds it without its rows, and a build that fails leaves it as it was."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.federation.execution_auth import run_as_system  # noqa: PLC0415
    from provisa.mv.store_sql import drop_table, replace_with  # noqa: PLC0415

    reason = f"mv_history:{schema}.{table}"
    beside = f"{table}__anew_{uuid.uuid4().hex}"
    made = exp.table_(beside, db=schema, quoted=True)
    drop = drop_table(made, if_exists=True)
    try:
        await engine.reconcile_mv_table(
            schema=schema, table=beside, columns=columns, pk_columns=pk_columns
        )
        await fill(beside)
        stored = exp.table_(table, db=schema, quoted=True)
        await run_as_system(engine, replace_with(stored, made), reason)
    except BaseException:
        try:
            await run_as_system(engine, drop, reason)
        except Exception:  # allow-ble: the build's own error is the one raised, below
            log.warning("table %s.%s was not dropped", schema, beside, exc_info=True)
        raise
    await run_as_system(engine, drop, reason)


async def end_history(
    ledger: "Database", mv: "MVDefinition", now: "Definition", *, held: str | None
) -> None:
    """Record that ``mv``'s stored rows, recorded as of ``held``, are not of ``now``, on this
    region's record (``ledger``) and in this process: the next build begins the view's history anew
    (:func:`begins_anew`), one of an earlier definition set back included, and until then it is
    read at no time (:func:`require_view_history`)."""
    from provisa.mv.coordination import record_replacing  # noqa: PLC0415

    mv.recorded = await record_replacing(ledger, mv.id, now.version, held=held)
    mv.built = mv.settled = None


async def end_redefined_histories(state: Any) -> None:
    """REQ-844: changing a view's definition drops its earlier stored history. As a model is
    loaded, each versioned view whose rows this region's record gives another definition's has its
    history ended (:func:`end_history`). A process behind the model stored changes no record."""
    from provisa.mv.coordination import (  # noqa: PLC0415
        finished_build_of_another,
        model_current,
        recorded_builds,
    )

    views = {mv.id: mv for mv in versioned_views(state).values()}
    if not views:
        return
    ended = {
        mv_id: held
        for mv_id, held in (await recorded_builds(state.tenant_db, list(views))).items()
        if finished_build_of_another(held, views[mv_id].definition.version)
    }
    if ended and await model_current(state.model_db):
        for mv_id, held in ended.items():
            mv = views[mv_id]
            await end_history(state.tenant_db, mv, mv.definition, held=held)


def _recorded(key: str | None) -> datetime | None:
    from provisa.mv.bitemporal import AsOf  # noqa: PLC0415

    return None if key is None else AsOf.from_key(key).recorded


def travelled_views(
    tree: "exp.Expr", state: Any, gov: "GovernanceContext", travel: Any, read: Collection[str]
) -> set[str]:
    """The versioned views the statement ``tree`` reads at a recorded time: those a reference says
    one for, and under a request's recorded time every one of ``read`` (the views it reads,
    directly or through another). ``gov``: the reader's names for each view."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import read_name  # noqa: PLC0415
    from provisa.compiler.view_expand import view_of  # noqa: PLC0415
    from provisa.mv.time_travel import as_travel  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    travel = as_travel(travel)
    if not travel.travels():
        return set()
    versioned = versioned_views(state)
    if not versioned:
        return set()
    found = set(read) & versioned.keys() if _recorded(travel.default) is not None else set()
    names = view_names(dict.fromkeys(versioned, ""), gov.table_map)
    for node in tree.find_all(exp.Table):
        view = view_of(node, versioned, names)
        if view is not None and _recorded(travel.at(read_name(node))) is not None:
            found.add(view)
    return found


def stored_at(mv: "MVDefinition", state: Any, at: datetime) -> "exp.Select":
    """A read of ``mv``'s stored rows as recorded at ``at``."""
    from sqlglot import exp  # noqa: PLC0415

    warehouse = versioned_store(state.federation_engine)
    assert warehouse is not None  # only a versioned view is read so (versioned_views)
    table = mv.stored_table()
    read_at(table, warehouse, at)
    return exp.select("*").from_(table)


def read_view_versions(tree: "exp.Expr", state: Any, travel: Any) -> "exp.Expr":
    """The lowered statement ``tree`` with each reference to a versioned view that is read at a
    recorded time replaced by its stored rows at that time, under the reference's alias, in place;
    the statement returned is ``tree``."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import read_name  # noqa: PLC0415
    from provisa.compiler.view_expand import view_of, view_table  # noqa: PLC0415
    from provisa.mv.time_travel import as_travel  # noqa: PLC0415
    from provisa.mv.view_read import lowered_view_catalog  # noqa: PLC0415

    travel = as_travel(travel)
    versioned = versioned_views(state) if travel.travels() else {}
    if not versioned:
        return tree
    catalog = lowered_view_catalog(state)
    for node in list(tree.find_all(exp.Table)):
        view = view_of(node, versioned, view_catalog=catalog)
        if view is None:
            continue
        # An unaliased view goes by its table name, which its name in the catalog need not be.
        alias = node.alias or view_table(view)
        at = _recorded(travel.at(read_name(node) if node.alias else alias))
        if at is None:
            continue
        joins = node.args.get("joins")
        read = exp.Subquery(
            this=stored_at(versioned[view], state, at),
            alias=exp.TableAlias(this=exp.to_identifier(alias)),
        )
        if joins:
            read.set("joins", joins)
        node.replace(read)
    return tree


async def require_view_history(tree: "exp.Expr", state: Any) -> None:
    """Refuse the lowered statement ``tree`` when it reads a versioned view's stored rows at a time
    before their history begins, or while the rows are not known to be of the view as it is defined
    now (``ViewBeingRebuilt``): a reader's masks and rules are applied through that definition, and
    the table holds another's until its rebuild makes it anew (:func:`begins_anew`)."""
    from provisa.compiler.view_expand import view_table  # noqa: PLC0415
    from provisa.federation.execution_auth import run_as_system  # noqa: PLC0415
    from provisa.mv.coordination import stored_version  # noqa: PLC0415
    from provisa.mv.view_rebuild import ViewBeingRebuilt, settle  # noqa: PLC0415

    marked = _marked(tree)
    if not marked:
        return
    stored = {(mv.target_schema, mv.target_table): mv for mv in versioned_views(state).values()}
    engine = state.federation_engine
    for node in marked:
        mv = stored.get((node.db, node.name))
        if mv is None:
            continue
        assert mv.view is not None  # versioned_views keys each by its view
        # The record first: another worker may have built the view otherwise since this one did.
        held = await stored_version(state.tenant_db, mv.id)
        if held is None:
            other = not mv.holds_its_own and bool(await settle(state, [mv]))
        else:
            other = held != mv.definition.version
        if other:
            raise ViewBeingRebuilt(view_table(mv.view))
        listing = await run_as_system(engine, _history(node), f"mv_history:{mv.id}")
        begun = "it was first built, or last redefined, then"
        _refuse_before(view_table(mv.view), node, listing.rows, begun=begun)


# -- source tables (REQ-372) ---------------------------------------------------------------------


def _marked(tree: "exp.Expr") -> "list[exp.Table]":
    from sqlglot import exp  # noqa: PLC0415

    return [t for t in tree.find_all(exp.Table) if t.args.get("when")]


def source_reads(tree: "exp.Expr", ctx: Any) -> "list[tuple[Any, exp.Table]]":
    """Each reference of the lowered statement ``tree`` to a warehouse source table read at a time,
    with its table's entry in ``ctx``."""
    marked = _marked(tree)
    if not marked:
        return []
    tables = {
        (m.catalog_name.lower(), m.schema_name.lower(), m.table_name.lower()): m
        for m in ctx.tables.values()
        if m.source_type in WAREHOUSES
    }
    found = []
    for node in marked:
        meta = tables.get((node.catalog.lower(), node.db.lower(), node.name.lower()))
        if meta is not None:
            found.append((meta, node))
    return found


def _named(meta: Any) -> str:
    return f"{meta.schema_name}.{meta.table_name}"


def refuse_engine_read(tree: "exp.Expr", ctx: Any, reason: str) -> None:
    """Refuse the statement ``tree``, which the engine runs, when it reads a warehouse source table
    at a time: only the warehouse answers that read. ``reason``: why the engine runs it."""
    reads = source_reads(tree, ctx)
    if reads:
        meta = reads[0][0]
        raise ValueError(
            f"{_named(meta)}: as_recorded is answered only by a read sent straight to its "
            f"{meta.source_type} source, and this statement is run by the engine ({reason})"
        )


async def settle_sources(
    before: "list[tuple[Any, exp.Table]]", tree: "exp.Expr", decision: Any, state: Any, ctx: Any
) -> bool:
    """Whether the routed statement ``tree`` reads a warehouse source table at a time, so a direct
    route sends that tree. ``before``: :func:`source_reads` of the statement as it was handed to
    routing. Refused naming the table: a statement routing sends to the engine, a reference
    answered another way meanwhile (from rows of now), and a time before the table's history
    begins."""
    if not before:
        return False
    from provisa.transpiler.router import Route  # noqa: PLC0415

    meta = before[0][0]
    if decision.route != Route.DIRECT:
        raise ValueError(
            f"{_named(meta)}: as_recorded is answered only by a read sent straight to its "
            f"{meta.source_type} source, and this statement is run by the engine "
            f"({decision.reason})"
        )
    reads = source_reads(tree, ctx)
    lost = Counter(m.table_id for m, _ in before) - Counter(m.table_id for m, _ in reads)
    if lost:
        meta = next(m for m, _ in before if m.table_id in lost)
        raise ValueError(
            f"{_named(meta)}: as_recorded is answered only by a read sent straight to its "
            f"{meta.source_type} source, and this statement would be answered from rows held of it"
        )
    pools = state.source_pools
    asked: set[tuple[int, str]] = set()
    for meta, node in reads:
        key = (meta.table_id, node.args["when"].sql())
        if key in asked:
            continue
        asked.add(key)
        # The source's own connection is on its database: its catalog here is Provisa's name.
        listing = await pools.execute(
            meta.source_id, pools.bound(meta.source_id, _history(node, database=False), ())
        )
        _refuse_before(_named(meta), node, listing.rows)
    return True


# -- a relation's history ------------------------------------------------------------------------


def _history(node: "exp.Table", *, database: bool = True) -> "exp.Select":
    """The retention in days, creation and present time (milliseconds since 1970) the warehouse's
    ``information_schema.tables`` gives for the table ``node`` names: no row when it has none.
    ``database``: whether ``node``'s catalog is the warehouse's database."""
    from sqlglot import exp  # noqa: PLC0415

    def epoch(value: exp.Expr) -> exp.Expr:
        return exp.Extract(this=exp.var("EPOCH_MILLISECOND"), expression=value)

    def column(name: str) -> exp.Column:
        # The view's names as the warehouse holds them: a lowered statement quotes every name.
        return exp.column(name, quoted=True)

    listing = exp.Table(
        this=exp.to_identifier("TABLES", quoted=True),
        db=exp.to_identifier("INFORMATION_SCHEMA", quoted=True),
        catalog=node.args["catalog"].copy() if database and node.args.get("catalog") else None,
    )
    return (
        exp.select(
            column("RETENTION_TIME"),
            epoch(column("CREATED")).as_("created_at"),
            epoch(exp.CurrentTimestamp()).as_("now_at"),
        )
        .from_(listing)
        .where(
            exp.and_(
                column("TABLE_SCHEMA").eq(exp.Literal.string(node.db)),
                column("TABLE_NAME").eq(exp.Literal.string(node.name)),
            )
        )
    )


def _instant(milliseconds: Any) -> datetime:
    return datetime.fromtimestamp(int(milliseconds) / 1000, timezone.utc)


def _refuse_before(
    relation: str, node: "exp.Table", rows: list, *, begun: str = "it was created then"
) -> None:
    """Refuse the read ``node`` makes of ``relation`` when its time is before the history ``rows``
    (:func:`_history`) says the warehouse keeps of it. ``begun``: what its table's creation was."""
    at = datetime.fromisoformat(node.args["when"].expression.this.name)
    asked = f"as_recorded {at.strftime('%Y-%m-%dT%H:%M:%S')}"
    if not rows:
        raise ValueError(f"{relation} has no stored table, so no history: {asked} cannot be read")
    [(retention, created, now)] = rows
    if retention is None:
        return  # a warehouse view keeps none of its own: the tables it reads decide, there
    days = int(retention)
    begins = _instant(created)
    since = begun
    kept = _instant(now) - timedelta(days=days)
    if kept > begins:
        begins, since = kept, "older versions are past it"
    if at < begins:
        raise ValueError(
            f"{relation} keeps its history for {days} day{'' if days == 1 else 's'}, back to "
            f"{begins.strftime('%Y-%m-%dT%H:%M:%SZ')} ({since}): {asked} is before it"
        )
