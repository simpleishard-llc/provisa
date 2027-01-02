# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e1d2a-93c5-4f08-a6e1-58d0c2b9f317
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS (amended 2026-12-01): each entity's hub and values table and each
domain's link and entity edge table is a registered materialized view.

* :func:`sync` -- the registrations, a set declared from the model: a hub, a values view and a
  golden record for each entity in service, a key map for each two domains grounding one
  entity, a link view for each
  domain grounding an entity or holding a scanned text column, an edge view for each domain
  stating an entity relationship or holding an entity's document texts. A view the model no
  longer declares is removed; a changed definition registers the view again. Each is a
  registered table of the derived source (:data:`served.VIEW_SCHEMA`) in its domain, listed and
  governed as any table is. Every schema build runs it, so every change to an entity, a
  grounding, a scanned column or an edge declaration (each followed by a build) is registered by
  the build that serves it.
* Each view's definition is its build's inputs: a link view's is its domain's observation SELECT
  over its grounded tables (and its scanned text columns); a hub's reads its entity's link views,
  a values view its hub, an edge view its domain's edge observation SELECT. The materialized view
  machinery reads its inputs (signals, the event graph's edges, the readable-input check) from it
  and never runs it (but a golden record's, a plain view over its hub and values view that is
  never built: amended 2026-12-25): its build is :func:`build` (``mv.refresh.refresh_mv`` and the event loop's
  generate handler both hand a view whose build names an entity view to it).
* :func:`build` -- one view's build: a link view rebuilds its domain's observations of each entity
  it grounds, where its inputs moved; a hub view resolves its entity from every feeding domain's
  observations into its links, the hub and its values, and maps it to its broader entities; a
  values view is written by its hub's build; an edge view rebuilds its domain's edges.
* :func:`first_builds` -- each registered view whose stored table does not stand yet, or whose build
  is not recorded as completed, is built once, after the schema build that registered it; :func:`start_first_builds` runs them detached from
  that build's after-answer pass, as ``mv.view_rebuild.rebuild_redefined`` runs its rebuilds.
* :func:`refresh` -- a steward's refresh, a grounding change's and a text scan's: the named
  entities' views, then the edge views, each refreshed by the materialized view machinery.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import traceback
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import select as sa_select
from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.failures import failure_text, holds_driver_text
from provisa.entities.served import (
    EDGES,
    GOLDEN,
    HUB,
    KINDS,
    LINKS,
    PAIRS,
    VALUES,
    VIEW_SCHEMA,
    ServedTable,
    domain_pairs,
    edge_table,
    entity_view,
    golden_table,
    hub_table,
    link_table,
    pair_table,
    registered_type,
    values_table,
)
from provisa.entities.sql_tree import (
    aliased,
    and_all,
    cast,
    col,
    concat,
    count,
    eq,
    lit,
    neq,
    null_of,
    num,
    quoted_col,
    select,
    table_as,
    union,
    union_all,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.repositories.integrity import ObjectRef
    from provisa.entities.plans import EdgePlan, EntityPlan
    import pyarrow as pa

    from provisa.entities.runner import EntityStore, OrgKeys
    from provisa.entities.text.scope import ScanTarget
    from provisa.mv.models import MVDefinition

log = logging.getLogger(__name__)

#: The order the views of a refresh are built in: a hub reads its link views' observations, a
#: values view is its hub's, an edge reads the link tables.
BUILD_ORDER = (LINKS, HUB, VALUES, EDGES)

#: The ids of the view builds :func:`build` ran for the refresh this task is making
#: (:func:`_refresh`); None outside one.
_BUILT_HERE: ContextVar["set[str] | None"] = ContextVar("entity_view_builds", default=None)

#: How often a refresh whose view another refresh holds the claim to asks whether it has ended.
CLAIM_POLL_S = 0.25

#: How long the first builds wait before asking again for a build whose source has moved on.
MOVED_ON_POLL_S = 1.0

#: The first builds under way in this process, by the registry (org environment) they build for:
#: one at a time, so a pass that starts while another's are running builds none of them again.
_FIRST_BUILDS: dict[int, concurrent.futures.Future[None]] = {}
_FIRST_BUILDS_LOCK = threading.Lock()


def _node(catalog: str, schema: str, table: str) -> exp.Table:
    return exp.Table(
        this=exp.to_identifier(table, quoted=True),
        db=exp.to_identifier(schema, quoted=True),
        catalog=exp.to_identifier(catalog, quoted=True),
    )


async def semantic_node(row: dict) -> exp.Table:
    """The node a definition reads a registered table by: its source's model catalog, its schema
    and its name, the one spelling of it no other table shares (``mv.view_inputs``)."""
    from provisa.compiler.naming import source_to_catalog

    return _node(source_to_catalog(row["source_id"]), row["schema_name"], row["table_name"])


def _view_node(view: ServedTable) -> exp.Table:
    """An entity view as another view's definition reads it: by its registration, which the
    model resolves to its build (``events.nodes``)."""
    from provisa.compiler.naming import source_to_catalog

    return _node(source_to_catalog(DERIVED_SOURCE_ID), VIEW_SCHEMA, view.table_name)


def _none(columns: Iterable[tuple[str, str]]) -> exp.Select:
    """A SELECT of ``columns`` with no rows and no input."""
    statement = exp.Select(expressions=[aliased(null_of(kind), name) for name, kind in columns])
    statement.set("where", exp.Where(this=eq(num(1), num(0))))
    return statement


def _text_input(target: "ScanTarget", node: exp.Table) -> exp.Select:
    """A scanned text column as an input of its domain's link view, in the observation columns:
    its mentions are written by the scanner (``_entity_text``)."""
    from provisa.entities.build import OBS_COLUMNS

    cols: list[exp.Expr] = []
    for name, kind in OBS_COLUMNS:
        if name == "raw_value":
            cols.append(aliased(cast(quoted_col(target.column_name), "TEXT"), name))
        elif name == "source_ref":
            cols.append(aliased(lit(target.source_ref), name))
        else:
            cols.append(aliased(null_of(kind), name))
    return select(cols, node)


def link_definition(
    domain_id: str,
    plans: Iterable["EntityPlan"],
    text: Iterable[tuple["ScanTarget", exp.Table]],
) -> exp.Query:
    """Domain ``domain_id``'s link view: its observations of each entity it grounds, read from its
    grounded tables and alias lists, its scanned text columns, and the MDM crosswalk tables whose
    rows its links or refusals come of (REQ-2281 amended 2026-12-24)."""
    from provisa.entities.build import OBS_COLUMNS, observation_select
    from provisa.entities.crosswalk import input_select

    plans = list(plans)

    parts: list[exp.Query] = [
        found
        for plan in plans
        if (found := observation_select(plan.entity, plan.groundings, domain_id, plan.alias_lists))
        is not None
    ]
    walks = {w.space: w for plan in plans for w in plan.crosswalks if domain_id in w.domains}
    parts += [input_select(w, OBS_COLUMNS) for _, w in sorted(walks.items())]
    parts += [_text_input(t, node) for t, node in text if t.domain_id == domain_id]
    return union_all(parts) if parts else _none(OBS_COLUMNS)


def hub_definition(plan: "EntityPlan") -> exp.Query:
    """Entity ``plan``'s hub view: a view over its link views."""
    reads: list[exp.Query] = [
        select(
            [col("hub_key")],
            _view_node(link_table(d)),
            where=eq(col("entity"), lit(plan.entity.name)),
            distinct=True,
        )
        for d in sorted(plan.domains)
    ]
    return union(reads) if reads else _none([("hub_key", "TEXT")])


def values_definition(entity_name: str) -> exp.Query:
    """Entity ``entity_name``'s values view: its hub's rows' values."""
    return select([col("hub_key")], _view_node(hub_table(entity_name)))


def edge_definition(domain_id: str, plan: "EdgePlan") -> exp.Query:
    """Domain ``domain_id``'s edge view: its edge observations, read from its declared tables and
    its documents' texts."""
    from provisa.entities.graph import EDGE_OBS_COLUMNS, edge_observation_select

    found = edge_observation_select(plan.sources, plan.entities, domain_id, plan.mentions)
    return found if found is not None else _none(EDGE_OBS_COLUMNS)


def pair_definition(first: str, second: str) -> exp.Query:
    """The key map of domains ``first`` and ``second`` (REQ-2281, amended 2026-12-20): their link
    tables joined on ``hub_key``, read as any reader's query names them. A scored candidate is a
    link to a record that may be another one, never the same entity's, so it links nothing here.
    Several rows of a table holding one value are one row."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
    from provisa.entities.build import RUNG_PROBABILISTIC
    from provisa.entities.relationships import PAIR_SEPARATOR

    def links(domain_id: str, alias: str) -> exp.Table:
        name = apply_sql_name(link_table(domain_id).alias)
        return table_as(exp.table_(name, db=domain_to_sql_name(domain_id), quoted=True), alias)

    pair = concat(
        [
            col("entity", "a"),
            lit(PAIR_SEPARATOR),
            col("source_ref", "a"),
            lit(PAIR_SEPARATOR),
            col("source_ref", "b"),
        ]
    )
    return select(
        [
            aliased(pair, "pair"),
            aliased(col("hub_key", "a"), "hub_key"),
            aliased(col("raw_value", "a"), "first_value"),
            aliased(col("raw_value", "b"), "second_value"),
        ],
        links(first, "a"),
        joins=[(links(second, "b"), eq(col("hub_key", "a"), col("hub_key", "b")))],
        where=and_all([neq(col("rung", t), lit(RUNG_PROBABILISTIC)) for t in ("a", "b")]),
        distinct=True,
    )


@dataclass(frozen=True)
class Declared:
    """A view the model declares, with its definition as its registration holds it."""

    view: ServedTable
    sql: str
    #: The two domains of a key map; None for any other view.
    pair: tuple[str, str] | None = None


def _sql(tree: exp.Query) -> str:
    # REQ-913: writer -- a definition is rendered once, in PostgreSQL, as its registration holds
    # it (``registered_tables.view_sql``), as a library table's is (``domain_tables.view_sql``).
    return tree.sql(dialect="postgres")


def golden_declared(name: str, sources: Iterable[Mapping[str, Any]]) -> Declared | None:
    """REQ-2281 (amended 2026-12-25, THE GOLDEN RECORD IS SERVED): entity ``name``'s golden record,
    its columns those its ``sources`` give it now. None for an entity two of whose values would
    take one column, reported by name: it is refused where a domain adopts it, and no other view
    of the org waits on it."""
    from provisa.entities.golden import column_names, record_columns, record_sql
    from provisa.entities.model import EntityRefused

    try:
        columns = record_columns(name, sources)
    except EntityRefused as taken:
        log.error("entity %r is served no golden record: %s", name, taken)
        return None
    view = golden_table(name, tuple((c, "TEXT") for c in column_names(columns)))
    return Declared(view, record_sql(name, columns))


async def declared(conn: "Connection") -> list[Declared]:
    """Every entity view the model declares now (see :func:`sync`)."""
    from provisa.entities.groundings import entity_sources
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.reading import one_reading
    from provisa.entities.text.scope import load_targets

    with one_reading(conn):
        plans = await load_plans(conn, semantic_node)
        targets = await load_targets(conn)
        edge_plan = await load_edge_plan(conn, semantic_node)
        sources = await entity_sources(conn)
    text = [
        (
            t,
            await semantic_node(
                {
                    "source_id": t.source_id,
                    "schema_name": t.schema_name,
                    "table_name": t.table_name,
                }
            ),
        )
        for t in targets
    ]
    out: list[Declared] = []
    for plan in plans:
        name = plan.entity.name
        out.append(Declared(hub_table(name), _sql(hub_definition(plan))))
        out.append(Declared(values_table(name), _sql(values_definition(name))))
        golden = golden_declared(name, [s for s in sources if s["entity"] == name])
        if golden is not None:
            out.append(golden)
    domains = {d for p in plans for d in p.domains} | {t.domain_id for t in targets}
    for domain_id in sorted(domains):
        mine = [p for p in plans if domain_id in p.domains]
        out.append(Declared(link_table(domain_id), _sql(link_definition(domain_id, mine, text))))
    served = {p.entity.name for p in plans}
    for pair in domain_pairs(s for s in sources if s["entity"] in served):
        out.append(Declared(pair_table(*pair), _sql(pair_definition(*pair)), pair))
    for domain_id in sorted(edge_plan.domains):
        out.append(Declared(edge_table(domain_id), _sql(edge_definition(domain_id, edge_plan))))
    return out


async def _role_ids(conn: "Connection") -> list[str]:
    """Every data-plane role of the org: each column of a view is granted to all of them, so who
    reads it is who reaches its domain, as for any domain-scoped column (``rights.column_served``);
    a steward narrows it as on any table. A control-plane role (``cross_org``) holds no column
    grant (REQ-1337)."""
    from provisa.core.schema_org import roles
    from provisa.security.rights import Capability

    rows = (await conn.execute_core(sa_select(roles.c.id, roles.c.capabilities))).fetchall()
    return sorted(r.id for r in rows if Capability.CROSS_ORG.value not in (r.capabilities or []))


#: What a key map reads of a link table: a reader not served all of it is not served the map.
_PAIR_READS = ("entity", "hub_key", "source_ref", "raw_value", "rung")


async def _role_definitions(conn: "Connection") -> tuple[dict[str, dict], dict[str, list[str]]]:
    """The environment's roles as the schema build holds them (each with what it inherits, and its
    domains down the domain tree), by id, and each one's chain of ancestors."""
    from provisa.core.repositories import domain as domain_repo
    from provisa.core.repositories import role as role_repo
    from provisa.security import domain_tree
    from provisa.security.inheritance import flatten_role_dicts, role_chains, with_own_domains

    parents = domain_tree.parent_map(await domain_repo.list_all(conn))
    rows = await role_repo.list_all(conn)
    held = flatten_role_dicts(domain_tree.flatten_role_domains(with_own_domains(rows), parents))
    return {r["id"]: r for r in held}, role_chains(rows)


async def _pair_readers(
    conn: "Connection",
    pair: tuple[str, str],
    definitions: tuple[dict[str, dict], dict[str, list[str]]],
) -> list[str]:
    """Who is served the key map of the two domains ``pair``: each role served both link tables,
    and each two roles that are served one each, held together (REQ-2058)."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import table_columns as tc
    from provisa.security.inheritance import COMPOSITE
    from provisa.security.rights import served_roles

    roles, chains = definitions
    served: list[frozenset[str]] = []
    for domain_id in pair:
        rows = (
            await conn.execute_core(
                sa_select(tc.c.visible_to, tc.c.scope)
                .join(rt, rt.c.id == tc.c.table_id)
                .where(
                    rt.c.source_id == DERIVED_SOURCE_ID,
                    rt.c.schema_name == VIEW_SCHEMA,
                    rt.c.table_name == link_table(domain_id).table_name,
                    tc.c.column_name.in_(_PAIR_READS),
                )
            )
        ).fetchall()
        assert len(rows) == len(_PAIR_READS), domain_id  # registered before its key maps (KINDS)
        served.append(
            frozenset.intersection(
                *(served_roles(roles, chains, domain_id, dict(r._mapping)) for r in rows)
            )
        )
    first, second = served
    together = {COMPOSITE.join(sorted((a, b))) for a in first - second for b in second - first}
    return sorted((first & second) | together)


async def _regrant_pair(conn: "Connection", table_id: int, readers: list[str]) -> bool:
    """Key map ``table_id``'s columns granted to ``readers`` (:func:`_pair_readers`) and to no one
    else: its grants follow its link tables', which a steward narrows. True when one changed."""
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import table_columns

    rows = (
        await conn.execute_core(
            sa_select(table_columns.c.id, table_columns.c.visible_to).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    if all(sorted(r.visible_to or []) == readers for r in rows):
        return False
    await table_repo.set_column_readers(conn, {r.id: readers for r in rows})
    return True


async def _granted_roles(conn: "Connection", table_id: int) -> list[str] | None:
    """The roles view ``table_id`` was granted at its last sync, which records them
    (``table_repo.record_granted_roles``). None for a view registered by a release before the
    record (alpha.521 and earlier) and not synced since."""
    from provisa.core.schema_org import registered_tables as rt

    record = (
        await conn.execute_core(sa_select(rt.c.granted_roles).where(rt.c.id == table_id))
    ).scalar_one()
    return None if record is None else list(record)


def _known_roles(recorded: list[str] | None, role_ids: list[str]) -> set[str]:
    """The roles a sync does not treat as new to the org: the view's record. For a view registered
    before the record, a role none of its columns names may be one a steward took off or one
    created since, and nothing stored tells which. REQ-2281 (amended 2026-12-19) keeps a removed
    role off, so every role of the org is known: that first sync grants nothing new, and records
    the role set the next one compares with."""
    return set(role_ids if recorded is None else recorded)


async def _removed(conn: "Connection", table_id: int, role_ids: list[str]) -> set[str]:
    """The roles a steward took off every column of view ``table_id``: known at its last sync
    (:func:`_known_roles`) and named by none of its columns now."""
    from provisa.core.schema_org import table_columns

    rows = (
        await conn.execute_core(
            sa_select(table_columns.c.visible_to).where(table_columns.c.table_id == table_id)
        )
    ).fetchall()
    named = {role for r in rows for role in (r.visible_to or [])}
    return _known_roles(await _granted_roles(conn, table_id), role_ids) - named


async def _regrant(conn: "Connection", table_id: int, role_ids: list[str]) -> bool:
    """REQ-2281 (amended 2026-12-19): view ``table_id``'s columns granted to the org's role set as
    it is now, its definition unchanged. A role not in the view's record (one new to the org since
    its last sync) is granted every column; a role gone is taken off each; a column a steward
    narrowed stays narrowed, and a role a steward took off every column stays off. The record is
    rewritten to the role set. True when a grant or the record changed."""
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import table_columns

    rows = (
        await conn.execute_core(
            sa_select(table_columns.c.id, table_columns.c.visible_to).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    wanted = set(role_ids)
    recorded = await _granted_roles(conn, table_id)
    new = wanted - _known_roles(recorded, role_ids)
    readers = {r.id: sorted((set(r.visible_to or []) & wanted) | new) for r in rows}
    grants_changed = any(readers[r.id] != sorted(r.visible_to or []) for r in rows)
    if grants_changed:
        await table_repo.set_column_readers(conn, readers)
    record_changed = recorded is None or set(recorded) != wanted
    if record_changed:
        await table_repo.record_granted_roles(conn, table_id, role_ids)
    return grants_changed or record_changed


async def _recorded_tags(conn: "Connection", table_id: int) -> Any:
    """The tags recorded as supplied for view ``table_id`` (``registered_tables.source_tags``)."""
    from provisa.core.schema_org import registered_tables as rt

    return (
        await conn.execute_core(sa_select(rt.c.source_tags).where(rt.c.id == table_id))
    ).scalar_one()


async def _technical(
    conn: "Connection", table_id: int, view: ServedTable, source_tags: Any
) -> bool:
    """REQ-2281 (amended 2026-12-21, ENTITY MACHINERY IS TECHNICAL): technical on each column of
    view ``table_id`` its record (``source_tags``) does not name it on yet -- a view registered
    before its columns were technical, or a column a view gained -- applied as its source's tags
    are (:func:`provisa.core.registration_tags.apply_supplied`), which removes the refs its
    columns held and the draft terms left grounding nothing, then recorded. A column the record
    names is not tagged again: a steward who took the tag off keeps it off. True when a tag was
    applied."""
    from provisa.core.registration_tags import SuppliedTags, apply_supplied, recorded
    from provisa.core.repositories import table as table_repo
    from provisa.entities.served import technical_columns

    held = recorded(source_tags)
    wanted = technical_columns(name for name, _ in view.columns)
    missing = {
        column: tags
        for column, tags in wanted.columns.items()
        if not set(tags) <= set(held.columns.get(column, ()))
    }
    if not missing:
        return False
    await apply_supplied(
        conn, table_id, DERIVED_SOURCE_ID, SuppliedTags(columns=missing), list(wanted.columns)
    )
    merged = dict(held.columns)
    for column, tags in missing.items():
        kept = merged.get(column, ())
        merged[column] = (*kept, *(t for t in tags if t not in kept))
    await table_repo.record_source_tags(
        conn,
        table_id,
        SuppliedTags(table=held.table, columns=merged).recorded_with(SuppliedTags()),
    )
    return True


#: What each kind of entity view is recorded as generated (``core.derived_tags.GENERATED_KINDS``).
_GENERATED_AS = {
    HUB: "entity_hub",
    VALUES: "entity_values",
    LINKS: "entity_links",
    EDGES: "entity_edges",
    GOLDEN: "entity_golden",
    PAIRS: "entity_pairs",
}


async def _record_generated(
    conn: "Connection", table_id: int, view: ServedTable, recorded: str | None
) -> bool:
    """REQ-1443 (amended 2026-12-23): view ``table_id`` recorded as generated, by its kind, where
    its record (``recorded``) does not say so yet. True when the record was written."""
    from provisa.core.repositories import table as table_repo

    kind = _GENERATED_AS[view.kind]
    if recorded == kind:
        return False
    await table_repo.record_generated_kind(conn, table_id, kind)
    return True


#: What a steward sets on a view's column that a new definition of the view leaves as it is, beside
#: its readers.
_STEWARDED = ("alias", "description", "encrypted", "required_by_steward", "scope")


async def _as_governed(
    conn: "Connection", table_id: int, registration: Any, role_ids: list[str]
) -> Any:
    """``registration``, the new definition of the registered view ``table_id``, governed as the
    view is (REQ-2281): a column it already has keeps its readers -- less a role gone from the
    org, with one new to it -- its masks and what else a steward set on it; a column it gains is
    granted to every role but one a steward took off every column."""
    from provisa.core.models import MaskEntry
    from provisa.core.repositories import table as table_repo

    new = set(role_ids) - _known_roles(await _granted_roles(conn, table_id), role_ids)
    removed = await _removed(conn, table_id, role_ids)
    held = {c["column_name"]: c for c in await table_repo.load_columns(conn, table_id)}
    columns = []
    for column in registration.columns:
        kept = held.get(column.name)
        if kept is None:
            changes: dict[str, Any] = {"visible_to": [r for r in role_ids if r not in removed]}
        else:
            readers = set(kept["visible_to"] or []) | new
            changes = {
                "visible_to": [r for r in role_ids if r in readers],
                "masks": [MaskEntry.model_validate(m) for m in kept["masks"] or []],
                **{name: kept[name] for name in _STEWARDED},
            }
        columns.append(column.model_copy(update=changes))
    return registration.model_copy(update={"columns": columns})


def _registration(view: ServedTable, sql: str, role_ids: list[str]) -> Any:
    """The registration of ``view``, each column granted to every role of ``role_ids``. A key map
    is public (REQ-1959): its readers are named by what they read of the two link tables, which may
    themselves be published to a role that does not reach the domain."""
    from provisa.core.column_scope import SCOPE_DOMAIN, SCOPE_PUBLIC
    from provisa.core.models import Column, Table

    return Table(
        source_id=DERIVED_SOURCE_ID,
        domain_id=view.domain_id,
        schema_name=VIEW_SCHEMA,
        table_name=view.table_name,
        alias=view.alias,
        description=view.description,
        columns=[
            Column(
                name=name,
                data_type=registered_type(kind),
                visible_to=list(role_ids),
                is_primary_key=name == view.primary,
                scope=SCOPE_PUBLIC if view.kind == PAIRS else SCOPE_DOMAIN,
            )
            for name, kind in view.columns
        ],
        view_sql=sql,
        materialize=view.stored,
    )


async def registered(conn: "Connection") -> dict[str, dict]:
    """The entity views registered now, by stored name: each row's id, alias, domain, definition,
    whether it is retired, the tags recorded as supplied for it and what it is recorded as
    generated."""
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            sa_select(
                rt.c.id,
                rt.c.source_id,
                rt.c.schema_name,
                rt.c.table_name,
                rt.c.alias,
                rt.c.domain_id,
                rt.c.view_sql,
                rt.c.retired,
                rt.c.source_tags,
                rt.c.generated_kind,
            ).where(rt.c.source_id == DERIVED_SOURCE_ID, rt.c.schema_name == VIEW_SCHEMA)
        )
    ).fetchall()
    return {r.table_name: dict(r._mapping) for r in rows}


async def generated(conn: "Connection", refs: Iterable["ObjectRef"]) -> set["ObjectRef"]:
    """Those of ``refs`` that are entity views: a view's registration (a table) or its storage row
    (a materialized view). They are generated from the model, which no one deletes by hand, so
    they never block the deletion of a table they read: :func:`sync` registers them again
    without it (REQ-2281, REQ-2248)."""
    from provisa.core.view_builds import view_build_id

    held = (await registered(conn)).values()
    ids = {("table", row["id"]) for row in held}
    ids |= {("materialized_view", view_build_id(VIEW_SCHEMA, row["table_name"])) for row in held}
    return {ref for ref in refs if (ref.kind, ref.id) in ids}


def _order(table_name: str) -> tuple[int, str]:
    """A view's place among the registrations: after the views it reads."""
    kind = next(i for i, k in enumerate(KINDS) if table_name.startswith(f"entity_{k}__"))
    return kind, table_name


async def sync(conn: "Connection") -> bool:
    """:func:`_sync`, a change of the model whoever runs the build: a save's or a load's scope is
    joined, and a worker reloading another's change opens its own (REQ-1524)."""
    from provisa.core import model_change

    async with model_change.scope("entity views follow the model"):
        return await _sync(conn)


async def _sync(conn: "Connection") -> bool:
    """Register each entity view the model declares, and remove each it no longer declares. A
    view registered with the same definition, alias and domain keeps its registration, its grants
    brought to the org's role set (:func:`_regrant`). True when a registration or a grant
    changed."""
    from provisa.core.repositories import table as table_repo

    from provisa.entities.adopted import follow

    wanted = {d.view.table_name: d for d in await declared(conn)}
    held = await registered(conn)
    role_ids = await _role_ids(conn)
    definitions = await _role_definitions(conn) if any(d.pair for d in wanted.values()) else None
    changed = False
    for name in sorted(wanted, key=_order):
        d = wanted[name]
        row = held.get(name)
        readers = role_ids
        if d.pair is not None:
            assert definitions is not None  # read where a pair is declared
            readers = await _pair_readers(conn, d.pair, definitions)
        if row is not None and row["retired"]:
            await table_repo.restore(conn, row["id"])
            changed = True
        if (
            row is not None
            and (row["view_sql"] or "") == d.sql
            and row["alias"] == d.view.alias
            and row["domain_id"] == d.view.domain_id
        ):
            if d.pair is not None:
                changed = await _regrant_pair(conn, row["id"], readers) or changed
            else:
                changed = await _regrant(conn, row["id"], role_ids) or changed
            changed = await _technical(conn, row["id"], d.view, row["source_tags"]) or changed
            changed = (
                await _record_generated(conn, row["id"], d.view, row["generated_kind"]) or changed
            )
            continue
        registration = _registration(d.view, d.sql, readers)
        if row is not None and d.pair is None:
            registration = await _as_governed(conn, row["id"], registration, role_ids)
        table_id = await table_repo.upsert(conn, registration)
        if table_id is None:
            raise RuntimeError(f"entity view {name} was not registered")
        await table_repo.record_granted_roles(conn, table_id, role_ids)
        await _technical(conn, table_id, d.view, await _recorded_tags(conn, table_id))
        await _record_generated(
            conn, table_id, d.view, None if row is None else row["generated_kind"]
        )
        changed = True
    for name in sorted(set(held) - set(wanted), key=_order, reverse=True):
        await table_repo.discard(conn, held[name]["id"])
        changed = True
    golden = {d.view.key: d for d in wanted.values() if d.view.kind == GOLDEN}
    changed = await follow(conn, golden) or changed
    # REQ-2281 (amended 2026-12-14): the columns each reads values from, recorded with its views: a
    # schema build reads them with the registrations, and no build of a view then moves the model.
    from provisa.entities.store import record_value_sources

    for d in wanted.values():
        if d.view.kind == HUB:
            await record_value_sources(conn, d.view.key, ())
    from provisa.entities.hub_keys import remove_former

    await remove_former(conn)
    return changed


# -- the builds --------------------------------------------------------------------------------


def stored_target(state: Any, view: ServedTable) -> tuple[str, str, str]:
    """Where ``view``'s materialized view is stored, as its build's target: the catalog, schema
    and table of the derived source's replica address of its registration -- where the entity
    build writes it (:mod:`provisa.entities.runner`) on every engine, ClickHouse's own tables among
    them (REQ-2281: identical on every engine). The catalog is the one the engine names its store
    by; an engine whose SQL names no catalog (REQ-1730: PostgreSQL, ClickHouse) holds its store in
    its own database, which the target names by the engine and no statement names at all
    (``mv.models.stored_table``)."""
    runtime = state.federation_engine
    address = runtime.replica_address(
        source_id=DERIVED_SOURCE_ID, schema_name=view.schema_name, table_name=view.table_name
    )
    catalog = runtime.engine.backend.replica_read_catalog(state)
    return (runtime.engine.name if catalog is None else catalog), address.schema, address.table


def entity_store(state: Any, reason: str) -> "EntityStore":
    """Where the bound org environment's entity views and store tables are written: through the
    store broker for an embedded DuckDB-file store, else as the engine's SQL into its store."""
    from provisa.entities.runner import BrokerStore, EngineStore

    runtime = state.federation_engine
    broker = runtime.mv_store_broker()
    if broker is not None:
        return BrokerStore(runtime, broker, reason=reason)
    backend = runtime.engine.backend
    return EngineStore(runtime, catalog=backend.replica_read_catalog(state), reason=reason)


async def _ensure(store: "EntityStore", view: ServedTable) -> None:
    """The view's stored table, created empty when it does not stand yet."""
    from provisa.entities.build import create_links
    from provisa.entities.sql_tree import create_table

    await store.prepare()
    table = store.node(view)
    await store.run(
        create_links(table) if view.kind == LINKS else create_table(table, view.columns)
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _physical_node(state: Any, conn: "Connection") -> Callable[[dict], Awaitable[exp.Table]]:
    """The node the serving engine reads a registered table by (REQ-913), the registry read on
    ``conn``, the control-plane connection the caller holds (REQ-1900): a second checkout taken
    while one is held waits on a pool its own holder keeps busy, and is refused ``PoolBusy``
    when the pool is."""
    from provisa.federation.registry_view import registered_tables
    from provisa.mv.models import TableIdentity

    runtime = state.federation_engine
    registered: list[Any] | None = None

    async def table_node(column: dict) -> exp.Table:
        nonlocal registered
        if registered is None:
            registered = await registered_tables(state, conn)
        return await runtime.read_table(
            TableIdentity(column["source_id"], column["schema_name"], column["table_name"]),
            registered=registered,
        )

    return table_node


def _source_rows(state: Any) -> Callable[[exp.Expr], Awaitable[list[tuple]]]:
    """A read of the sources as the system: what an attribute check runs."""
    from provisa.federation.execution_auth import run_as_system

    runtime = state.federation_engine

    async def source_rows(statement: exp.Expr) -> list[tuple]:
        found = await run_as_system(
            runtime, runtime.engine_physical(statement), "entity attribute check"
        )
        return [tuple(r) for r in found.rows]

    return source_rows


async def _checked(state: Any, plan: "EntityPlan", book: Any) -> "EntityPlan":
    """REQ-2281: ``plan`` less the attributes of each table whose data breaks a relationship
    feeding them (``attribute_checks``)."""
    from provisa.core import settings_registry
    from provisa.entities.attribute_checks import checked
    from provisa.scheduler.relationship_checks import SETTING as CHECK_INTERVAL

    return await checked(
        plan,
        book.checks,
        _source_rows(state),
        now=datetime.now(timezone.utc),
        full_every=int(settings_registry.value(CHECK_INTERVAL)),
    )


async def _have_copies(state: Any, signalled: Iterable[Any]) -> None:
    """REQ-1915: have the store's copy of each source table a build reads (``signalled``) built and
    fresh before it reads any, as a statement's read does, waiting no longer than a request may:
    the entity's lock is held. A check reads none besides them."""
    from provisa.core import request_deadline, settings_registry
    from provisa.entities.runner import SourcesNotLanded
    from provisa.federation import query_residency

    tables = list(signalled)
    with request_deadline.within(float(settings_registry.value("limits.request_timeout"))):
        found = await query_residency.ensure_resident(
            state,
            {t.source_id for t in tables},
            reader_role=None,
            table_ids={t.table_id for t in tables},
        )
    if found.no_rows is not None:
        raise SourcesNotLanded(found.no_rows.columns)


def _record_failure(book: Any, names: Sequence[str], now: str, exc: BaseException) -> None:
    """Each of entities ``names``' scan status: this refresh, failed with ``exc``
    (``failures.failure_text``); the last build's time stands."""
    from provisa.entities.runner import ScanStatus

    for name in names:
        error = failure_text(f"entity {name!r}", exc)
        book.statuses[name] = ScanStatus("failed", now, (), error, book.status(name).built_at)


def _told(view: ServedTable, exc: Exception) -> Exception:
    """REQ-2394: ``exc`` as ``view``'s build raises it: as it is, or, where it is or was raised from
    a driver's error, whose text may hold a row's values, the failure by its kind alone. The
    machinery logs, traces and records what a build raises. Where it was raised is logged here:
    the frames, and no value."""
    from provisa.entities.runner import EdgesRefreshFailed, EntityRefreshFailed

    if not holds_driver_text(exc):
        return exc
    if isinstance(exc, EntityRefreshFailed):
        # Its error is told by its kind already, where it was raised.
        told: Exception = EntityRefreshFailed(exc.entity_name, exc.error)
    elif view.kind == EDGES:
        told = EdgesRefreshFailed(view.key, failure_text("entity graph", exc))
    else:
        told = EntityRefreshFailed(view.key, failure_text(f"entity {view.key!r}", exc))
    frames = "".join(traceback.format_tb(exc.__traceback__))
    log.error("%s failed at:\n%s", told, frames)
    return told


async def build(state: Any, kind: str, key: str) -> None:
    """The build of the ``kind`` entity view of ``key`` on the bound org environment's engine:
    what the materialized view machinery runs as its refresh. A failure is recorded on the
    refresh record (each entity's scan status, the graph's), and kept for the refresh that asked
    for it (:func:`refresh`), as the view's error is by the machinery."""
    from provisa.api._entity_tables import scan_book
    from provisa.entities.runner import EntityRefreshFailed

    book = scan_book()
    view = entity_view(kind, key)
    ran = _BUILT_HERE.get()
    if ran is not None:
        ran.add(view.mv_id)
    try:
        await _build(state, kind, key, view, book)
    except Exception as exc:
        told = _told(view, exc)
        book.raised[view.mv_id] = told
        if _source_moved_on(exc):
            waiting = _moved_on(state, book)
            book.moved_on.add(view.mv_id)
            if view.kind == LINKS and isinstance(exc, EntityRefreshFailed):
                # The entity stands failed by it, and its hub's build is what records it built.
                book.moved_on.add(hub_table(exc.entity_name).mv_id)
            if not waiting:  # one run asks for every such build until none is left
                start_first_builds(state)
        else:
            book.moved_on.discard(view.mv_id)
        if told is exc:
            raise
        raise told from None
    book.raised.pop(view.mv_id, None)
    book.moved_on.discard(view.mv_id)


def _moved_on(state: Any, book: Any) -> set[str]:
    """The registered builds waiting for a source's connection to be read again."""
    return book.moved_on & {mv.id for _view, mv in _registered_builds(state)}


def _source_moved_on(exc: BaseException) -> bool:
    """Whether a build failed with ``exc`` because a source it reads has a newer connection than
    the rows this worker attaches from, as a restart's own registration of the source leaves it
    until the rows are read again: nothing is wrong with the entity or its source."""
    from provisa.federation.backend import SourceNotAttached

    at: BaseException | None = exc
    while at is not None:
        if isinstance(at, SourceNotAttached):
            return at.moved_on
        at = at.__cause__ or at.__context__
    return False


async def _plans(state: Any, book: Any, failing: Sequence[str]) -> list["EntityPlan"]:
    """Every entity in service as a build reads it now; a model that cannot be read records each
    of entities ``failing`` as failed with the error."""
    from provisa.entities.plans import load_plans

    async with state.model_db.acquire() as conn:
        try:
            return await load_plans(conn, _physical_node(state, conn))
        except Exception as exc:
            _record_failure(book, failing, _now(), exc)
            raise


async def _out_of_service(state: Any) -> set[str]:
    """The entities removed from the org's model, whose names stay taken."""
    from provisa.entities.store import retired_names

    async with state.model_db.acquire() as conn:
        return await retired_names(conn)


def _org_keys(state: Any) -> "OrgKeys":
    """REQ-2394: the org's keys, kept once in its model store for every region's build."""

    async def keys(kind: str, entity: str, of: "pa.Array", held: "pa.Array") -> "pa.Array":
        from provisa.entities import hub_keys

        async with state.model_db.acquire() as conn:
            return await hub_keys.settle(conn, kind, entity, of, held)

    return keys


def _feeding(state: Any, plans: Iterable["EntityPlan"]) -> dict[str, set[str]]:
    """The entities feeding each domain whose link view is registered: none, for one the text
    scans alone write to."""
    linked = [view.key for view, _mv in _registered_builds(state) if view.kind == LINKS]
    plans = list(plans)
    return {d: {p.entity.name for p in plans if d in p.domains} for d in linked}


async def _record_sources(state: Any, name: str, held: Iterable[str]) -> None:
    """``store.record_value_sources``, a change of the model whoever runs the build: a request's
    scope is joined, a background refresh opens its own (REQ-1524)."""
    from provisa.core import model_change
    from provisa.entities.store import record_value_sources

    async with model_change.scope(f"sources of entity {name}"):
        async with state.model_db.acquire() as conn:
            async with conn.transaction():
                await record_value_sources(conn, name, held)


async def _build(state: Any, kind: str, key: str, view: ServedTable, book: Any) -> None:
    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held, signals_read
    from provisa.entities.model import EntityRefused
    from provisa.entities.runner import (
        EntityRefreshFailed,
        clear_former_links,
        clear_former_mentions,
        clear_removed,
        held_sources,
        map_broader,
        refresh_observations,
        refresh_plan,
    )

    store = entity_store(state, f"{kind} {key}")
    assert state.model_db is not None, "an org's entities are its model"
    if kind == EDGES:
        await _build_edges(state, key, store, book)
        return
    now = _now()
    if kind == LINKS:
        await _ensure(store, view)
        # The mentions of an entity no longer built go with its domain's, as no hub's build is.
        await clear_former_mentions(store, [key], book=book)
        plans = await _plans(state, book, ())
        fed = {plan.entity.name for plan in plans if key in plan.domains}
        await clear_former_links(store, {key: fed}, book=book)
        await clear_removed(store, await _out_of_service(state), [key], book=book)
        for plan in plans:
            if key not in plan.domains:
                continue
            name = plan.entity.name
            async with held(ENTITY_LOCKS, (*bound(), name)):
                try:
                    await _have_copies(state, plan.signalled)
                    signalled = [g for g in plan.signalled if g.domain_id == key]
                    signals = await signals_read(state, signalled)
                    plan = await _checked(state, plan, book)
                    await refresh_observations(plan, store, key, book=book, signals=signals)
                except Exception as exc:
                    _record_failure(book, [name], now, exc)
                    if isinstance(exc, (EntityRefused, EntityRefreshFailed)):
                        raise
                    # REQ-2281: raised by the entity whose observations failed, never by the
                    # domain the link view is keyed by.
                    raise EntityRefreshFailed(name, failure_text(f"entity {name!r}", exc)) from exc
        return
    await _ensure(store, view)
    if kind == VALUES:
        # Written by its hub's build, which resolves the hub and its values together.
        return
    await _ensure(store, values_table(key))
    # The plan is read once the entity's lock is held: a build that read the model before a
    # steward's change (an exclusion, say) and waited for another build would otherwise write
    # what the change withdrew after the build that saw it.
    async with held(ENTITY_LOCKS, (*bound(), key)):
        plans = await _plans(state, book, [key])
        plan = next((p for p in plans if p.entity.name == key), None)
        if plan is None:
            return
        try:
            await _have_copies(state, plan.signalled)
            signals = await signals_read(state, plan.signalled)
            plan = await _checked(state, plan, book)
            # REQ-2281 (amended 2026-12-14): the columns it reads values from, recorded before
            # they are read, where they moved since the views were registered (:func:`sync`).
            await _record_sources(state, key, ())
            feeding = _feeding(state, plans)
            # Every served domain's: a refresh of every entity builds no link view of a domain that
            # nothing feeds.
            await clear_former_links(store, feeding, book=book)
            await refresh_plan(
                plan,
                store,
                book=book,
                now=now,
                signals=signals,
                keys=_org_keys(state),
                scanned=feeding,
            )
            # And every source its rows name, a retired row's included, that none of those is.
            await _record_sources(state, key, await held_sources(store, key))
        except Exception as exc:
            # refresh_plan recorded its own failure; one before it (a watermark that cannot be
            # read, WatermarkReadError, with no domain's observations written) is recorded here,
            # so the scan status is this refresh's, never an earlier one's.
            _record_failure(book, [key], now, exc)
            raise
    # REQ-2281 (amended 2026-12-01): its hub rows mapped to its broader entities'.
    if plan.broader:
        async with held(ENTITY_LOCKS, (*bound(), "")):
            try:
                await map_broader(plans, store, only=key)
            except Exception as exc:
                _record_failure(book, [key], now, exc)
                raise


async def _build_edges(state: Any, domain_id: str, store: "EntityStore", book: Any) -> None:
    """Domain ``domain_id``'s edge view's build: its edges rebuilt from its declarations, its
    documents' mentions and the link tables."""
    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held, signals_read
    from provisa.entities.plans import load_edge_plan
    from provisa.entities.runner import ScanStatus, refresh_edges

    await _ensure(store, edge_table(domain_id))
    async with state.model_db.acquire() as conn:
        plan = await load_edge_plan(conn, _physical_node(state, conn))
    now = _now()
    mine = [d for d in plan.signalled if d.domain_id == domain_id]
    async with held(ENTITY_LOCKS, (*bound(), "")):
        try:
            await _have_copies(state, mine)
            signals = await signals_read(state, mine)
        except Exception as unread:
            error = failure_text("entity graph", unread)
            book.edges = ScanStatus("failed", now, (), error, book.edges.built_at)
            raise
        # A hierarchical type's cycle fails it with EdgeCycle, answered by name (:func:`_answer`).
        await refresh_edges(plan, store, book=book, now=now, signals=signals, only=domain_id)


def view_of_build(mv: "MVDefinition") -> ServedTable | None:
    """The entity view ``mv`` is the build of, None for any other view."""
    if mv.entity_view is None:
        return None
    kind, key = mv.entity_view
    return entity_view(kind, key)


async def landed_rows(state: Any, view: ServedTable) -> int:
    """The rows ``view``'s stored table holds."""
    store = entity_store(state, f"rows of {view.alias}")
    [(n,)] = await store.read(select([count()], store.node(view)))
    return int(n)


def generate(state: Any, mv: "MVDefinition") -> Any:
    """The event loop's generate handler of ``mv`` when it is an entity view's build; None
    otherwise. Each fire runs :func:`build` and reports the rows its stored table holds."""
    view = view_of_build(mv)
    if view is None:
        return None

    async def _generate(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: Any = None,
        preprocess: Any = None,
        forced: bool = False,
        whole: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        # ``whole`` (rows held of another definition, told by the view processor) asks nothing of
        # the entity build: it rebuilds a domain's observations when what they are built from
        # changed (runner.refresh_observations) and resolves the hub and its values every time.
        del pending, prior_hash, ctx, preprocess, forced, whole
        await build(state, view.kind, view.key)
        return "replace", {"rows": await landed_rows(state, view)}, None

    return _generate


def columns(mv: "MVDefinition") -> list[tuple[str, str]] | None:
    """The output columns of ``mv`` when it is an entity view's build (its stored table's, as its
    build writes them), None otherwise."""
    view = view_of_build(mv)
    if view is None:
        return None
    return [(name, registered_type(kind)) for name, kind in view.columns]


def _registered_builds(state: Any) -> list[tuple[ServedTable, "MVDefinition"]]:
    """The registered entity view builds, in :data:`BUILD_ORDER`."""
    out = [(view, mv) for mv in state.mv_registry.all() if (view := view_of_build(mv)) is not None]
    return sorted(out, key=lambda vm: (BUILD_ORDER.index(vm[0].kind), vm[0].table_name))


async def seed_builds(state: Any) -> None:
    """Seed the record of each registered entity view's build (``mv.coordination.ensure_mv_row``)
    before a refresh builds any. A record seeded is a write to the model: seeded by the refresh of
    a view, it would leave this worker behind the model it stored, and the next view's refresh
    refused where its stored rows are of another definition (``mv.refresh``: model_current). The
    caller brings the worker to the model as stored after it (``_entity_tables``)."""
    if state.tenant_db is None:
        return
    from provisa.mv.coordination import ensure_mv_row

    for _view, mv in _registered_builds(state):
        if mv.consistency == "shared":
            await ensure_mv_row(state.model_db, state.tenant_db, mv)


async def _refresh(state: Any, mv: "MVDefinition") -> bool:
    """``mv`` refreshed by the materialized view machinery, one refresh of it at a time in this
    process. Whether its build ran.

    The machinery returns with nothing built when another refresh holds the view's claim
    (``mv.coordination.claim_refresh``: another worker's, or one this process started outside
    this lock). That refresh is waited for, and the view refreshed again: what changed since it
    started (a steward's exclusion) is no input signal, so its build may not have seen it. Any
    other return with nothing built (a refusal the machinery records on the view) is False."""
    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held
    from provisa.mv.refresh import refresh_mv

    async with held(ENTITY_LOCKS, (*bound(), mv.id)):
        while True:
            ran: set[str] = set()
            token = _BUILT_HERE.set(ran)
            try:
                await refresh_mv(
                    state.federation_engine,
                    mv,
                    state.mv_registry,
                    store=state.model_db,
                    ledger=state.tenant_db,
                )
            finally:
                _BUILT_HERE.reset(token)
            if mv.id in ran:
                return True
            holder = await _claim_holder(state, mv)
            if holder is None:
                return False
            log.info("entity view %s: refresh waits for %s's refresh of it", mv.id, holder)
            await asyncio.sleep(CLAIM_POLL_S)


async def _refresh_on_stored_model(
    state: Any, mv: "MVDefinition"
) -> tuple["MVDefinition | None", bool]:
    """:func:`_refresh` of the entity view build ``mv``; again on the model as stored each time
    it is refused for a change stored since this worker loaded its own (``mv.refresh.MODEL_BEHIND``):
    another worker's save, or a detached write (a column's type first recorded, REQ-2320), may land
    between any two views' builds. The build refreshed last, as that model registers it (None: it
    registers the view no longer), and whether it ran."""
    from provisa.api.app import _rebuild_schemas
    from provisa.mv.refresh import MODEL_BEHIND, refresh_failure

    while True:
        built = await _refresh(state, mv)
        if built or refresh_failure(mv) != MODEL_BEHIND:
            return mv, built
        mv.last_error = None  # answered by the refresh below, whose own outcome is read next
        await _rebuild_schemas(announce=False, if_stale=True)
        registered_now = state.mv_registry.get(mv.id)
        if registered_now is None:
            return None, False
        mv = registered_now


async def _claim_holder(state: Any, mv: "MVDefinition") -> str | None:
    """The writer holding a live claim to refresh ``mv`` in this region (its build row in the
    state store: refreshing, its lease not run out), or None."""
    from provisa.mv.coordination import _mvt

    if state.tenant_db is None:
        return None
    async with state.tenant_db.acquire() as conn:
        row = (
            await conn.execute_core(
                sa_select(_mvt.c.status, _mvt.c.writer, _mvt.c.lease_until).where(
                    _mvt.c.mv_id == mv.id
                )
            )
        ).first()
    if row is None or row.status != "refreshing" or row.lease_until is None:
        return None
    if row.lease_until <= datetime.now(timezone.utc):
        return None
    return str(row.writer)


async def first_builds(state: Any) -> list[str]:
    """Each registered entity view whose stored table does not stand yet, or whose build no read
    of its stored rows finds completed (REQ-1920), or which, with no failure, holds rows known to be
    of another definition than the view's now or stands stale, built once through the
    materialized view machinery, links first. Returns the ids of the builds run. With none
    registered the store is not asked: an engine with no store of its own (embedded ClickHouse)
    has none to answer (r516 B3).

    One run at a time per org environment in this process: a run that finds another under way
    waits for it, then builds only what still does not stand -- a view that run built is not
    built again. A view whose refresh built nothing (the machinery refused it) is not among the
    ids, and is tried again by the next run; one refused because this worker had yet to load the
    model as stored (``mv.refresh.MODEL_BEHIND``: a restart's own registration of a source gives
    the views reading it another definition) is run on that model at once. A build that failed
    because its source had moved on (:func:`_source_moved_on`) is run again, on the model as
    stored, until its source's rows are read: no change of its inputs would ask for it."""
    if not _registered_builds(state):
        return []
    key = id(state.mv_registry)
    while True:
        with _FIRST_BUILDS_LOCK:
            running = _FIRST_BUILDS.get(key)
            if running is None:
                mine = _FIRST_BUILDS[key] = concurrent.futures.Future()
                break
        # Shielded: cancelling a wrapped future cancels the one it wraps, so a waiter cancelled (a
        # shutdown) would cancel the run under way's own future, and every other waiter with it.
        await asyncio.shield(asyncio.wrap_future(running))
    try:
        return await _first_builds(state)
    finally:
        with _FIRST_BUILDS_LOCK:
            del _FIRST_BUILDS[key]
        mine.set_result(None)


def first_builds_running(state: Any) -> bool:
    """Whether a run of :func:`first_builds` is under way in this process for ``state``'s org."""
    with _FIRST_BUILDS_LOCK:
        return id(state.mv_registry) in _FIRST_BUILDS


async def _first_builds(state: Any) -> list[str]:
    from provisa.federation.query_residency import builds_completed
    from provisa.mv.models import MVStatus
    from provisa.mv.refresh import MODEL_BEHIND, refresh_failure

    builds = _registered_builds(state)
    if not builds:
        return []
    store = entity_store(state, "first builds")
    # REQ-1920: a view is built once its build completed as a read of its stored rows finds it.
    # Its stored table standing is not that: the text scanner writes a link table's mentions
    # into it (``_entity_text``), which a read refuses until the view's build is recorded.
    completed = await builds_completed(state, [mv for _view, mv in builds])
    ran: list[str] = []
    inputs_built = False
    for view, listed in builds:
        mv = state.mv_registry.get(listed.id)  # as registered now: a build may reload the model
        if mv is None:
            continue
        # A view whose rows are known to be of another definition is built again: the redefined
        # views' rebuilds leave the entity views to this (``mv.view_rebuild._store_alone``), and
        # a carried build is completed as its record holds it (REQ-2006). So is one a model build
        # left stale with no failure (``app_rebuild``: not what its rows were built for) whose
        # rows the record then settled as its own (``view_rebuild.settle``): nothing else builds
        # it. One whose build failed is retried by its entity's refresh, whatever its rows are of:
        # built again by every pass, a build the engine refuses each time filled the swap lane's
        # runner until it was shut down (runs 51126112072, 51144770815).
        # A refusal for a model not loaded yet is no failed build.
        failed = refresh_failure(mv) not in (None, MODEL_BEHIND)
        again = not failed and (mv.built_for_another or mv.status == MVStatus.STALE)
        if mv.id in completed and await store.exists(view) and not again:
            continue
        if not inputs_built:
            # One whose build failed is left to its own retries: this runs after every schema build.
            await _build_inputs(state, retry=False)
            inputs_built = True
        _, built = await _refresh_on_stored_model(state, mv)
        if built:
            ran.append(mv.id)
    return ran + await _moved_on_builds(state)


async def _build_inputs(state: Any, *, retry: bool) -> None:
    """The materialized views the entity views read, each never built, built before any entity
    view's build starts (``mv.view_rebuild.build_inputs``): an entity's sources are read by its
    views' builds as any reader reads them, a materialized view from its stored rows alone
    (REQ-1922). Of every registered entity view, not only those to be built: a domain's link view
    checks the data of each entity it feeds in all of that entity's tables (:func:`_checked`),
    which its own definition does not name."""
    from provisa.mv.view_rebuild import build_inputs

    await build_inputs(state, [mv for _view, mv in _registered_builds(state)], retry=retry)


async def _moved_on_builds(state: Any) -> list[str]:
    """The builds whose source had moved on, run again until none is left of them. The ids run."""
    from provisa.api._entity_tables import scan_book
    from provisa.api.app import _rebuild_schemas
    from provisa.mv.refresh import MODEL_BEHIND, refresh_failure

    book = scan_book()
    ran: list[str] = []
    while waiting := _moved_on(state, book):
        await asyncio.sleep(MOVED_ON_POLL_S)
        await _rebuild_schemas(announce=False, if_stale=True)
        for _view, mv in _registered_builds(state):
            if mv.id not in waiting:
                continue
            mv.last_error = None  # answered by the refresh below, whose own outcome is read next
            if await _refresh(state, mv):
                ran.append(mv.id)
            elif refresh_failure(mv) not in (None, MODEL_BEHIND):
                # Refused before its build for a cause of its own, recorded on the view.
                book.moved_on.discard(mv.id)
    return ran


def start_first_builds(state: Any) -> concurrent.futures.Future[None] | None:
    """REQ-2281 (amended 2026-12-01): :func:`first_builds` on a background worker, detached from
    the build's after-answer pass that calls it, as ``mv.view_rebuild.rebuild_redefined`` starts
    its rebuilds: the pass, and a boot's answer to ``/health``, never wait on an entity build. A
    request that reads a view before its first build ends waits for it, within its deadline
    (``query_residency.note_stored_views``). The future of the work started; None when no entity view is registered."""
    from provisa.core.connection_loop import spawn_background  # noqa: PLC0415

    if not _registered_builds(state):
        return None
    return spawn_background(first_builds(state), name="entity views: first builds")


def _answer(view: ServedTable, mv: "MVDefinition", book: Any) -> None:
    """Raise what the build of ``view`` failed with, as a steward's refresh answers it: a
    hierarchical cycle (``EdgeCycle``) and a store refusal (``EntityRefused``) by their own
    codes, an edge view's other failures as they are (the graph's scan status records them), and
    every other failure as the entity's failed refresh."""
    from provisa.entities.graph import EdgeCycle
    from provisa.entities.model import EntityRefused
    from provisa.entities.runner import EntityRefreshFailed
    from provisa.mv.models import MVStatus
    from provisa.mv.refresh import refresh_failure

    raised = book.raised.pop(mv.id, None)
    if isinstance(raised, (EdgeCycle, EntityRefused, EntityRefreshFailed)):
        raise raised
    if raised is not None and view.kind == EDGES:
        # The graph's failure is its scan status (``book.edges``), raised as it is.
        raise raised
    failure = refresh_failure(mv) if mv.status == MVStatus.STALE else None
    if raised is None and failure is None:
        return
    error = str(raised) if raised is not None else str(failure)
    raise EntityRefreshFailed(view.key, error) from raised


async def refresh(state: Any, names: set[str] | None, *, edges: bool) -> set[str]:
    """Refresh entities ``names`` (None: every one) through the materialized view machinery: the
    link views of their domains, their hubs and values, then (``edges``) every edge view. A
    build's failure is raised as :func:`_answer` answers it. Returns the entities whose hub
    stood in the store for the first time after it."""
    from provisa.api._entity_tables import scan_book
    from provisa.entities.model import EntityRefused
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import EntityRefreshFailed

    book = scan_book()
    async with state.model_db.acquire() as conn:
        try:
            plans = await load_plans(conn, semantic_node)
        except Exception as exc:
            # The entities asked for, each recorded as failed with the error; a store refusal is
            # answered by its own code.
            from provisa.entities import store as entity_store_repo

            failing = sorted(
                names
                if names is not None
                else [e["name"] for e in await entity_store_repo.list_entities(conn)]
            )
            _record_failure(book, failing, _now(), exc)
            if isinstance(exc, EntityRefused):
                raise
            told = EntityRefreshFailed(
                ", ".join(failing), failure_text(f"entities {', '.join(failing)}", exc)
            )
            if holds_driver_text(exc):
                raise told from None  # REQ-2394: a driver's text may hold a row's values
            raise told from exc
    chosen = [p for p in plans if names is None or p.entity.name in names]
    entities = {p.entity.name for p in chosen}
    domains = {d for p in chosen for d in p.domains}
    wanted = [
        (view, mv)
        for view, mv in _registered_builds(state)
        if (view.kind == LINKS and view.key in domains)
        or (view.kind in (HUB, VALUES) and view.key in entities)
        or (view.kind == EDGES and edges)
    ]
    # An entity asked for whose hub no registration holds is not refreshed: said, by its name.
    unregistered = sorted(entities - {v.key for v, _ in wanted if v.kind == HUB})
    if unregistered:
        raise EntityRefreshFailed(", ".join(unregistered), "its hub view is not registered")
    if not wanted:
        return set()
    await _build_inputs(state, retry=True)
    store = entity_store(state, "entity refresh")
    newly: set[str] = set()
    for view, mv in wanted:
        stood = view.kind != HUB or await store.exists(view)
        mv_id = mv.id
        mv, built = await _refresh_on_stored_model(state, mv)
        if mv is None:
            raise EntityRefreshFailed(view.key, f"view {mv_id} is no longer registered")
        _answer(view, mv, book)
        if not built:
            # A refresh answers for its views' builds: one the machinery returned from with
            # nothing built is never answered with the build before it.
            raise EntityRefreshFailed(view.key, f"view {mv.id} was not built ({mv.status.value})")
        if not stood and await store.exists(view):
            newly.add(view.key)
    return newly
