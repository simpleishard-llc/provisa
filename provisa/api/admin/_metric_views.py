# Copyright (c) 2026 Kenneth Stott
# Canary: 7b90e724-f4a4-459b-9905-94ec3fbcb12e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Metric-composed view compilation over the live registries (REQ-1318).

The admin mutation path's counterpart to the config-loader pass in
``provisa.core.config_loader._upsert_tables``: a ``ViewMetricsSpec`` compiles to its
SELECT against the REPOSITORY-backed metric/table/relationship registries, and every
persisted spec regenerates when a referenced metric changes — the stored view SQL can
never drift from the governed metric definition.
"""

# Requirements: REQ-1318, REQ-2516

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, NamedTuple, Sequence

from sqlalchemy import select

from provisa.core.models import Metric, ViewMetricsSpec
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables

if TYPE_CHECKING:
    from provisa.core.database import Connection


async def stored_metrics(conn: "Connection") -> dict[str, Metric]:
    """Every metric in service, by name, as ``conn`` reads the model."""
    from provisa.core.repositories import metric as metric_repo

    return {
        r["name"]: Metric(
            name=r["name"],
            expression=r["expression"],
            datatype=r["datatype"],
            description=r["description"],
            ai_context=r["ai_context"],
            visible_to=list(r["visible_to"]),
            from_fact=r["from_fact"],
            public=r["public"],
        )
        for r in await metric_repo.list_all(conn)
    }


async def _load_registries(
    conn: "Connection",
) -> tuple[dict[str, Metric], dict[str, Any], Sequence[Mapping[str, Any]]]:
    """The metric/table/relationship registries in the shapes generate_view_metrics_sql takes.

    Tables are keyed by table_name with ``id`` = the registered_tables row id, matching the
    integer table ids the relationship rows carry (same shape as the pgwire pipeline's
    metric-query expansion)."""
    from provisa.compiler.metric_dimensions import metric_table_entries, tables_by_name
    from provisa.core.repositories import relationship as relationship_repo
    from provisa.core.repositories import table as table_repo

    metrics = await stored_metrics(conn)
    tables = metric_table_entries(tables_by_name(await table_repo.list_all(conn)))
    relationships = await relationship_repo.list_all(conn)
    return metrics, tables, relationships


async def compile_view_metrics_sql(conn: "Connection", spec: ViewMetricsSpec) -> str:
    """Compile a metric-composed view spec into its SELECT (hard error on any unknown ref)."""
    from provisa.compiler.metric_expand import generate_view_metrics_sql

    metrics, tables, relationships = await _load_registries(conn)
    return generate_view_metrics_sql(spec, metrics, tables, relationships)


async def regenerate_metric_views(
    conn: "Connection", metric_name: str, *, identity: Any
) -> list[str]:
    """Regenerate the stored view_sql of every registered view whose spec references the metric.

    Called after a successful metric upsert: each dependent ``view_metrics`` spec recompiles
    against the UPDATED metric set and the fresh SQL is persisted. Returns the regenerated
    table names. Free-hand ``view_sql`` born from inline ``metric()`` calls carries no stored
    provenance, so it is not regenerated here (config-path views regenerate on config reload).
    ``identity``: who changes the metric. Another query for a materialized view is the right to
    materialize it (REQ-2516), so without it nothing is rewritten and the change is refused.
    """
    result = await conn.execute_core(
        select(
            registered_tables.c.id,
            registered_tables.c.table_name,
            registered_tables.c.view_metrics,
        ).where(registered_tables.c.view_metrics.is_not(None))
    )
    rows = [dict(r._mapping) for r in result.fetchall()]
    dependents = [
        (row, ViewMetricsSpec(**row["view_metrics"]))
        for row in rows
        # SQLAlchemy JSON stores Python None as JSON 'null' (not SQL NULL), so specless
        # rows can survive the SQL filter — the Python check is the authoritative one.
        if row["view_metrics"] and metric_name in row["view_metrics"]["metrics"]
    ]
    if not dependents:
        return []

    from provisa.compiler.metric_expand import generate_view_metrics_sql
    from provisa.mv import source_rules, source_tags

    metrics, tables, relationships = await _load_registries(conn)
    rewritten = {
        row["id"]: generate_view_metrics_sql(spec, metrics, tables, relationships)
        for row, spec in dependents
    }
    from provisa.api.admin.materialize_right import refuse_rewrites
    from provisa.api.app import state

    await refuse_rewrites(conn, identity, state, rewritten)
    rules_before = await source_rules.stored_rules(conn)
    tags_before = await source_tags.derived_columns(conn)
    for table_id, new_sql in rewritten.items():
        await table_repo.update_values(conn, table_id, {"view_sql": new_sql})
        # REQ-1922: a materialized view's column the metric now feeds from another source column
        # too is given that one's masks and role restrictions.
        await source_rules.copy_source_rules(conn, rules_before, only=table_id)
    await source_tags.copy_source_tags(conn, tags_before, only=set(rewritten))  # REQ-1375
    return [row["table_name"] for row, _spec in dependents]


class CompiledViews(NamedTuple):
    """The views composed of metrics, as their metrics compile them now."""

    differing: dict[int, tuple[str, str]]  # table id: the view's name and its new definition
    broken: dict[str, str]  # by name, why a view does not compile
    uncompiled: set[tuple[str, str, str]]  # those views' source, schema and table name


async def compile_metric_views(conn: "Connection") -> CompiledViews:
    """Compile every view in service that is composed of metrics (REQ-1318), writing nothing."""
    from provisa.compiler.metric_expand import generate_view_metrics_sql
    from provisa.core.repositories.glossary import table_label

    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.view_sql,
                registered_tables.c.view_metrics,
            )
            .where(registered_tables.c.view_metrics.is_not(None))
            .where(registered_tables.c.retired.is_(False))
            .order_by(registered_tables.c.id)
        )
    ).fetchall()
    # A JSON null passes the SQL filter, as in regenerate_metric_views.
    composed = [r for r in rows if r.view_metrics]
    compiled = CompiledViews({}, {}, set())
    if not composed:
        return compiled
    registries = await _load_registries(conn)
    for r in composed:
        name = table_label(r.domain_id, r.table_name, r.alias)
        try:
            sql = generate_view_metrics_sql(ViewMetricsSpec(**r.view_metrics), *registries)
        except ValueError as refused:  # an unknown metric or dimension: reported by the caller
            compiled.broken[name] = str(refused)
            compiled.uncompiled.add((r.source_id, r.schema_name, r.table_name))
            continue
        if sql != r.view_sql:
            compiled.differing[r.id] = (name, sql)
    return compiled


async def write_metric_views(conn: "Connection", compiled: CompiledViews) -> list[str]:
    """Store each definition of ``compiled`` that differs; the names of the views written. For a
    load of the whole model, which asks for the right to materialize of all it wrote together. Run
    after the load's rows are written, so what a definition changes from is the one loaded."""
    from provisa.mv import source_rules, source_tags

    if not compiled.differing:
        return []
    rules_before = await source_rules.stored_rules(conn)
    tags_before = await source_tags.derived_columns(conn)
    for table_id, (_name, sql) in compiled.differing.items():
        await table_repo.update_values(conn, table_id, {"view_sql": sql})
        # REQ-1922: as in regenerate_metric_views.
        await source_rules.copy_source_rules(conn, rules_before, only=table_id)
    await source_tags.copy_source_tags(conn, tags_before, only=set(compiled.differing))  # REQ-1375
    return [name for name, _sql in compiled.differing.values()]


async def dataset_metrics(conn: "Connection", table_id: int) -> list[dict[str, Any]]:  # REQ-2243
    """The governed metrics a dataset uses, by name, each with the glossary term it names (its
    definition and calculation method), unfiltered by who reads them: a view declared from metrics
    (REQ-1318) uses the metrics it closes; a table or view uses each metric whose expression
    references it by its virtual name (alias, else table name), found by the same reference
    extraction the GraphQL metrics block uses. An unknown ``table_id`` uses none."""
    from provisa.compiler.metric_expand import metric_reference_tables
    from provisa.core.repositories import metric as metric_repo
    from provisa.core.schema_org import glossary_terms

    table = (
        await conn.execute_core(
            select(
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.view_metrics,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if table is None:
        return []
    name = table.alias or table.table_name
    declared = set(table.view_metrics["metrics"]) if table.view_metrics else set()
    used = [
        m
        for m in await metric_repo.list_all(conn)
        if m["name"] in declared or name in metric_reference_tables(m["name"], m["expression"])
    ]
    term_ids = {m["term_id"] for m in used if m["term_id"] is not None}
    terms = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    glossary_terms.c.id,
                    glossary_terms.c.definition,
                    glossary_terms.c.calculation_method,
                ).where(glossary_terms.c.id.in_(term_ids))
            )
        ).fetchall()
    }
    out: list[dict[str, Any]] = []
    for m in used:
        term = None if m["term_id"] is None else terms[m["term_id"]]
        out.append(
            {
                "name": m["name"],
                "description": m["description"],
                "ai_context": m["ai_context"],
                "visible_to": list(m["visible_to"]),
                "term": m["term"],
                "term_definition": None if term is None else term.definition,
                "term_calculation_method": None if term is None else term.calculation_method,
            }
        )
    return out
