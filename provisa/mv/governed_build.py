# Copyright (c) 2026 Kenneth Stott
# Canary: c05399be-4e60-4380-aae3-6742ddd7028a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SELECT a build of a SQL-defined view runs (REQ-133, REQ-1912, REQ-1921, REQ-1922).

Every build of a view — the scheduled event-loop compute, a refresh, a bitemporal append — reads
its inputs with the statement this module gives, and only through it.

Where the platform declares regions, a build is its region's own work, governed as the
organisation's administrator with that region as its region attribute
(:mod:`provisa.core.region_admin`; REQ-1921, A VIEW MAY NAME A REGION): the view's SQL as defined
goes through the first stage of the one pipeline (``govern_statement``) as that identity, so each
region's copy holds what an administrator in that region may see. Its inputs are then made
readable exactly as a read's are (``query_residency.ensure_resident``): an input another region
keeps a replica of is read from that replica there, one it reads in place is read in place under
the same governance, and one that cannot be read is refused naming its region — never fetched
here unfiltered. With no platform regions the build is governed the same way, as the
administrator in the one default region: its definition is read as a direct statement reads it,
so a search table it reads is read under its arguments (REQ-1922).
"""

# Requirements: REQ-133, REQ-1912, REQ-1921, REQ-1922, REQ-2108, REQ-2131

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.audit.context import SystemReader, read_as
from provisa.compiler.temp_tables import in_no_session

if TYPE_CHECKING:
    from provisa.mv.models import MVDefinition


@read_as(SystemReader.VIEW_REFRESH)  # REQ-203: its rows are every reader's, whoever asked
@in_no_session  # nor is a name in it what the session that asked holds under it (REQ-615)
async def view_build_sql(mv: "MVDefinition", engine: Any) -> exp.Expr:
    """The engine statement a build of ``mv`` lands from (the landing itself is the system's
    write), as its physical tree (REQ-913): its definition through the one pipeline as the
    administrator, its inputs made readable as the administrator's read's are. ``engine`` is the
    engine runtime it lands through; each statement built over the tree is written once by its
    ``render``. The tree is the plan's: a statement built over it embeds a copy
    (``store_sql.beneath_head``)."""
    from provisa.api.app import state
    from provisa.federation.execution_auth import plan_authorization, refuse_moved
    from provisa.federation.query_residency import prepare_engine_residency

    from provisa.transpiler.router import Route

    require_built_here(mv)
    plan = await _governed_plan(state, mv)
    if plan.route != Route.DIRECT:
        # Its inputs are made readable as the administrator's read's are, before it runs.
        await prepare_engine_residency(state, plan)
        plan.refuse_moved()  # REQ-1914
        refuse_moved(plan_authorization(plan))
        assert plan.physical_tree is not None  # an ENGINE plan always carries it
    if plan.columns is not None:
        # REQ-2131: a column transform's outputs are computed by its function, not the engine:
        # the build's rows are read and transformed through the one pipeline's terminal, however
        # the definition routes, and the engine lands the view from them. Recomputed at each
        # build, so at each refresh.
        return await _transformed_rows_sql(state, mv, plan, engine)
    if plan.route == Route.DIRECT:
        return await _staged_direct_build(state, mv, plan, engine)
    return plan.physical_tree


async def _typed_columns(mv: "MVDefinition", plan: Any, dialect: str) -> list[tuple[str, str]]:
    """The (name, type) each result column of ``plan`` lands as on an engine of ``dialect``, from
    the model."""
    shape = await plan.result_shape()
    if shape is None:
        raise ViewNotBuildable(mv.id, "its result columns cannot be typed from the model")
    given = {name for call in plan.columns.calls for name, _ in call.outputs}
    return [
        (name, _declared_landing(declared, dialect, stated=name in given))
        for name, declared in shape
    ]


def _declared_landing(declared: str, dialect: str, *, stated: bool) -> str:
    """The type a result column the model types ``declared`` lands as on an engine of ``dialect``
    (REQ-826): a decimal at its size where that size is a declaration -- a registered column's, a
    CAST's, or ``stated`` by a column transform for its output -- and as one with no size where it
    is the annotation of an expression, whose size is no engine's (``result_shape``)."""
    from provisa.compiler.result_shape import RegisteredType, StatedType
    from provisa.core.ir_types import landing_type, to_ir

    if to_ir(declared) != "numeric":
        return str(declared)
    if isinstance(declared, RegisteredType):
        return landing_type(str(declared), dialect, declared.native)
    sized = stated or isinstance(declared, StatedType)
    return landing_type(str(declared) if sized else "numeric", dialect)


async def _transformed_shape_sql(mv: "MVDefinition", plan: Any, engine: Any) -> exp.Select:
    """A statement with the view's columns, typed, and no rows: its shape, with nothing run."""
    from provisa.core.ir_types import to_physical

    # The engine's SQL dialect as SQLAlchemy names it, as command_localize renders its casts.
    physical = "postgresql" if engine.dialect == "postgres" else engine.dialect
    items = [
        exp.Alias(
            this=exp.Cast(
                this=exp.Null(),
                to=exp.DataType.build(to_physical(ir, physical), dialect=engine.dialect),
            ),
            alias=exp.to_identifier(name, quoted=True),
        )
        for name, ir in await _typed_columns(mv, plan, engine.dialect)
    ]
    return exp.select(*items).where(exp.false())


async def _transformed_rows_sql(
    state: Any, mv: "MVDefinition", plan: Any, engine: Any
) -> exp.Select:
    """The engine statement that reads ``plan``'s rows, its column transforms applied: the rows
    landed in the org's cache schema for the build, dropped after it."""
    from provisa.api_source.engine_cache import (
        cache_location,
        ensure_cache_schema,
        org_cache_schema,
        resolved_cache_catalog,
        schedule_drop,
    )
    from provisa.executor.redirect import RedirectConfig
    from provisa.pgwire._pipeline import _execute_plan

    result = await _execute_plan(plan)
    columns = await _typed_columns(mv, plan, engine.dialect)
    rows = [dict(zip(result.column_names, row)) for row in result.rows]
    # Where a statement's own landed rows go -- a code table's among them -- not the view store.
    loc = cache_location(mv.id, resolved_cache_catalog(engine), org_cache_schema(state))
    # Named by its columns: the landing creates a table only where none is, and the last build's
    # stays until its drop. A build of another shape (a definition changed, or a rule that keeps
    # another input, REQ-2131) lands beside it, never into it.
    shape = hashlib.sha256(json.dumps([mv.id, columns]).encode()).hexdigest()[:32]
    table = f"mv_columns_{shape}"
    with engine.isolated_sync() as conn:
        ensure_cache_schema(conn, loc)
    await engine.land_source_table(schema=loc.schema, table=table, columns=columns, rows=rows)
    # The build that reads it runs now; an hour outlasts it.
    schedule_drop(engine, loc, table, 3600, RedirectConfig.from_env())
    landed = exp.Table(
        this=exp.to_identifier(table, quoted=True),
        db=exp.to_identifier(loc.schema),
        catalog=exp.to_identifier(loc.catalog),
    )
    return exp.select(exp.Star()).from_(landed)


def staged_table(mv: "MVDefinition") -> str:
    """The table a DIRECT build's rows are staged in, beside the view's own table (REQ-2108)."""
    assert mv.target_table is not None  # set by MVDefinition.__post_init__
    from provisa.federation.replica_address import STAGED_SUFFIX

    return f"{mv.target_table}{STAGED_SUFFIX}"


def lineage_sql(mv: "MVDefinition", select: exp.Expr) -> str | exp.Expr:
    """What a build's column lineage is read from: its statement's tree (the query beneath any
    routines head), or for a staged DIRECT build (which reads only :func:`staged_table`) the
    view's definition, which names what it derives from (REQ-2108)."""
    from provisa.transpiler.pg_forms_geometric import RoutinesHead

    staged = staged_table(mv)
    if not any(t.name == staged for t in select.find_all(exp.Table)):
        return select.this if isinstance(select, RoutinesHead) else select
    definition = mv.sql or mv.semantic_sql
    assert definition is not None  # a staged build was governed from it
    return definition


async def _staged_direct_build(
    state: Any, mv: "MVDefinition", plan: Any, engine: Any
) -> exp.Select:
    """REQ-2108: a build its definition routes DIRECT (one source reads it all) runs whole at that
    source, on any engine kind, so only its result rows come back. They are landed through the
    store's write face (``land_source_table``) into :func:`staged_table` in the view's store, and
    the engine statement every build step runs reads them from there, unchanged whatever the step
    (create, append, bitemporal version, shape probe, size guard)."""
    from provisa.mv.models import stored_table
    from provisa.pgwire._pipeline import _execute_plan

    result = await _execute_plan(plan)
    columns = await _direct_columns(state, mv, plan, result, engine)
    table = staged_table(mv)
    await engine.land_source_table(
        schema=mv.target_schema,
        table=table,
        columns=columns,
        rows=[dict(zip(result.column_names, row)) for row in result.rows],
    )
    ref = stored_table(
        mv.target_catalog, mv.target_schema, table, catalog_qualified=mv.target_catalog_qualified
    )
    return exp.select(exp.Star()).from_(ref)


async def _direct_columns(
    state: Any, mv: "MVDefinition", plan: Any, result: Any, engine: Any
) -> list[tuple[str, str]]:
    """The staged table's (name, landing type) columns: the source driver's own result types where
    it reports them (``plan.dialect`` spells them). A driver that reports none (the SQLAlchemy
    drivers) leaves the shape to the engine, which reads the same definition's shape with LIMIT 0
    and no rows (REQ-2108).

    A decimal the driver reports with no size (PostgreSQL's names every numeric alike) takes the
    type the engine gives it in that shape, the one the event loop's reconcile keeps the view's
    table at; where the engine reports no types, the size the model declares (REQ-826, A COPY
    KEEPS A DECIMAL'S SIZE). An engine that holds a decimal of no size exactly is not asked."""
    from provisa.core.ir_types import landing_type, to_ir
    from provisa.core.numeric_type import numeric_size_of, numeric_type

    dialect = engine.dialect
    if result.column_types is None:
        shape = await _engine_shape(mv, engine)
        if shape is None:
            raise ViewNotBuildable(
                mv.id, "neither its source nor the engine reports its column types"
            )
        return shape
    columns: list[tuple[str, str]] = []
    unsized: set[int] = set()
    for i, (name, reported) in enumerate(
        zip(result.column_names, result.column_types, strict=True)
    ):
        # The source's spelling as the IR's, then as the engine lands it.
        ir, size = to_ir(reported, plan.dialect), None
        if ir == "numeric" and (size := numeric_size_of(reported)) is not None:
            ir = numeric_type(*size)
        landed = landing_type(ir, dialect)
        if ir == "numeric" and landed != ir:
            unsized.add(i)
        columns.append((name, landed))
    if not unsized:
        return columns
    sized = await _engine_shape(mv, engine) or await _model_shape(mv, plan, dialect)
    return [
        (name, sized[i][1] if i in unsized else landed) for i, (name, landed) in enumerate(columns)
    ]


async def _engine_shape(mv: "MVDefinition", engine: Any) -> list[tuple[str, str]] | None:
    """The typed columns ``mv``'s definition has on the engine, read with no rows."""
    from provisa.mv.store_shape import output_columns

    return await output_columns(
        engine, await view_shape_sql(mv, engine), reason=f"mv_direct_shape:{mv.id}"
    )


async def _model_shape(mv: "MVDefinition", plan: Any, dialect: str) -> list[tuple[str, str]]:
    """The typed columns the model gives ``mv``'s definition (:func:`_declared_landing`). A total
    of a sized decimal, in a view that answers statements by its totals, is a decimal of that
    scale, as every engine that reports its types makes it: a double would not be the total
    (REQ-882)."""
    from provisa.core.numeric_type import numeric_size_of, numeric_type
    from provisa.mv.aggregate_catalog import shape_of

    shape = await plan.result_shape()
    if shape is None:
        raise ViewNotBuildable(mv.id, "its result columns cannot be typed from the model")
    aggregates = shape_of(mv) if mv.sql is not None else None
    totals = (
        {name for (kind, _), name in aggregates.measures.items() if kind == "sum"}
        if aggregates is not None
        else set()
    )
    columns: list[tuple[str, str]] = []
    for name, declared in shape:
        size = numeric_size_of(declared) if name in totals else None
        columns.append(
            (
                name,
                numeric_type(max(size[0], 38), size[1])
                if size is not None
                else _declared_landing(declared, dialect, stated=False),
            )
        )
    return columns


@read_as(SystemReader.VIEW_REFRESH)
@in_no_session
async def view_shape_sql(mv: "MVDefinition", engine: Any) -> exp.Expr:
    """The engine statement of ``mv``'s definition as its physical tree, governed as
    :func:`view_build_sql`'s is: what
    reading its shape (``LIMIT 0``) runs, never its rows (REQ-2108: a DIRECT build would read and
    stage them; REQ-2131: a column transform's would run its function)."""
    from provisa.api.app import state
    from provisa.federation.query_residency import prepare_engine_residency

    require_built_here(mv)
    plan = await _governed_plan(state, mv, route_hint="engine")
    if plan.columns is not None:
        return await _transformed_shape_sql(mv, plan, engine)
    await prepare_engine_residency(state, plan)
    plan.refuse_moved()  # REQ-1914
    assert plan.physical_tree is not None  # an ENGINE plan always carries it
    return plan.physical_tree


@read_as(SystemReader.VIEW_REFRESH)
@in_no_session
async def view_build_rows(mv: "MVDefinition", engine: Any) -> list[dict]:
    """The rows a build of ``mv`` holds, read with :func:`view_build_sql`'s governance through
    the one pipeline's terminal."""
    from provisa.api.app import state
    from provisa.pgwire._pipeline import _execute_plan

    require_built_here(mv)
    result = await _execute_plan(await _governed_plan(state, mv))
    return [dict(zip(result.column_names, row)) for row in result.rows]


class ViewNotBuildable(RuntimeError):
    """A view whose build cannot be governed as its region's administrator (REQ-1921/1922)."""

    code = "mv.view_not_buildable_in_region"

    def __init__(self, view: str, why: str) -> None:
        self.view = view
        self.params = {"view": view}
        super().__init__(f"view {view!r} cannot be built in this region: {why}")


def require_built_here(mv: "MVDefinition") -> None:
    """Refuse a build of ``mv`` here when it names another region, which alone builds it
    (REQ-1921, A VIEW MAY NAME A REGION)."""
    from provisa.federation.replica_converge import builds_here

    if not builds_here(mv.region):
        raise ViewNotBuildable(
            mv.id, f"it names region {mv.region!r}, which alone builds and refreshes it"
        )


async def _governed_plan(state: Any, mv: "MVDefinition", *, route_hint: str | None = None) -> Any:
    """The one pipeline's plan for ``mv``'s definition, as the region's administrator, routed as
    a query with the same definition is (REQ-2108): DIRECT when one source reads it all, on the
    engine otherwise. ``route_hint`` "engine" asks the engine for it (its shape, see
    :func:`_direct_columns`)."""
    from provisa.core import region_admin
    from provisa.pgwire._pipeline import _govern_and_route
    from provisa.pgwire.own_statement import hint_lines
    from provisa.transpiler.router import Route

    if mv.semantic_sql is not None:
        semantic, named = mv.semantic_sql, _named_statement(state, mv, mv.semantic_sql)
        if named is None:
            semantic = _with_kept_inputs(state, mv, semantic)
    elif mv.join_pattern is not None:
        semantic, named = await _join_semantic_sql(state, mv), None
    else:
        raise ViewNotBuildable(mv.id, "it has no definition in the model's terms to govern")
    reading: dict[str, Any] = {}
    if named is not None:
        # The tree is what is governed. Its text is the key its plan is kept by, with the digest of
        # the definition: two may be written alike. What a hint line of the definition asks holds.
        hints = hint_lines(semantic)
        keyed = named.copy()
        keyed.add_comments([hashlib.sha256(semantic.encode()).hexdigest()])
        text = keyed.sql(dialect="postgres", normalize_functions=False)
        semantic = text if hints is None else hints + text
        reading["parsed"] = named.copy
    plan = await _govern_and_route(
        semantic,
        region_admin.ROLE,
        session_vars=region_admin.session_vars(state),
        route_hint=route_hint,
        building=mv.id,  # the view answers none of its own build
        **reading,
    )
    if plan.route not in (Route.ENGINE, Route.DIRECT):
        raise ViewNotBuildable(
            mv.id, f"its definition routes {plan.route}, not to its source or the engine"
        )
    if plan.exec_params:
        raise ViewNotBuildable(mv.id, "its definition carries bound parameters")
    return plan


def _named_statement(state: Any, mv: "MVDefinition", semantic: str) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """REQ-2131: the statement a build of the definition ``semantic`` runs where ``mv`` is read from
    its stored rows and a computed column of it says no name: each is given the one the reader's
    rules know it by (``view_read.names_stored``), and the input columns the rows keep are beside
    them (:func:`_kept`). None for any other view. It is the statement's tree as the pipeline reads
    its text (``sql_validator.READ``): a definition written in PostgreSQL's SQL again is not always
    the one it was read from."""
    import sqlglot

    from provisa.compiler.sql_validator import READ
    from provisa.mv.item_names import built_by_name
    from provisa.mv.transform_view_rules import keep_rule_inputs
    from provisa.mv.view_read import names_stored

    named = names_stored(mv, state)
    if named is None:
        return None
    # REQ-913: admin-rule a view's definition is the administrator's SQL, read where its build
    # enters the pipeline.
    tree = sqlglot.parse_one(semantic, read=READ)
    # After the definition's own items, whose places the names are given by.
    keep_rule_inputs(tree, *_kept(state, mv, semantic))
    return built_by_name(tree, named, getattr(state, "column_transforms", None) or {})


def _kept(
    state: Any, mv: "MVDefinition", semantic: str
) -> tuple[list[tuple[str, int, str]], Callable[[int, str], str]]:
    """The input columns a build of ``mv`` keeps beside its own, and the name its definition reads
    each by (``transform_view_rules.with_rule_inputs``)."""
    from provisa.compiler.stage2 import context_table_map, view_table_ids
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules
    from provisa.mv.view_inputs import model_definition
    from provisa.mv.view_read import lands_stored_read
    from provisa.pgwire._pipeline import view_commands

    def as_named(_table_id: int, column: str) -> str:
        return column

    transforms = getattr(state, "column_transforms", None) or {}
    commands = view_commands(state)
    if mv.view_table is None or not lands_stored_read(semantic, transforms, commands):
        return [], as_named
    # The inputs its readers find in it: the same definition, named by the model as theirs is.
    model = state.view_context
    definition = model_definition(mv.id, semantic, model, commands)
    table_map = context_table_map(model)
    of_views = set(view_table_ids(table_map, state.view_sql_map).values())

    def written(table_id: int, column: str) -> str:
        # A view is read here under its body's own names, never its published ones.
        return column if table_id in of_views else model.rule_column_written(table_id, column)

    return kept_inputs(definition, table_map, roles_rules(state)), written


def _with_kept_inputs(state: Any, mv: "MVDefinition", semantic: str) -> str:
    """REQ-2131 (amended 2026-11-16), REQ-2249: a view applying a column transform or calling a
    code command is built once and stored, and a reader's row rules filter its stored rows: its
    build keeps, beside its columns, every input column a role's row rule on one of its inputs
    reads (``transform_view_rules``)."""
    from provisa.mv.transform_view_rules import with_rule_inputs

    return with_rule_inputs(semantic, *_kept(state, mv, semantic))


async def _join_semantic_sql(state: Any, mv: "MVDefinition") -> str:
    """A join-pattern view's definition in the model's terms: the same SELECT a physical build
    runs (``refresh.join_pattern_sql``), naming each table it was bound to by its name in the
    model and taking its columns from the registry."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.federation.registry_view import registered_tables
    from provisa.mv.refresh import join_pattern_sql

    bound = dict(zip(mv.source_tables, mv.inputs, strict=True))
    registered = {
        (t.source_id, t.schema_name, t.table_name): t
        for t in await registered_tables(state, catalog=True)
    }
    metas = {
        (m.source_id, m.schema_name, m.original_table_name or m.table_name): m
        for m in state.view_context.tables.values()
    }

    def _identity(table: str) -> tuple[str, str, str]:
        identity = bound[table]
        return identity.source_id, identity.schema_name, identity.table_name

    async def _ref(table: str) -> exp.Table:
        source_id, schema, name = _identity(table)
        meta = metas.get((source_id, schema, name))
        if meta is None:
            raise ViewNotBuildable(mv.id, f"its table {table!r} has no name in the model")
        # The registered table's name in the model's SQL (``sql_rewrite.semantic_ref``).
        return exp.table_(
            semantic_table_name(meta), db=domain_to_sql_name(meta.domain_id), quoted=True
        )

    async def _columns(table: str) -> list[str]:
        reg = registered.get(_identity(table))
        if reg is None:
            raise ViewNotBuildable(mv.id, f"its table {table!r} is not registered")
        return [c.name for c in reg.columns]

    # Written once, in PostgreSQL's SQL, where it enters the one pipeline as a definition does.
    return (await join_pattern_sql(mv, _ref, _columns)).sql(dialect="postgres")
