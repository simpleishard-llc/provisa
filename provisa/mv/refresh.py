# Copyright (c) 2026 Kenneth Stott
# Canary: 19fe4b3b-8f72-42d9-88b9-1989c69b7663
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# complexity-gate: allow-ble=3 reason="engine-agnostic table-exists probe (SELECT 1 fails => absent) cannot name the engine-specific exception without re-coupling; the grandfathered refresh_mv outer catch; and the REQ-877 best-effort row-delta capture catch (mandated best-effort — must never fail the refresh)"

"""Materialized view refresh engine (REQ-081, REQ-084).

Background asyncio task that refreshes stale MVs on schedule.
Uses the engine CTAS for initial creation, DELETE+INSERT for refresh.
"""

# Requirements: REQ-135, REQ-158, REQ-160, REQ-199, REQ-234, REQ-235, REQ-2120

from __future__ import annotations

from provisa.compiler.sql_literals import literal_expr

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from datetime import date, datetime, timezone

import sqlglot.expressions as exp

from provisa.federation.execution_auth import (
    catalog_read_auth,
    read_as_system,
    run_as_system,
    system_auth,
)
from provisa.executor.result import ArrowStreamResult
from provisa.mv.bitemporal import append_trees, create_tree, system_columns_ddl, timestamp_node
from provisa.mv.store_shape import output_columns, shape_probe, view_key
from provisa.mv.store_sql import (
    beneath_head,
    count_rows,
    create_as,
    create_schema,
    delete_all,
    drop_table,
    insert_select,
    max_of,
    min_of,
    select_all,
)
from provisa.mv.bitemporal_inherit import InheritedBuild, inherited_build
from provisa.mv.models import Definition, MVDefinition, MVStatus, stored_table
from provisa.mv.registry import MVRegistry
from provisa.observability.ops_schema import MV_REFRESH_LINEAGE_SPAN
from provisa.otel_compat import detached_trace_context
from provisa.otel_compat import get_tracer as _get_tracer

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)


def _now() -> datetime:
    """The wall clock in UTC: a live refresh's system time (REQ-1162)."""
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class _LogBuild:
    """One append to a view's log (REQ-1162), and what the region's record says of the log.
    ``stamp``: the time it is recorded at. ``since``: from when the log holds the versions of the
    definition built, as recorded before it (REQ-2131; None: not known). ``after``: the append is
    recorded after every version the log holds, or replaces them all. ``held``: when the latest of
    versions not known to be of the definition built was recorded, and how many rows the log holds;
    None where it holds none the append must supersede (:func:`_require_superseded`)."""

    stamp: datetime
    since: str | None
    after: bool
    held: tuple[datetime, int] | None = None


async def _log_build(
    engine,
    mv: MVDefinition,
    select: exp.Expr,
    system_ts: datetime | None,
    since: str | None,
    *,
    redefined: bool,
    reason: str,
) -> _LogBuild:
    """The append a build of ``mv`` makes now. One of another definition than the log's versions are
    of (``redefined``) recorded no later than the latest of them, or in the second a store keeping
    whole seconds holds it at, is refused before anything is written: a read of the log now would
    still answer the versions it was to replace."""
    spec = mv.bitemporal
    assert spec is not None
    stamp = (system_ts if system_ts is not None else _now()).replace(tzinfo=None)
    existing = await _target_columns(engine, mv, reason)
    if existing is None:
        return _LogBuild(stamp, since, True)
    _, latest = await _log_span(engine, mv, reason)
    if latest is None:
        return _LogBuild(stamp, since, True)
    # A store that keeps whole seconds would keep the two as one time.
    one_second = latest.microsecond == 0 and stamp.replace(microsecond=0) == latest
    replaces = redefined and since is None  # else a build of this definition is held already
    if stamp > latest and not (replaces and one_second):
        if since is not None:
            return _LogBuild(stamp, since, True)
        return _LogBuild(stamp, since, True, (latest, await _landed_count(engine, mv, reason)))
    if not replaces:
        return _LogBuild(stamp, since, False)
    managed = {name for name, _ in system_columns_ddl(spec)}
    built = list((await run_as_system(engine, shape_probe(select), reason)).column_names)
    if built != [name for name in existing if name not in managed]:
        return _LogBuild(stamp, since, True)  # its log is rebuilt
    raise RuntimeError(
        f"MV {mv.id}: its definition has changed, and a build of it recorded at "
        f"{stamp.isoformat()} would be no later than the last version its history holds "
        f"({latest.isoformat()}), which is of the definition before"
    )


async def _require_superseded(engine, mv: MVDefinition, build: _LogBuild, reason: str) -> None:
    """Fail a build whose append, now made, does not supersede versions of another definition
    (REQ-2131): the log's latest recorded time has not moved forward, so a read of the log now
    would still answer them. It has not where the store keeps a coarser time than the two builds
    are apart, or where a snapshot of the new definition has no row, which leaves no batch. A delta
    append that wrote nothing found the rows held to be those of the new definition."""
    if build.held is None:
        return
    spec = mv.bitemporal
    assert spec is not None
    latest, rows = build.held
    _, last = await _log_span(engine, mv, reason)
    if last is None or last > latest:  # none: its log was rebuilt, and holds no row
        return
    if spec.is_delta and await _landed_count(engine, mv, reason) == rows:
        return
    raise RuntimeError(
        f"MV {mv.id}: a build of its definition recorded at {build.stamp.isoformat()} left the "
        f"last version its history holds at {latest.isoformat()}, which is of the definition before"
    )


async def _log_span(
    engine, mv: MVDefinition, reason: str
) -> tuple[datetime | None, datetime | None]:
    """When the first and the last version ``mv``'s log holds were recorded; None for none."""
    spec = mv.bitemporal
    assert spec is not None
    table, column = mv.stored_table(), spec.system_column
    [[first]] = await _store_statement(engine, min_of(table, column), reason)
    [[last]] = await _store_statement(engine, max_of(table, column), reason)
    return _instant(first), _instant(last)


def _instant(value: Any) -> datetime | None:
    """A stamp as an engine answers it, in the clock it was written in (:func:`_stamp`)."""
    if value is None:
        return None
    read = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return read.replace(tzinfo=None)


async def _log_since(engine, mv: MVDefinition, build: _LogBuild, reason: str) -> str | None:
    """From when ``mv``'s log holds the versions of the definition ``build`` built, now that it has
    appended (REQ-2131): as recorded before it, else :data:`LOG_WHOLE` where no earlier version is
    held, else its own time; None where its time does not tell its versions from those before."""
    from provisa.mv.transform_view_rules import LOG_WHOLE  # noqa: PLC0415

    if build.since is not None:
        return build.since
    if not build.after:
        return None
    first, last = await _log_span(engine, mv, reason)
    if first is None or last is None or first == build.stamp:
        return LOG_WHOLE
    # A store may keep a coarser time than the stamp, rounded past it.
    return max(build.stamp, last).isoformat()


def _stamp(system_ts: datetime | None) -> exp.Expr:
    """A refresh's system-time stamp as a TIMESTAMP literal node: ``system_ts`` (a calendar
    boundary, REQ-1166/1167), else the wall clock (:func:`_now`). Refreshes are serialized per MV
    and spaced by refresh_interval, so successive stamps strictly increase — which is what the
    append-only reconstruction relies on to order versions (REQ-1162)."""
    return timestamp_node(system_ts if system_ts is not None else _now())


# -- REQ-1901: MV writes into an embedded DuckDB-file store go through its broker ----------------
# The broker stages the engine-computed fresh rows as ``_mv_fresh`` and runs these statements on its
# own store connection; they are the same CTAS / DELETE+INSERT / bitemporal-append statements the
# engine path runs, with the SELECT replaced by the staged rows.
_FRESH_TABLE = "_mv_fresh"


def _fresh() -> exp.Select:
    """The broker's staged fresh rows (``_mv_fresh``), read whole."""
    return select_all(exp.table_(_FRESH_TABLE))


def _mv_store_broker(engine):
    """The store broker an MV refresh writes through, or None when the engine writes the store as
    SQL. An engine terminal without the seam (a test fake, a non-native engine) has no broker."""
    return engine.mv_store_broker() if hasattr(engine, "mv_store_broker") else None


def _store_commit(engine):
    """How the engine commits several statements over its store together, or None when it commits
    each alone. An engine terminal without the seam (a test fake) commits each alone."""
    return engine.store_commit() if hasattr(engine, "store_commit") else None


@dataclass(frozen=True)
class _Rows:
    """What a build the engine writes itself takes its rows from: the statement that reads them, and
    the columns the view's own SELECT lands as where they were read to stage it. ``staged``: it
    reads a table of this build's own, which holds the rows already."""

    select: exp.Expr
    columns: list[tuple[str, str]] | None = None
    staged: bool = False


def _stage(mv: MVDefinition) -> tuple[str, exp.Table]:
    """The name of a table of one build's own beside the view's, and the table. One a stopped
    process left is swept as an orphan (:func:`detect_orphans`)."""
    name = f"stage_{uuid.uuid4().hex}"
    table = stored_table(
        mv.target_catalog,
        mv.target_schema,
        name,
        catalog_qualified=mv.target_catalog_qualified,
    )
    return name, table


async def _replace_rows(engine, mv: MVDefinition, rows: _Rows, reason: str) -> None:
    """Put ``rows`` in the place of those the view stores.

    REQ-1922: a view is read from its stored rows while it is refreshed too. Where the engine
    commits its store's statements together, a reader is given the rows before or the rows after:
    they are read into a table of this build's own first, by the engine's own terminal, unless
    :func:`_rows_read` staged them already, and then replaced in one transaction."""
    target = mv.stored_table()
    commit = _store_commit(engine)
    if commit is None:
        await run_as_system(engine, delete_all(target), reason)
        await run_as_system(engine, insert_select(target, rows.select), reason)
        return
    if rows.staged:
        replaced = [delete_all(target), insert_select(target, rows.select)]
        await _in_executor(lambda: commit(replaced))
        return
    _name, staged = _stage(mv)
    try:
        await run_as_system(engine, create_as(staged, rows.select), reason)
        replaced = [delete_all(target), insert_select(target, select_all(staged))]
        await _in_executor(lambda: commit(replaced))
    finally:
        await run_as_system(engine, drop_table(staged, if_exists=True), reason)


def _require_broker_target(mv: MVDefinition) -> None:
    from provisa.federation.materialize_broker import _MAT_STORE_ALIAS  # noqa: PLC0415

    if mv.target_catalog != _MAT_STORE_ALIAS:
        raise RuntimeError(
            f"MV {mv.id}: target catalog {mv.target_catalog!r} is not the broker-backed store "
            f"{_MAT_STORE_ALIAS!r}"
        )


async def _in_executor(fn):
    """Run a blocking broker/engine call off a plain event loop (on a request/background thread's
    connection loop the executor runs it inline on that thread)."""
    return await asyncio.get_running_loop().run_in_executor(None, fn)


def _create_schema_tree(engine, catalog: str, schema: str) -> exp.Expr:
    """The statement that creates the store schema ``schema`` if it is absent, as the engine's
    tree. An engine whose SQL names no catalog (REQ-1730: PostgreSQL,
    ``catalog_qualified=False``) materializes into its own database and names the schema alone;
    every other engine qualifies it with the catalog."""
    return create_schema(catalog, schema, catalog_qualified=engine.engine.catalog_qualified)


def _list_tables_tree(engine, catalog: str, schema: str) -> exp.Expr:
    """The statement listing the tables of the store schema ``schema``, one name per row. An engine
    whose SQL names no catalog (REQ-1730) has no ``SHOW TABLES``: it reads its own
    ``information_schema``. Snowflake spells the listing ``SHOW TABLES IN SCHEMA``; Trino and
    the rest ``FROM``."""
    if not engine.engine.catalog_qualified:
        listing = (
            exp.select(exp.column("table_name"))
            .from_(exp.table_("tables", db="information_schema"))
            .where(exp.EQ(this=exp.column("table_schema"), expression=exp.Literal.string(schema)))
        )
        return listing
    scope = "IN SCHEMA" if getattr(engine, "dialect", "") == "snowflake" else "FROM"
    return engine.authored(f'SHOW TABLES {scope} "{catalog}"."{schema}"')


async def _store_statement(engine, statement: exp.Expr, reason: str) -> list:
    """Run an MV-maintenance statement that acts on the store alone (DROP, a watermark read):
    through the broker for an embedded DuckDB-file store the engine never ATTACHes (REQ-1901), else
    as engine SQL. The tree is written in the dialect of what runs it (the broker's store is
    DuckDB). ``reason``: what the statement is for (REQ-2302). Returns its rows."""
    broker = _mv_store_broker(engine)
    if broker is not None:
        from provisa.federation.store_changes import written_by  # noqa: PLC0415

        sql, written = statement.sql(dialect="duckdb"), written_by(statement)
        return await _in_executor(lambda: broker.execute(sql, written=written))
    return (await run_as_system(engine, statement, reason)).rows


async def _target_columns(engine, mv: MVDefinition, reason: str) -> list[str] | None:
    """The columns of ``mv``'s stored table, or None when it is not built yet: the broker's
    listing for an embedded DuckDB-file store (REQ-1901), else an engine probe (``SELECT *`` so
    the column names carry the existing shape; an engine-agnostic probe whose failure means
    absent -- it cannot name the engine-specific exception)."""
    broker = _mv_store_broker(engine)
    if broker is not None:
        return await _in_executor(lambda: broker.table_columns(mv.target_schema, mv.target_table))
    probe = select_all(mv.stored_table()).limit(0)
    try:
        result = await run_as_system(engine, probe, reason)
    except Exception:
        return None
    return list(result.column_names)


async def _inherited(engine, mv: MVDefinition, reason: str, full: bool) -> InheritedBuild | None:
    """REQ-2109: this refresh of a view inheriting its versions (``mv.bitemporal_inherit``) or of
    a table's version log (``mv.bitemporal_capture``), or None for any other view."""
    if mv.bitemporal is None or (mv.bitemporal.inherited is None and not mv.bitemporal.captures):
        return None
    existing = await _target_columns(engine, mv, reason)
    if mv.bitemporal.captures:
        from provisa.mv.bitemporal_capture import capture_build

        return await capture_build(engine, mv, reason, existing, full=full)
    return await inherited_build(engine, mv, reason, existing, full=full)


def _replace_plan(mv: MVDefinition, target: str):
    # The broker's store is DuckDB: the statements below run there, over its staged fresh rows.
    table, fresh = mv.stored_table(), select_all(exp.table_(_FRESH_TABLE))

    def plan(existing: list[str] | None, fresh_cols: list[str]) -> list[str]:
        if existing is None:
            return [create_as(table, fresh).sql(dialect="duckdb")]
        if existing != fresh_cols:
            log.info(
                "MV %s: target %s shape drifted (%d→%d cols) — rebuilding",
                mv.id,
                target,
                len(existing),
                len(fresh_cols),
            )
            return [
                drop_table(table).sql(dialect="duckdb"),
                create_as(table, fresh).sql(dialect="duckdb"),
            ]
        return [
            delete_all(table).sql(dialect="duckdb"),
            insert_select(table, fresh).sql(dialect="duckdb"),
        ]

    return plan


def _bitemporal_plan(
    mv: MVDefinition, target: str, now_ts: exp.Expr, inherited: InheritedBuild | None = None
):
    spec = mv.bitemporal
    assert spec is not None
    # The broker's store is DuckDB: the statements below run there.
    watermark = inherited.watermark_node() if inherited is not None else None
    scope = inherited.scope(spec) if inherited is not None else None
    table = mv.stored_table()

    def _created() -> str:
        return create_tree(table, _fresh(), spec, now_ts, watermark).sql(dialect="duckdb")

    def plan(existing: list[str] | None, fresh_cols: list[str]) -> list[str]:
        if existing is None:
            return [_created()]
        sys_names = {c for c, _ in system_columns_ddl(spec)}
        business = [c for c in existing if c not in sys_names]
        if fresh_cols != business:
            log.info(
                "MV %s: bitemporal target %s business shape drifted (%d→%d cols) — rebuilding "
                "(history reset)",
                mv.id,
                target,
                len(business),
                len(fresh_cols),
            )
            if scope is not None:
                # inherited_build rebuilds every date when the shape changed; a scoped build here
                # would reset the log to the rebuilt dates alone.
                raise RuntimeError(f"MV {mv.id}: a scoped build cannot rebuild its log")
            return [drop_table(table).sql(dialect="duckdb"), _created()]
        return [
            statement.sql(dialect="duckdb")
            for statement in append_trees(
                table, _fresh(), spec, fresh_cols, now_ts, watermark=watermark, scope=scope
            )
        ]

    return plan


def _write_via_broker(engine, broker, mv: MVDefinition, select: exp.Expr, plan, reason: str) -> int:
    """Stream the MV SELECT (its physical tree) from the engine as Arrow batches into the broker's
    write; return the target's row count. The reader is consumed batch by batch inside the
    broker's lock hold. The stream is authorized as the refresh's own, pinned to the
    SELECT (REQ-1760), verified by the terminal.

    The batches are the engine's own read (``read_as_system``), not an Arrow client's form of it:
    the broker's store is a DuckDB file and only the DuckDB engine has a broker
    (``mv_store_broker``), so the hand-off is DuckDB to DuckDB, and the store reads the lossless
    types back as the engine computed them. A client's form carries a ``HUGEINT`` (a ``SUM`` of
    integers) as a ``decimal256(39, 0)``, which DuckDB cannot read back."""
    import pyarrow as pa  # noqa: PLC0415

    result = read_as_system(engine, select, reason)
    if not isinstance(result, ArrowStreamResult):
        raise TypeError(
            f"MV {mv.id}: the engine's read is {type(result).__name__}, not the Arrow stream "
            "a broker-backed store is written from"
        )
    try:
        schema = result.schema
        reader = pa.RecordBatchReader.from_batches(schema, result.arrow_batches())
        return broker.write_mv(
            mv.target_schema,
            mv.target_table,
            reader,
            lambda existing: plan(existing, list(schema.names)),
        )
    finally:
        result.close()


async def _refresh_bitemporal(
    engine,
    mv: MVDefinition,
    target: str,
    select: exp.Expr,
    table_exists: bool,
    existing_cols: list[str],
    *,
    system_ts: datetime | None = None,
    reason: str,
    inherited: InheritedBuild | None = None,
) -> None:
    """Advance a bitemporal MV by APPENDING this refresh (REQ-1162): first materialization creates
    the log; subsequent refreshes append a full snapshot or an engine-computed delta. No UPDATE/
    DELETE of history ever runs. A view-definition column change is the one exception — the append
    log's business shape no longer matches, so the log is rebuilt (history reset) and surfaced.

    ``select`` is the build's physical tree (``view_build_sql``); each statement built over it is
    written once by the engine's ``render`` (REQ-913).

    ``system_ts`` is the append stamp. None = wall-clock (a live refresh). A CALENDAR boundary
    (``window.end``) makes the seal DETERMINISTIC and addressable as-of that window — the
    periodic-snapshot binding (REQ-1166/1167).

    ``inherited`` is an inherited view's build (REQ-2109): its watermark stamps the append, its
    rebuilt dates confine the tombstones."""
    spec = mv.bitemporal
    assert spec is not None
    now_ts = _stamp(system_ts)
    watermark = inherited.watermark_node() if inherited is not None else None
    scope = inherited.scope(spec) if inherited is not None else None
    table = mv.stored_table()
    created = create_tree(table, select, spec, now_ts, watermark)
    if not table_exists:
        await run_as_system(engine, created, reason)
        return

    sys_names = {c for c, _ in system_columns_ddl(spec)}
    existing_business = [c for c in existing_cols if c not in sys_names]
    new_cols = list((await run_as_system(engine, shape_probe(select), reason)).column_names)
    if new_cols != existing_business:
        if scope is not None:
            # inherited_build rebuilds every date when the shape changed; a scoped build here
            # would reset the log to the rebuilt dates alone.
            raise RuntimeError(f"MV {mv.id}: a scoped build cannot rebuild its log")
        log.info(
            "MV %s: bitemporal target %s business shape drifted (%d→%d cols) — rebuilding "
            "(history reset)",
            mv.id,
            target,
            len(existing_business),
            len(new_cols),
        )
        await run_as_system(engine, drop_table(table), reason)
        await run_as_system(engine, created, reason)
        return

    for stmt in append_trees(
        table, select, spec, new_cols, now_ts, watermark=watermark, scope=scope
    ):
        await run_as_system(engine, stmt, reason)


def _require_registered_definition(registry: MVRegistry, mv: MVDefinition) -> None:
    """REQ-2302: refuse a refresh of anything but the view's registered definition. A refresh runs
    unrestricted (REQ-1756), so every statement it runs is built from ``mv`` -- and ``mv`` must
    compute what the registry holds under its id, not a definition a caller constructed or one
    the view has since been changed from."""
    registered = registry.get(mv.id)
    if registered is None:
        raise PermissionError(f"MV {mv.id!r} is not a registered view")
    if _mv_definition_version(registered) != _mv_definition_version(mv):
        raise PermissionError(
            f"MV {mv.id!r}: the definition to run is not the one registered for the view"
        )


async def apply_bitemporal_append(
    engine,
    mv: MVDefinition,
    registry: MVRegistry,
    *,
    system_ts: datetime | None = None,
    whole: bool = False,
    ledger=None,
) -> str:
    """Append one bitemporal refresh for ``mv`` and return the target ref (REQ-1162). The reusable
    entry point for BOTH refresh paths: the scheduled materializer (wall-clock stamp) and the
    event-loop periodic-snapshot generate (calendar ``window.end`` stamp via ``system_ts``). Ensures
    the target schema, probes the existing shape, and delegates to :func:`_refresh_bitemporal`.

    Each statement is authorized as the system's own work, pinned to its text (REQ-2302) — not a
    per-role governance claim, since a refresh always runs unrestricted by design (REQ-1756;
    governance is enforced on read of the MV, not on this landing write). A view whose definition
    is not the registered one is refused (:func:`_require_registered_definition`).

    ``whole``: the rows held are known, by the region's record, to be of another definition (the
    event loop's start of the build asked it): a view inheriting its versions rebuilds them all.

    ``ledger``: the region's state store, on whose record of the view the event loop's build is
    kept: from when the log holds this definition's versions is recorded there (REQ-2131)."""
    _require_registered_definition(registry, mv)
    target = _target_ref(mv)
    reason = f"mv_bitemporal_append:{mv.id}"
    # Before any input is read: a definition saved meanwhile is not the one built here.
    version = started_definition(mv).version if ledger is not None else None
    redefined = whole or mv.built_for_another
    inherited = await _inherited(engine, mv, reason, full=redefined)
    if inherited is not None and inherited.select is None:
        return target  # REQ-2109: no input row changed since its watermark — nothing appended
    select = (
        inherited.select
        if inherited is not None and inherited.select is not None
        else await _build_refresh_sql(mv, engine)
    )
    if ledger is None or version is None:  # the one is None with the other
        await _append(engine, mv, target, select, system_ts, inherited, reason)
        return target
    from provisa.mv.coordination import begin_log, log_since, record_log_since  # noqa: PLC0415

    known = await log_since(ledger, mv.id, version)
    build = await _log_build(
        engine, mv, select, system_ts, known, redefined=redefined, reason=reason
    )
    await begin_log(ledger, mv.id, version)
    await _append(engine, mv, target, select, build.stamp, inherited, reason)
    await _require_superseded(engine, mv, build, reason)
    since = await _log_since(engine, mv, build, reason)
    if since is not None and since != known:
        await record_log_since(ledger, mv.id, version, since)
    return target


@asynccontextmanager
async def _rows_read(
    engine, mv: MVDefinition, select: exp.Expr, reason: str
) -> AsyncIterator[_Rows]:
    """What a build the engine writes itself takes its rows from: ``select``, or, for one that reads
    a source's files, the rows it read, staged beside the view's table for the block. Files are
    asked of again once they are read (REQ-788, ``file_reads.KeptRead``), and a statement that
    reads and writes at once has published its rows by then: a history would hold them for good.

    The staged table is made as the view's own is, so a row is stored as it would be with no stage:
    with the columns ``select`` lands as (REQ-970), or, for a history, as the engine creates it.
    An engine whose store is another database may create a type there as another: DuckDB makes a
    ``HUGEINT``, a ``SUM`` of integers, a double on PostgreSQL.

    The staged table is this build's alone: the event loop's append holds no claim on the view, so
    another build of it can run beside this one."""
    if not engine.reads_files(select, system_auth(reason, "")):
        yield _Rows(select)
        return
    name, staged = _stage(mv)
    columns = None
    if mv.bitemporal is None and hasattr(engine, "reconcile_mv_table"):
        columns = await output_columns(engine, select, reason=reason)
    try:
        if columns:
            await engine.reconcile_mv_table(schema=mv.target_schema, table=name, columns=columns)
            await run_as_system(engine, insert_select(staged, select), reason)
        else:
            await run_as_system(engine, create_as(staged, select), reason)
        yield _Rows(select_all(staged), columns, staged=True)
    finally:
        await run_as_system(engine, drop_table(staged, if_exists=True), reason)


async def _append(
    engine,
    mv: MVDefinition,
    target: str,
    select: exp.Expr,
    system_ts: datetime | None,
    inherited: InheritedBuild | None,
    reason: str,
) -> None:
    """The append of :func:`apply_bitemporal_append`, written where the view's store is."""
    broker = _mv_store_broker(engine)
    if broker is not None:
        # REQ-1901: embedded DuckDB-file store — the broker writes the append (see refresh_mv).
        _require_broker_target(mv)
        plan = _bitemporal_plan(mv, target, _stamp(system_ts), inherited)
        await _in_executor(lambda: _write_via_broker(engine, broker, mv, select, plan, reason))
        return
    await run_as_system(
        engine,
        _create_schema_tree(engine, mv.target_catalog, mv.target_schema),
        reason,
    )
    existing = await _target_columns(engine, mv, reason)
    async with _rows_read(engine, mv, select, reason) as rows:
        await _refresh_bitemporal(
            engine,
            mv,
            target,
            rows.select,
            existing is not None,
            existing if existing is not None else [],
            system_ts=system_ts,
            reason=reason,
            inherited=inherited,
        )


def _emit_column_lineage_span(
    mv: MVDefinition, select: str | exp.Expr, refresh_epoch: str, input_signals=None
) -> None:  # REQ-862
    """Emit a span capturing this refresh's column-level lineage and version stamps.

    Carries, store-independently (works for Iceberg or RDB targets): per-output-column
    derivation from the view SQL, the MV definition-version (content hash), the resolved
    input-version + its fidelity kind, and the refresh trace_id. Best-effort telemetry:
    a SQL the lineage resolver cannot parse is logged and skipped, never failing the
    refresh.
    """
    from sqlglot.errors import SqlglotError

    from provisa.lineage import (
        lineage_span_attributes,
        resolve_column_lineage,
        resolve_input_version,
    )

    try:
        derivations = resolve_column_lineage(select, dialect="postgres")
    except SqlglotError as exc:
        log.warning("MV %s: column lineage unresolved (%s)", mv.id, exc)
        derivations = []
    input_version = resolve_input_version(input_signals or [], refresh_epoch)
    # The record roots a trace of its own: as a child of a request's span it was dropped in
    # normal detail (the trace-detail sampler) and was no `traces` row on any engine, which
    # keeps only records (REQ-1910). The org it is recorded for is the context's, not the span's.
    with detached_trace_context(), _tracer.start_as_current_span(MV_REFRESH_LINEAGE_SPAN) as span:
        _get_ctx = getattr(span, "get_span_context", None)  # _NoopSpan lacks it
        ctx = _get_ctx() if _get_ctx is not None else None
        trace_id = format(ctx.trace_id, "032x") if ctx is not None else ""
        span.set_attribute("mv.id", mv.id)
        span.set_attribute("mv.target_table", mv.target_table or "")
        span.set_attribute("lineage.definition_version", _mv_definition_version(mv))
        span.set_attribute("lineage.input_version", input_version.value)
        span.set_attribute("lineage.input_version_kind", input_version.kind)
        span.set_attribute("lineage.trace_id", trace_id)
        for key, value in lineage_span_attributes(derivations).items():
            span.set_attribute(key, value)
        # The derivations as one JSON value, the column ops.mv_refresh_lineage reads them from.
        span.set_attribute(
            "lineage.column_derivations",
            json.dumps(
                [
                    {"output": d.output, "sources": list(d.sources), "transform": d.transform}
                    for d in derivations
                ]
            ),
        )


async def _landed_count(engine, mv: MVDefinition, reason: str) -> int:
    """The rows the view's store table holds, read where its refresh writes it (REQ-2249)."""
    broker = _mv_store_broker(engine)
    if broker is not None:
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS  # noqa: PLC0415

        assert mv.target_table is not None  # set by MVDefinition.__post_init__
        landed = exp.Table(
            this=exp.to_identifier(mv.target_table, quoted=True),
            db=exp.to_identifier(mv.target_schema, quoted=True),
            catalog=exp.to_identifier(_MAT_STORE_ALIAS),
        )
        counting = count_rows(landed).sql(dialect="duckdb")
        rows = await _in_executor(lambda: broker.execute(counting))
        return int(rows[0][0])
    counted = await run_as_system(engine, count_rows(mv.stored_table()), reason)
    return int(counted.rows[0][0])


def started_definition(mv: MVDefinition) -> Definition:
    """The definition a refresh of ``mv`` starting now builds its rows from
    (``view_read.definition_read``)."""
    from provisa.api.app import state
    from provisa.mv.view_read import definition_read

    return definition_read(mv, state)


def _mv_definition_version(mv: MVDefinition) -> str:  # REQ-862
    from provisa.mv.delta import definition_version_of

    return definition_version_of(mv)


async def _build_refresh_sql(mv: MVDefinition, engine=None) -> exp.Expr:
    """Build the SELECT for an MV refresh, as its physical tree (REQ-913).

    A SQL-defined or join-pattern view is a view: its definition in the model's terms is built
    through the one pipeline (REQ-1921/1922, ``mv.governed_build``), so every table it reads is
    read as a direct statement reads it.
    """
    if mv.sql or mv.join_pattern:
        from provisa.mv.governed_build import view_build_sql

        return await view_build_sql(mv, engine)
    raise ValueError(f"MV {mv.id} has neither sql nor join_pattern defined")


async def join_pattern_sql(
    mv: MVDefinition,
    ref: "Callable[[str], Awaitable[exp.Table]]",
    columns_of: "Callable[[str], Awaitable[list[str]]]",
) -> exp.Select:
    """The SELECT of join-pattern ``mv``: its left table's columns, and each other table's
    prefixed ``"{table}__{col}"`` (the convention the MV rewriter rewrites refs to). ``ref(table)``
    names a table the SELECT reads (it is aliased to its registered name) and ``columns_of(table)``
    lists its columns — an engine's addresses and shapes for a physical build, the model's for a
    governed one (``mv.governed_build``)."""
    jp = mv.join_pattern
    assert jp is not None
    bound = dict(zip(mv.source_tables, mv.inputs, strict=True))

    for table in (jp.left_table, jp.right_table, *([jp.via_table] if jp.is_junction else [])):
        if table not in bound:
            raise RuntimeError(
                f"MV {mv.id}: its join pattern names {table!r}, which is not one of the "
                f"tables it was bound to ({', '.join(sorted(bound))})"
            )

    def _col(table: str, column: str) -> exp.Column:
        return exp.column(column, table=table, quoted=True)

    async def _from(table: str) -> exp.Expr:
        node = await ref(table)
        return node.as_(exp.to_identifier(table, quoted=True))

    async def _prefixed(table: str) -> list[exp.Expr]:
        return [
            exp.alias_(
                _col(table, c),
                # naming-ok: internal SQL column disambiguation prefix
                exp.to_identifier(f"{table}__{c}", quoted=True),
            )
            for c in await columns_of(table)
        ]

    def _on(left: tuple[str, str], right: tuple[str, str]) -> exp.EQ:
        return exp.EQ(this=_col(*left), expression=_col(*right))

    left_all = exp.Column(this=exp.Star(), table=exp.to_identifier(jp.left_table, quoted=True))
    right_cols = await _prefixed(jp.right_table)
    join_kind = jp.join_type.upper()

    if jp.is_junction:  # REQ-1586: left -> via -> right, one MV row per edge
        # JoinPattern.__post_init__ admits no junction without a via table and both via keys.
        assert jp.via_table is not None
        assert jp.via_left_column is not None and jp.via_right_column is not None
        # The junction's own columns are the edge's attributes; they are materialized
        # under the same "{table}__{col}" convention the rewriter rewrites refs to.
        select = (
            exp.select(left_all, *await _prefixed(jp.via_table), *right_cols)
            .from_(await _from(jp.left_table))
            .join(
                await _from(jp.via_table),
                on=_on((jp.left_table, jp.left_column), (jp.via_table, jp.via_left_column)),
                join_type=join_kind,
            )
            .join(
                await _from(jp.right_table),
                on=_on((jp.via_table, jp.via_right_column), (jp.right_table, jp.right_column)),
                join_type=join_kind,
            )
        )
        if jp.via_type_column:
            # __post_init__ declares the discriminator column and its value together.
            assert jp.via_type_value is not None
            select = select.where(
                exp.EQ(
                    this=_col(jp.via_table, jp.via_type_column),
                    expression=literal_expr(jp.via_type_value),
                )
            )
        return select

    return (
        exp.select(left_all, *right_cols)
        .from_(await _from(jp.left_table))
        .join(
            await _from(jp.right_table),
            on=_on((jp.left_table, jp.left_column), (jp.right_table, jp.right_column)),
            join_type=join_kind,
        )
    )


def _target_ref(mv: MVDefinition) -> str:
    """The view's stored table, as the engine names it."""
    return mv.stored_ref()


async def _read_target_rows(engine, mv: MVDefinition, reason: str) -> list[dict]:  # REQ-877
    """Read the full target row set as column-keyed dicts — the snapshot the row-level delta diff
    (REQ-877) is computed on. Only called when an MV opts into row-delta capture."""
    res = await run_as_system(engine, select_all(mv.stored_table()), reason)
    return [dict(zip(res.column_names, row, strict=True)) for row in res.rows]


def _captures_deltas(mv: MVDefinition, ledger) -> bool:  # REQ-877
    """The MV opted into row-delta capture AND a state store holds the ledger (its home)."""
    return mv.capture_row_deltas and ledger is not None


async def _snapshot_prev_rows(  # REQ-877
    engine,
    mv: MVDefinition,
    ledger,
    target: str,
    *,
    table_exists: bool,
    reason: str,
) -> list[dict]:
    """Prior landed rows for the delta diff, read BEFORE any mutation. Empty unless this MV captures
    deltas and the target already exists (a first refresh has an empty prior set ⇒ all inserts)."""
    if _captures_deltas(mv, ledger) and table_exists:
        return await _read_target_rows(engine, mv, reason=reason)
    return []


async def _post_refresh_delta_capture(  # REQ-877
    engine,
    mv: MVDefinition,
    ledger,
    prev_rows: list[dict],
    target: str,
    reason: str,
) -> None:
    """Best-effort row-level delta capture OFF the refresh critical path: diff the prior and freshly
    landed row sets into the append-only ledger. Runs AFTER the refresh is committed and marked
    fresh, so a slow or failed capture never delays or fails the refresh (REQ-877's mandate).
    Documented blind catch — justified by REQ-877's best-effort rule."""
    if not _captures_deltas(mv, ledger):
        return
    from provisa.mv.delta import capture_row_deltas  # noqa: PLC0415

    try:
        curr_rows = await _read_target_rows(engine, mv, reason=reason)
        await capture_row_deltas(ledger, mv, prev_rows, curr_rows)
    except Exception:  # noqa: BLE001 — REQ-877: best-effort delta capture never fails refresh
        log.exception("MV %s: row-level delta capture failed (refresh unaffected)", mv.id)


async def _probe_source_count(engine, select: exp.Expr, reason: str) -> int:  # REQ-235
    """Run a COUNT(*) probe over the build's own statement (REQ-2108: a DIRECT build's is its
    staged rows, so the source is read once) to estimate result size."""
    probe = beneath_head(
        select,
        lambda s: exp.select(exp.Count(this=exp.Star())).from_(
            exp.Subquery(this=s, alias=exp.TableAlias(this=exp.to_identifier("_probe")))
        ),
    )
    res = await run_as_system(engine, probe, reason)
    return res.rows[0][0]


async def _evaluate_preflight(engine, mv: MVDefinition, select: exp.Expr):
    """Evaluate the MV's preflight check before materializing (REQ-1165). Returns a
    :class:`~provisa.mv.preflight.Verdict`, or ``None`` when the MV declares no check.

    The gate's subject is the MV's INPUTS, streamed per input node (never the materialized output):
    a SQL-expressible check pushes down as an engine-side count probe over the named input node; a
    non-SQL check opens one lazy Arrow stream per input and short-circuits through the compiled
    hook. The two strategies must reach the same verdict for a dataset (REQ-964). The input nodes
    are the SQL-lineage inputs of the view as its definition names them — the names the check is
    written against. ``select`` (the build's physical tree) has had its replica-served inputs renamed to their replicas
    (REQ-1912), so it stands in only for a join-pattern view, which has no SQL of its own; each
    input is addressed where the engine reads it at the read (``preflight_eval``)."""
    source = getattr(mv, "preprocess", None)
    if (source is None or not source.strip()) and not mv.hold_on_failing_checks:
        return None  # REQ-2133: a view that holds on failing checks is checked without one

    from provisa.events.lineage import extract_inputs  # noqa: PLC0415
    from provisa.events.processor import NodeContext  # noqa: PLC0415
    from provisa.mv.preflight_eval import evaluate_streams  # noqa: PLC0415

    ctx = NodeContext(node=mv.id, kind="mv", claimed=[], prior_hash=None)
    inputs = sorted(extract_inputs(mv.sql or select, "postgres"))
    return await evaluate_streams(
        engine,
        source,
        inputs,
        ctx,
        product_ids=mv.product_ids,
        hold=mv.hold_on_failing_checks,  # REQ-2133
        table_id=mv.table_id,
    )


class SealedBuildRefused(ValueError):
    """REQ-2120: a build sealed at a business day's close asked of a view that names no
    calendar -- the calendar is what says when that day closes."""

    def __init__(self, mv_id: str) -> None:
        self.mv_id = mv_id
        super().__init__(
            f"MV {mv_id!r} names no calendar: a build sealed at a business day's close needs one"
        )


class SealedBuildNotDone(ValueError):
    """REQ-2120: a build sealed at a business day's close that appended nothing -- another
    instance held the view's build, nothing it reads changed since its last build, or this
    process is stopping -- so no version is recorded at that close."""

    REASONS = {
        "held": "another build of it holds its claim",
        "unchanged": "nothing it reads changed since its last build",
        "stopping": "the server is stopping",
    }

    def __init__(self, mv_id: str, day: date, reason: str) -> None:
        self.mv_id, self.day, self.reason = mv_id, day, reason
        super().__init__(f"MV {mv_id!r} was not sealed at {day}'s close: {self.REASONS[reason]}")


async def _sealed_stamp(mv: MVDefinition, day: date, store) -> datetime:  # REQ-2120
    """The append stamp of ``mv``'s build sealed at business day ``day``'s close: the end of its
    calendar's window for that date (REQ-2111: the day's close in its zone), as the event loop's
    periodic seal stamps it (``events.handlers.make_mv_bitemporal_generate``). The calendar is
    its latest version in the model store ``store``."""
    from provisa.core.repositories import calendar as calendar_repo
    from provisa.events.calendars import calendar_of, window_for_date

    if mv.calendar is None:
        raise SealedBuildRefused(mv.id)
    if mv.grain is None:
        raise ValueError(f"MV {mv.id!r}: calendar declared without a grain")
    if store is None:
        raise ValueError(f"MV {mv.id!r}: a sealed build reads its calendar from the model store")
    async with store.acquire() as conn:
        row = await calendar_repo.get_latest(conn, mv.calendar)
    if row is None:
        raise ValueError(f"unknown calendar {mv.calendar!r}")
    sealed = window_for_date(calendar_of(row), mv.grain, day, business_day=mv.business_day_grain)
    if sealed is None:
        raise ValueError(
            f"MV {mv.id!r}: calendar {mv.calendar!r} has no {mv.grain} window on {day}"
        )
    return sealed.end


async def _create_keyed(engine, mv: MVDefinition, rows: _Rows, reason: str) -> bool:
    """Create the view's store table through the engine's reconcile, keyed by ``view_key``, as
    the event loop's reconcile keeps it (REQ-970). False when the engine gives no column types to
    create it from -- the reconcile then skips the view too, so neither keys its table."""
    columns = rows.columns or await output_columns(engine, rows.select, reason=reason)
    if not columns:
        return False
    await engine.reconcile_mv_table(
        schema=mv.target_schema,
        table=mv.target_table,
        columns=columns,
        pk_columns=view_key(mv) or None,
    )
    return True


async def refresh_mv(  # REQ-135, REQ-160, REQ-235, REQ-879, REQ-1760
    engine,
    mv: MVDefinition,
    registry: MVRegistry,
    store=None,
    writer: str | None = None,
    ledger=None,
    *,
    full: bool = False,
    window: date | None = None,
) -> None:
    """Refresh a single MV through the engine terminal.

    ``full`` (REQ-2109): a view inheriting its versions ignores its watermark and rebuilds every
    valid date, its tombstones unconfined -- what a row moved between dates or a source that
    hard-deletes needs (``mv.bitemporal_inherit``). Every other view's refresh is full already.

    ``window`` (REQ-2120): build the view sealed at that business day's close -- its append
    stamped by the end of its calendar's window for that date (:func:`_sealed_stamp`), not the
    wall clock. Refused, raised before anything is claimed or recorded, for a view that names
    no calendar (:class:`SealedBuildRefused`), an unknown calendar, or a date its calendar has
    no window on.

    First refresh: CREATE TABLE AS SELECT.
    Subsequent: DELETE FROM target; INSERT INTO target SELECT.
    Skips materialization if source row count exceeds max_rows.

    Each statement is authorized as the system's own work, pinned to its text (REQ-2302), not a
    per-role governance claim: a refresh always runs unrestricted by design (REQ-1756), with
    governance enforced on read of the MV, not on this landing write. A view whose definition is
    not the registered one is refused (:func:`_require_registered_definition`).

    REQ-879, REQ-1922: when ``store`` (the org's MODEL store) and ``ledger`` (its region's STATE
    store) are provided and the MV is on the ``shared`` consistency tier, the refresh is driven
    off an ATOMIC CLAIM on the region's ``mv_build_state`` row — exactly one instance of the
    region's fleet refreshes a given MV at a time, and the row names the region that built it. A
    second concurrent instance sees the live lease, its claim returns 0 rows, and it skips. The
    result is finalized with a FENCED COMMIT (only while this instance still owns a live lease);
    a lost lease discards the result rather than clobbering a newer refresh. When ``store`` is
    None or the MV is ``distributed``, refresh is per-instance (the distributed tier).

    REQ-877, REQ-1922: ``ledger`` is the org region's STATE store, which holds the row-delta
    ledger; ``store`` is its MODEL store, which holds the view's catalog row."""
    from provisa.core import refresh_gate  # noqa: PLC0415

    with refresh_gate.refresh() as admitted:
        if not admitted:
            log.info("MV %s: not refreshed, this process is stopping", mv.id)
            if window is not None:
                raise SealedBuildNotDone(mv.id, window, "stopping")
            return
        await _refresh_mv(engine, mv, registry, store, writer, ledger, full=full, window=window)


async def _refresh_mv(
    engine,
    mv: MVDefinition,
    registry: MVRegistry,
    store,
    writer: str | None,
    ledger,
    *,
    full: bool,
    window: date | None,
) -> None:
    """:func:`refresh_mv`, once it is admitted."""
    from provisa.mv.input_signals import (  # noqa: PLC0415
        WatermarkReadError,
        gather_input_signals,
        input_token,
    )

    # REQ-2120: the seal of a build for a business day; None = the wall clock at each append.
    system_ts = await _sealed_stamp(mv, window, store) if window is not None else None

    # A view is built only from inputs the engine reads whole (provisa/mv/readable_inputs.py). A
    # view saved while its inputs were readable can stop being so (a table switched to row-level
    # replication): its refresh then fails here, before anything reaches the engine or the
    # refresh is claimed, with the reason recorded as the view's error — it is not built from
    # whatever rows requests left cached.
    from provisa.api.app import state  # noqa: PLC0415
    from provisa.mv.readable_inputs import (  # noqa: PLC0415
        ViewInputNotReadable,
        require_readable_inputs,
    )

    # REQ-1921: a view naming another region is built and refreshed only there — refused here
    # before anything is claimed or recorded in this region's state.
    from provisa.mv.governed_build import ViewNotBuildable, require_built_here  # noqa: PLC0415

    try:
        require_built_here(mv)
        await require_readable_inputs(mv, state)
    except (ViewNotBuildable, ViewInputNotReadable) as refused:
        registry.mark_refresh_failed(mv.id, str(refused))
        log.error("MV %s not refreshed: %s", mv.id, refused)
        return

    try:
        _require_registered_definition(registry, mv)
    except PermissionError as refused:
        # Recorded on the definition handed in alone: the registered view was not run.
        mv.status = MVStatus.STALE
        mv.last_error = str(refused)
        log.error("MV %s not refreshed: %s", mv.id, refused)
        return

    reason = f"mv_refresh:{mv.id}"

    coordinated = store is not None and ledger is not None and mv.consistency == "shared"
    if coordinated and writer is None:
        from provisa.mv.coordination import INSTANCE_WRITER  # noqa: PLC0415

        writer = INSTANCE_WRITER

    # What this run's rows are of: they are fresh for this definition alone, however the view is
    # defined when it ends. Rows held from another are never kept as they are, nor added to.
    started = started_definition(mv)
    if ledger is not None:
        from provisa.mv.view_rebuild import holds_another  # noqa: PLC0415

        redefined = await holds_another(state, ledger, mv, started)
    else:
        redefined = mv.holds_another(started)

    target = _target_ref(mv)
    start = time.time()

    # Input signals are gathered up front: the input token is both the REQ-881 probe key and
    # the REQ-879 claim dedup key (the REQ-862 stamp of the source state being materialized).
    from provisa.mv.view_inputs import read_tables  # noqa: PLC0415

    # REQ-2281 (amended 2026-12-01): an entity view's build reads its domains' signals itself and
    # rebuilds what moved (``entities.runner``); its hub, links and edges also follow the
    # steward's exclusions and the other views' builds, which no input signal reports. Its
    # refresh is never skipped as already current.
    inputs = [] if mv.entity_view is not None else read_tables(mv, state)
    # REQ-1914: the sources as the model this refresh is governed by was read with them. Its rows
    # take the place of those every worker reads, so it is refused once one has moved.
    from provisa.api.org_runtime import sources_of  # noqa: PLC0415

    sources_at_start = sources_of(state)

    def refuse_moved_inputs() -> None:
        if sources_at_start is not None:
            sources_at_start.refuse_shared({i.source_id for i in inputs})

    try:
        input_signals = await gather_input_signals(engine, inputs)  # REQ-862
    except WatermarkReadError as unread:
        # An input's version cannot be read: the refresh fails before it is claimed or anything
        # is built, with the reason recorded as the view's error like any refresh failure.
        registry.mark_refresh_failed(mv.id, str(unread))
        log.error("MV %s not refreshed: %s", mv.id, unread)
        return
    target_token = input_token(input_signals, inputs)

    if coordinated:
        assert ledger is not None and writer is not None  # coordinated ⇒ both set (see above)
        from provisa.mv.coordination import (  # noqa: PLC0415
            claim_refresh,
            ensure_mv_row,
            finished_build_of_another,
            model_current,
            stored_version,
        )

        # The in-memory registry never writes the control-plane catalog row; seed it here so
        # the atomic claim below has a row to elect on (else 0 rows → permanent STALE).
        assert store is not None  # coordinated ⇒ both stores
        await ensure_mv_row(store, ledger, mv)
        # Another definition's build is replaced only by a worker holding the model as it is
        # stored: one that has not loaded a redefinition yet never overwrites its build.
        held = await stored_version(ledger, mv.id)
        replaces = None
        if finished_build_of_another(held, started.version):
            if not await model_current(store):
                # Recorded as the view's error: a rebuild waiting on it (view_rebuild) ends, and
                # the model this worker loads next registers the view anew and builds it.
                registry.mark_refresh_failed(mv.id, MODEL_BEHIND)
                log.info("MV %s not refreshed: %s", mv.id, MODEL_BEHIND)
                if window is not None:
                    raise SealedBuildNotDone(mv.id, window, "held")
                return
            replaces = held
        claimed = await claim_refresh(
            ledger,
            mv.id,
            writer,
            target_token,
            definition_version=started.version,
            replaces=replaces,
        )
        if not claimed:
            # 0 rows: another fleet instance owns this refresh, or the store already holds this
            # exact input version. Skip — never race a second writer onto the same relation.
            log.info(
                "MV %s: refresh claim not won (owned by another instance or already current) — skip",
                mv.id,
            )
            if window is not None:
                raise SealedBuildNotDone(mv.id, window, "held")
            return

    registry.mark_refreshing(mv.id)

    # Whether this refresh has begun to write the stored rows and not yet recorded them as built:
    # failed then, they are no definition's, the one recorded before included.
    written = False

    def writes() -> bool:
        """The build begins to write the stored rows: so recorded on this process's claim, which
        a stop of the process releases as unfinished (``coordination.release_held``)."""
        if coordinated:
            assert ledger is not None and writer is not None
            from provisa.mv.coordination import note_written  # noqa: PLC0415

            note_written(ledger, mv.id, writer, started.version)
        return True

    try:
        # REQ-881: probe-freshness gate — skip the expensive rebuild when every source reports
        # an unchanged input token. Runs before the size-count probe so even that is skipped.
        if mv.freshness_mode in ("probe", "ttl_probe"):
            if target_token is not None and target_token == mv.last_input_token and not redefined:
                if coordinated:
                    assert ledger is not None and writer is not None
                    # Advance the shared version + release the lease without a rebuild.
                    from provisa.mv.coordination import commit_refresh  # noqa: PLC0415

                    await commit_refresh(
                        ledger,
                        mv.id,
                        writer,
                        row_count=mv.row_count if mv.row_count is not None else 0,
                        input_version=target_token,
                        definition_version=started.version,
                        snapshot_id=None,
                        unchanged=True,
                    )
                registry.mark_unchanged(mv.id, started)
                log.info("MV %s: sources unchanged (probe) — skipped rebuild", mv.id)
                if window is not None:
                    raise SealedBuildNotDone(mv.id, window, "unchanged")
                return

        # REQ-1047: storage guard — refuse to materialize for an org already at its tier's
        # platform-storage allowance. Sits beside the row guard below because the two bound
        # different quantities: max_rows bounds THIS MV, the quota bounds everything the org has
        # accumulated on the operator's disk. Both refuse rather than truncate, and neither
        # applies to an org materializing into a store it owns (REQ-1048).
        from provisa.core.request_context import current_org  # noqa: PLC0415
        from provisa.storage.quota import require_storage_headroom  # noqa: PLC0415

        org_id = current_org.get()
        if org_id is not None:
            from provisa.api.errors import ApiError  # noqa: PLC0415

            try:
                await require_storage_headroom(org_id, operation=f"MV {mv.id} refresh")
            except ApiError as quota_exc:
                # Held as MV state rather than propagated: a refresh runs on the scheduler, where
                # there is no request to answer with a 507. The message is the one the org sees on
                # the MV, and it names the same two exits the API rejection does.
                if coordinated:
                    assert ledger is not None and writer is not None
                    from provisa.mv.coordination import release_refresh  # noqa: PLC0415

                    await release_refresh(ledger, mv.id, writer, quota_exc.detail)
                mv.status = MVStatus.SKIPPED_QUOTA
                mv.last_error = str(quota_exc.detail)
                log.warning("MV %s: %s", mv.id, quota_exc.detail)
                return

        # REQ-2281 (amended 2026-12-01): an entity view is built by the entity build, its
        # definition naming only its inputs -- refreshed, claimed and recorded here as any view.
        if mv.entity_view is not None:
            from provisa.entities.views import build as entity_build  # noqa: PLC0415

            written = writes()
            await entity_build(state, *mv.entity_view)
            row_count = await _landed_count(engine, mv, reason)
            if coordinated:
                assert ledger is not None and writer is not None
                from provisa.mv.coordination import commit_refresh  # noqa: PLC0415

                if not await commit_refresh(
                    ledger,
                    mv.id,
                    writer,
                    row_count=row_count,
                    input_version=target_token,
                    definition_version=started.version,
                    snapshot_id=None,
                ):
                    log.warning("MV %s: lease lost during refresh — result discarded", mv.id)
                    return
            if registry.mark_refreshed(mv.id, row_count, started):
                mv.last_input_token = target_token  # REQ-881
            return

        # REQ-2249: a view kept by its code resolver's @change function is refreshed through it --
        # whole, or by the cursor stored after its last successful run -- never recomputed here.
        from provisa.mv.change_refresh import kept_by_change, refresh_by_change  # noqa: PLC0415

        kept = await kept_by_change(state, mv)
        if kept is not None:
            written = writes()
            await refresh_by_change(state, engine, mv, kept, full=full or redefined)
            row_count = await _landed_count(engine, mv, reason)
            if coordinated:
                assert ledger is not None and writer is not None
                from provisa.mv.coordination import commit_refresh  # noqa: PLC0415

                if not await commit_refresh(
                    ledger,
                    mv.id,
                    writer,
                    row_count=row_count,
                    input_version=target_token,
                    definition_version=started.version,
                    snapshot_id=None,
                ):
                    log.warning("MV %s: lease lost during refresh — result discarded", mv.id)
                    return
            if registry.mark_refreshed(mv.id, row_count, started):
                mv.last_input_token = target_token  # REQ-881
            return

        # REQ-2109: a view inheriting its versions rebuilds only the valid dates its input changed
        # since its watermark; with none changed nothing is appended.
        inherited = await _inherited(engine, mv, reason, full or redefined)
        if inherited is not None and inherited.select is None:
            if coordinated:
                assert ledger is not None and writer is not None
                from provisa.mv.coordination import commit_refresh  # noqa: PLC0415

                await commit_refresh(
                    ledger,
                    mv.id,
                    writer,
                    row_count=mv.row_count if mv.row_count is not None else 0,
                    input_version=target_token,
                    definition_version=started.version,
                    snapshot_id=None,
                    unchanged=True,
                )
            registry.mark_unchanged(mv.id, started)
            log.info("MV %s: no input row changed since its watermark — nothing appended", mv.id)
            if window is not None:
                raise SealedBuildNotDone(mv.id, window, "unchanged")
            return
        # The build's SELECT, built once: the size guard probes it and the build reads it (a
        # column transform's rows are computed for it, REQ-2131 -- once a refresh, not twice).
        select = (
            inherited.select
            if inherited is not None and inherited.select is not None
            else await _build_refresh_sql(mv, engine)
        )
        # Size guard: probe source count before materializing
        source_count = await _probe_source_count(engine, select, reason=reason)
        if source_count > mv.max_rows:
            log.warning(
                "MV %s source has %d rows (max_rows=%d) — skipping materialization",
                mv.id,
                source_count,
                mv.max_rows,
            )
            if coordinated:
                assert ledger is not None and writer is not None
                from provisa.mv.coordination import release_refresh  # noqa: PLC0415

                await release_refresh(ledger, mv.id, writer, None)
            mv.status = MVStatus.SKIPPED_SIZE
            mv.last_error = f"Source row count {source_count} exceeds max_rows {mv.max_rows}"
            return

        from provisa.mv.governed_build import lineage_sql  # noqa: PLC0415

        # REQ-862
        _emit_column_lineage_span(mv, lineage_sql(mv, select), str(start), input_signals)

        # REQ-1165: preflight CHECK — gate the materialization before any write. A SQL-expressible
        # check pushes down as a count probe over the SELECT (engine-side, no rows to Python); a
        # non-SQL check streams the SELECT as Arrow batches and short-circuits. Anything but CONTINUE
        # skips the rebuild: ABORT is a fatal reject (STALE + error), QUARANTINE a non-fatal hold —
        # neither writes the target, mirroring the size-guard skip above.
        verdict = await _evaluate_preflight(engine, mv, select)
        if verdict is not None and not verdict.is_continue:
            if coordinated:
                assert ledger is not None and writer is not None
                from provisa.mv.coordination import release_refresh  # noqa: PLC0415

                await release_refresh(ledger, mv.id, writer, verdict.reason)
            detail = f"preflight {verdict.decision.value}" + (
                f": {verdict.reason}" if verdict.reason else ""
            )
            if verdict.is_abort:
                registry.mark_refresh_failed(mv.id, detail)  # STALE + last_error (fatal reject)
            else:
                mv.status = MVStatus.SKIPPED_PREFLIGHT  # non-fatal hold
                mv.last_error = detail
            log.warning("MV %s: %s — materialization skipped", mv.id, detail)
            return

        refuse_moved_inputs()
        log_build: _LogBuild | None = None
        if mv.bitemporal is not None:
            known = None
            if ledger is not None:
                from provisa.mv.coordination import forget_log, log_since  # noqa: PLC0415

                if coordinated:
                    known = await log_since(ledger, mv.id, started.version)
                else:
                    await forget_log(ledger, mv.id)  # this instance's own log, on no record
            log_build = await _log_build(
                engine, mv, select, system_ts, known, redefined=redefined, reason=reason
            )
            system_ts = log_build.stamp
        broker = _mv_store_broker(engine)
        if broker is not None:
            # REQ-1901: the store is an embedded DuckDB file the engine connection never ATTACHes —
            # the engine computes the fresh rows, the broker writes them into the store.
            _require_broker_target(mv)
            existing = await _target_columns(engine, mv, reason)
            table_exists = existing is not None
            prev_rows = await _snapshot_prev_rows(
                engine, mv, ledger, target, table_exists=table_exists, reason=reason
            )
            plan = (
                _bitemporal_plan(mv, target, _stamp(system_ts), inherited)
                if mv.bitemporal is not None
                else _replace_plan(mv, target)
            )

            def begun(existing: list[str] | None, names: list[str]) -> list[str]:
                """``plan``, asked for once the rows are read, as the stored ones are replaced."""
                nonlocal written
                written = writes()
                return plan(existing, names)

            row_count = await _in_executor(
                lambda: _write_via_broker(engine, broker, mv, select, begun, reason)
            )
            if mv.bitemporal is None and hasattr(engine, "reconcile_mv_metadata"):
                await engine.reconcile_mv_metadata(
                    schema=mv.target_schema,
                    table=mv.target_table,
                    pk_columns=list(getattr(mv, "primary_key", []) or []) or None,
                )
        else:
            # Ensure the target schema exists before the CTAS. The store's MV-cache schema is created on
            # demand (it need not pre-exist — e.g. a fresh deployment where no source has landed yet).
            await run_as_system(
                engine,
                _create_schema_tree(engine, mv.target_catalog, mv.target_schema),
                reason,
            )

            # Check if target table exists, and its existing shape.
            probed = await _target_columns(engine, mv, reason)
            table_exists = probed is not None
            existing_cols = probed if probed is not None else []

            # REQ-877: snapshot the prior landed rows BEFORE any mutation, so the post-refresh diff sees
            # the true previous state (empty unless this MV captures deltas and the target exists).
            prev_rows = await _snapshot_prev_rows(
                engine, mv, ledger, target, table_exists=table_exists, reason=reason
            )

            async with _rows_read(engine, mv, select, reason) as rows:
                written = writes()
                if mv.bitemporal is not None:
                    # REQ-1162: append-only bitemporal maintenance — never DELETE/UPDATE the history.
                    await _refresh_bitemporal(
                        engine,
                        mv,
                        target,
                        rows.select,
                        table_exists,
                        existing_cols,
                        system_ts=system_ts,
                        reason=reason,
                        inherited=inherited,
                    )
                else:
                    # DELETE+INSERT only reconciles rows, not shape. If the view SQL was edited so its
                    # column set no longer matches the existing target (count or names), INSERT would
                    # mismatch — "table T has N columns but M values were supplied". Rebuild instead.
                    if table_exists:
                        new_cols = (
                            await run_as_system(
                                engine,
                                shape_probe(rows.select),
                                reason,
                            )
                        ).column_names
                        if new_cols != existing_cols:
                            log.info(
                                "MV %s: target %s shape drifted (%d→%d cols) — rebuilding",
                                mv.id,
                                target,
                                len(existing_cols),
                                len(new_cols),
                            )
                            await run_as_system(
                                engine,
                                drop_table(mv.stored_table()),
                                reason,
                            )
                            table_exists = False

                    if not table_exists and hasattr(engine, "reconcile_mv_table"):
                        # REQ-970: the store table is created as the event loop's reconcile keeps it
                        # -- its columns and its key (declared, or its GROUP BY's) -- and then filled.
                        # A CREATE TABLE AS built it with no key, which that reconcile took for drift:
                        # it dropped and re-created the table empty while the view read as fresh.
                        table_exists = await _create_keyed(engine, mv, rows, reason)
                    if table_exists:
                        await _replace_rows(engine, mv, rows, reason)
                    else:
                        await run_as_system(
                            engine,
                            create_as(mv.stored_table(), rows.select),
                            reason,
                        )
            if mv.bitemporal is None:
                # REQ-1652/1654/1655: the MV's keys, descriptions and tags converge onto the store table
                # it was just created in (or refreshed into) -- on a store that can hold them.
                if hasattr(engine, "reconcile_mv_metadata"):
                    await engine.reconcile_mv_metadata(
                        schema=mv.target_schema,
                        table=mv.target_table,
                        pk_columns=view_key(mv) or None,
                    )

            # Get row count
            row_count = (
                await run_as_system(
                    engine,
                    count_rows(mv.stored_table()),
                    reason,
                )
            ).rows[0][0]

        if log_build is not None:
            await _require_superseded(engine, mv, log_build, reason)
        refuse_moved_inputs()  # rows read of where one is now are not marked as of this model
        duration = time.time() - start
        if coordinated:
            assert ledger is not None and writer is not None
            # FENCED COMMIT: finalize only while this instance still owns a live lease. A lost
            # lease (slow / crashed-then-revived) discards the result — never clobber a newer refresh.
            from provisa.mv.coordination import commit_refresh  # noqa: PLC0415

            since = None if log_build is None else await _log_since(engine, mv, log_build, reason)
            committed = await commit_refresh(
                ledger,
                mv.id,
                writer,
                row_count=row_count,
                input_version=target_token,
                definition_version=started.version,
                snapshot_id=None,
                log_since=since,
            )
            if not committed:
                log.warning("MV %s: lease lost during refresh — result discarded (fencing)", mv.id)
                return
        if registry.mark_refreshed(mv.id, row_count, started):
            mv.last_input_token = target_token  # REQ-881
        written = False
        log.info(
            "Refreshed MV %s: %d rows in %.1fs",
            mv.id,
            row_count,
            duration,
        )
        if store is not None and ledger is not None:
            # REQ-2015: its indexes follow the landing, never in it. Without its stores a view has
            # no build row to keep them on.
            from provisa.mv.view_indexes import plan_view_indexes  # noqa: PLC0415

            await plan_view_indexes(engine, mv, model_db=store, state_db=ledger, served=state)
        await _post_refresh_delta_capture(
            engine, mv, ledger, prev_rows, target, reason=reason
        )  # REQ-877
    except SealedBuildNotDone:
        raise  # its claim is already released and the view is unchanged, not failed
    except Exception as e:
        if coordinated:
            assert ledger is not None and writer is not None
            from provisa.mv.coordination import release_refresh  # noqa: PLC0415

            await release_refresh(
                ledger, mv.id, writer, str(e), written=started.version if written else None
            )
        registry.mark_refresh_failed(mv.id, str(e))
        if written:
            from provisa.mv.view_rebuild import left_unfinished  # noqa: PLC0415

            left_unfinished(registry, mv.id, started.version)
        log.exception("Failed to refresh MV %s", mv.id)


#: The failure of a refresh that would replace another definition's rows on a worker behind the
#: model as stored: a caller that loads that model may ask for the refresh again.
MODEL_BEHIND = (
    "its stored rows are of another definition and this worker has not loaded "
    "the model stored yet: it is built once it has"
)


def refresh_failure(mv: MVDefinition) -> str | None:
    """Why ``mv``'s refresh did not leave it built, as recorded on the view — or None when it
    did. :func:`refresh_mv` never raises; a caller that must answer for the refresh (the admin
    mutation) reads the outcome here."""
    return mv.last_error


async def reclaim_removed_mvs(  # REQ-234
    engine,
    registry: MVRegistry,
    config_mv_ids: set[str],
) -> list[str]:
    """Drop backing tables for MVs removed from config.

    Compares registry against current config MV IDs. MVs in the registry
    but not in config are removed and their backing tables dropped.

    Returns list of reclaimed MV IDs.
    """
    registry_ids = {mv.id for mv in registry.all()}
    removed_ids = registry_ids - config_mv_ids
    reclaimed = []
    for mv_id in removed_ids:
        mv = registry.get(mv_id)
        if mv is None:
            continue
        target = _target_ref(mv)
        try:
            await _store_statement(
                engine,
                drop_table(mv.stored_table(), if_exists=True),
                f"mv_reclaim:{mv_id}",
            )
            log.info("Reclaimed removed MV %s — dropped %s", mv_id, target)
        except Exception:
            log.exception("Failed to drop table for removed MV %s", mv_id)
        reclaimed.append(mv_id)
    # Remove from registry
    for mv_id in reclaimed:
        registry.unregister(mv_id)
    return reclaimed


async def detect_orphans(  # REQ-234
    engine,
    registry: MVRegistry,
    schema_name: str,
    catalog: str,
) -> list[str]:
    """Detect orphan tables in the MV cache schema not tracked by the registry.

    ``catalog`` is required: the store catalog is the ACTIVE engine's
    (``materialize_store_target``), and a ``postgresql`` default silently swept a catalog no
    Trino/DuckDB deployment has.

    Returns list of orphan table names.
    """
    broker = _mv_store_broker(engine)
    if broker is not None:
        # An embedded DuckDB-file store creates a view schema with the first view built into it
        # (write_mv). Until then the schema is not there, and ``SHOW TABLES FROM`` it is a
        # catalog error -- every sweep of a deployment whose views had not yet been built logged
        # "Error in MV reclamation loop". The store is asked what it holds: nothing, there.
        actual_tables = set(await _in_executor(lambda: broker.tables(schema_name)))
    else:
        listed = await engine.execute_engine(
            _list_tables_tree(engine, catalog, schema_name),
            authorization=catalog_read_auth(f"mv_detect_orphans:{catalog}.{schema_name}"),
        )
        actual_tables = {row[0] for row in listed.rows}

    # REQ-1921: a view naming another region is kept only there — a copy of it here (left when
    # its region changed) is an orphan of this region's store like a removed view's.
    from provisa.federation.replica_converge import builds_here

    from provisa.mv.governed_build import staged_table  # noqa: PLC0415

    # REQ-2108: a view's DIRECT build stages its rows beside it; the staged table is the view's.
    here = [mv for mv in registry.all() if builds_here(mv.region)]
    known_tables = {mv.target_table for mv in here} | {staged_table(mv) for mv in here}
    orphans = actual_tables - known_tables
    if orphans:
        log.warning(
            "Detected %d orphan tables in %s.%s: %s",
            len(orphans),
            catalog,
            schema_name,
            orphans,
        )
    return sorted(orphans)


async def drop_expired_orphans(  # REQ-234
    engine,
    orphan_tracker: dict[str, float],
    orphan_tables: list[str],
    grace_period: int,
    schema_name: str,
    catalog: str,
) -> list[str]:
    """Drop orphan tables that have exceeded the grace period.

    Args:
        engine: EngineRuntime terminal.
        orphan_tracker: Dict mapping orphan table name to first-seen timestamp.
        orphan_tables: Current list of orphan table names.
        grace_period: Seconds to wait before dropping.
        schema_name: MV cache schema name.
        catalog: the engine catalog.

    Returns list of dropped table names.
    """
    now = time.time()
    dropped = []

    # Track newly discovered orphans
    for table in orphan_tables:
        if table not in orphan_tracker:
            orphan_tracker[table] = now

    # Remove tables no longer orphaned
    for table in list(orphan_tracker):
        if table not in orphan_tables:
            del orphan_tracker[table]

    # Drop orphans past grace period
    for table, first_seen in list(orphan_tracker.items()):
        if (now - first_seen) >= grace_period:
            orphan = exp.table_(table, db=schema_name, catalog=catalog, quoted=True)
            target = orphan.sql(dialect="postgres")
            try:
                await _store_statement(
                    engine,
                    drop_table(orphan, if_exists=True),
                    f"mv_drop_expired_orphan:{target}",
                )
                log.info("Dropped expired orphan table %s", target)
                dropped.append(table)
            except Exception:
                log.exception("Failed to drop orphan table %s", target)
            del orphan_tracker[table]

    return dropped


async def reclamation_loop(  # REQ-234
    registries: Callable[[], list[tuple[Any, MVRegistry]]],
    check_interval: int = 30,
    config_mv_ids: set[str] | None = None,
    should_run: Callable[[], bool] | None = None,
    engine_serving: Callable[[], Awaitable[bool]] | None = None,
    removed_entities: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Background STORAGE-RECLAMATION loop (REQ-234): drop MV tables removed from config and
    reap orphaned MV tables past their grace period. It NO LONGER refreshes MVs — the event loop
    (provisa/events) is the sole MV compute path (REQ-966: event-driven recompute-to-current), and
    each MV's periodic cadence is its event-loop poll job (poll_seconds = refresh_interval), so a
    periodic refresh here would double-compute the same target table. Reclamation is separate GC and
    is not expressible as an MV, so it stays a dedicated loop.

    Args:
        registries: Asked at each sweep: every org environment's MV registry (REQ-1266: each
            org's views are its own), each with the EngineRuntime terminal its store is reached
            through for the reclamation DDL.
        check_interval: Seconds between reclamation sweeps.
        config_mv_ids: Set of MV IDs from current config (for removed-MV reclamation).
        should_run: Asked before each sweep (REQ-1900). The sweep drops tables in the SHARED
            materialization store, so of N worker processes one runs it: the server passes its
            scheduler holder's ``holds``. ``None`` sweeps every time.
        engine_serving: Asked before each sweep, after ``should_run`` (REQ-1448). On the hosted
            control plane the store is reached through a shard that idles to zero, and a sweep
            that dialed it then went to the released pod's IP every time; the server passes
            ``engine_wake.attach_if_serving``, which attaches the terminal to a live coordinator
            without waking one. False leaves the sweep for a later one. ``None`` sweeps every
            time.
        removed_entities: Run at the end of each sweep (REQ-2281): drops the tables of the entities
            that were removed, which stand in the replicas schema this sweep judges nothing of
            (``entities.removal.RemovedTables``). ``None`` drops none.
    """
    from provisa.federation.replica_address import is_replicas_schema

    # Each schema's orphans apart: a sweep of one forgets every table that is not its own.
    trackers: dict[tuple[str, str], dict[str, float]] = {}

    while True:
        try:
            if should_run is not None and not should_run():
                await asyncio.sleep(check_interval)
                continue
            if engine_serving is not None and not await engine_serving():
                await asyncio.sleep(check_interval)
                continue
            for engine, registry in registries():
                # Reclaim removed MVs if config IDs provided
                if config_mv_ids is not None:
                    await reclaim_removed_mvs(engine, registry, config_mv_ids)

                # Orphan detection across all enabled MVs
                schemas_seen: set[tuple[str, str]] = set()
                for mv in registry.all():
                    # REQ-1915: the replicas schema, where entity views are stored, holds the
                    # copies of source tables too. Those are convergence's to drop.
                    if not is_replicas_schema(mv.target_schema):
                        schemas_seen.add((mv.target_catalog, mv.target_schema))
                for catalog, schema in schemas_seen:
                    orphans = await detect_orphans(engine, registry, schema, catalog)
                    # Use shortest grace period from any registered MV
                    all_mvs = registry.all()
                    grace = min(
                        (m.orphan_grace_period for m in all_mvs),
                        default=86400,
                    )
                    await drop_expired_orphans(
                        engine,
                        trackers.setdefault((catalog, schema), {}),
                        orphans,
                        grace,
                        schema,
                        catalog,
                    )
        except Exception:
            log.exception("Error in MV reclamation loop")
        if removed_entities is not None:
            # Of its own: a views schema that could not be swept leaves these to be dropped.
            try:
                await removed_entities()
            except Exception:
                log.exception("Error in the sweep of removed entities' tables")
        await asyncio.sleep(check_interval)
