# Copyright (c) 2026 Kenneth Stott
# Canary: e27251a0-cd60-4f36-9912-61fd897b19e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ops views over what a region keeps, on a node of a region (REQ-1922, REQ-1386).

An ops view reads the org's model, its record (the statements it served: ``query_audit_log``,
``sla_breach_log``) or its state (its replica builds). With no platform regions all three are one
database and every ops view is a view there (``startup_seed._seed_ops_domain``). In a region the
record and the state are kept in the region's own stores, so a view of the model's database over
them reads tables no row is written to.

There, each ops view is read where its tables are:

* one that reads one store only -- the record, or the state -- is laid out in that store, as
  written (:func:`lay_out`);
* one that also reads the model (a table's name, a user's) is the engine's: its SQL, each table
  read from the catalog the engine attaches its store under (:func:`engine_view_tree`).

Every one of them is read under :data:`CATALOG` on such a node (:func:`table_catalogs`), whose
views the engine defines over its attaches (``DuckDBFederationRuntime.attach_region_ops``).
"""

# Requirements: REQ-1922, REQ-1386, REQ-884

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

import sqlglot
from sqlglot import exp

from provisa.compiler.cte_utils import physical_tables

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.api.app import AppState
    from provisa.compiler.sql_types import CompilationContext
    from provisa.core.database import Database

#: The catalog a region's node reads these ops views under.
CATALOG = "provisa_region_ops"

MODEL = "model"
RECORD = "record"
STATE = "state"


@cache
def _views() -> dict[str, tuple[str, frozenset[str], exp.Expr]]:
    """Every ops view's DDL, the relations it reads and its CREATE VIEW tree, by the view's name,
    in the order the model's seed creates them: each DDL parsed once, here; every reader takes the
    tree. Shared: a reader that changes a tree copies it first."""
    from provisa.api._meta_views import (
        _OPS_LOG_TABLE_VIEWS,
        _OPS_REPORT_VIEWS,
        _ops_table_usage_ddl,
    )

    ddls = [*_OPS_LOG_TABLE_VIEWS.values(), _ops_table_usage_ddl(), *_OPS_REPORT_VIEWS.values()]
    views: dict[str, tuple[str, frozenset[str], exp.Expr]] = {}
    for ddl in ddls:
        # REQ-913: template -- Provisa's own constant view DDL, authored as text and parsed once.
        tree = sqlglot.parse_one(ddl, read="postgres")
        own = tree.this.name
        views[own] = (ddl, frozenset(t.name for t in _relations(tree) if t.name != own), tree)
    return views


def _definitions() -> dict[str, str]:
    """Every ops view's DDL, by the view's name, in the order the model's seed creates them."""
    return {name: ddl for name, (ddl, _reads, _tree) in _views().items()}


def _relations(tree: exp.Expr) -> list[exp.Table]:
    """The relations ``tree`` reads: its tables, not a table function (``jsonb_array_elements_text``
    over a column) or a CTE in scope read in their place."""
    return [t for t in physical_tables(tree) if isinstance(t.this, exp.Identifier)]


@cache
def _sides() -> dict[str, frozenset[str]]:
    """The stores each ops view reads, through the views it reads."""
    from provisa.core.store_sides import side_of

    views = _views()
    sides: dict[str, frozenset[str]] = {}

    def of(name: str) -> frozenset[str]:
        if name in sides:
            return sides[name]
        if name in views:
            found: set[str] = set()
            for read in views[name][1]:
                found |= of(read)
            sides[name] = frozenset(found)
            return sides[name]
        try:
            return frozenset({side_of(name)})
        except KeyError:
            return frozenset({MODEL})  # a meta view the model's seed creates there (tags_meta)

    for name in views:
        of(name)
    return sides


def store_views(side: str) -> list[str]:
    """The ops views that read only ``side`` (the record, or the state), in creation order."""
    return [name for name, read in _sides().items() if read == {side}]


def engine_views() -> list[str]:
    """The ops views that read the model and a region's store, in creation order."""
    return [name for name, read in _sides().items() if MODEL in read and read & {RECORD, STATE}]


def region_views() -> frozenset[str]:
    """Every ops view a region's node reads under :data:`CATALOG`."""
    return frozenset([*store_views(RECORD), *store_views(STATE), *engine_views()])


@cache
def ops_tables_reading(relation: str) -> tuple[str, ...]:
    """The ops tables, by the name each is registered under in the ops domain, whose view reads
    ``relation`` itself or through another ops view (``query_audit_log``: the reports REQ-1386
    builds on the query audit log), in creation order."""
    from provisa.api._meta_views import _OPS_LOG_TABLE_ALIAS

    views = _views()
    reads: dict[str, bool] = {}

    def of(name: str) -> bool:
        if name not in reads:
            direct = views[name][1] if name in views else frozenset()
            reads[name] = relation in direct or any(of(r) for r in direct if r in views)
        return reads[name]

    registered = {view: tbl for tbl, view in _OPS_LOG_TABLE_ALIAS.items()}
    # ops_table_usage is a helper view, registered as no table: it is read through the reports.
    return tuple(
        registered.get(name, name) for name in views if of(name) and name != "ops_table_usage"
    )


#: The source the ops views are registered under.
OPS_SOURCE = "provisa-admin"


def table_catalogs() -> dict[tuple[str, str], str]:
    """The catalog each of these views is read under, by (source, physical name), on a node of a
    region; empty on a node of no region, which reads them from the model's database."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION

    if process_region.region() == DEFAULT_REGION:
        return {}
    return {(OPS_SOURCE, name): CATALOG for name in region_views()}


async def lay_out(db: "Database", side: str) -> None:
    """Create, in the region's ``side`` store ``db`` is a handle on, the ops views that read only
    that store, as the model's seed creates every ops view in a deployment with no regions."""
    from provisa.api.startup_seed import _seed_view
    from provisa.core.database import Database

    layout = Database(db.engine, name="org-layout", search_path=db.search_path)
    definitions = _definitions()
    async with layout.acquire() as conn:
        for name in store_views(side):
            await _seed_view(conn, definitions[name])


def engine_view_tree(name: str, *, catalogs: dict[str, tuple[str, str]]) -> exp.Query:
    """``name``'s SELECT for the engine, as a tree, each table it reads named in full: ``catalogs``
    gives the ``(catalog, schema)`` the engine reads each side under -- the model's, the record
    store's, the state store's -- and :data:`CATALOG` under the model's schema for these views."""
    from provisa.core.store_sides import side_of

    views = _views()
    select = views[name][2].expression.copy()
    for table in _relations(select):
        if table.name in views:
            read = _sides()[table.name]
            side = next(iter(read)) if len(read) == 1 else None
            catalog, schema = (
                catalogs[side] if side in (RECORD, STATE) else (CATALOG, catalogs[MODEL][1])
            )
        else:
            try:
                side = side_of(table.name)
            except KeyError:
                side = MODEL
            catalog, schema = catalogs[side]
        table.set("catalog", exp.to_identifier(catalog, quoted=True))
        table.set("db", exp.to_identifier(schema, quoted=True))
    return select


def region_stores(state: "AppState") -> tuple[str, "Database", "Database"] | None:
    """The bound org's model schema and the handles of the record and state stores its region
    keeps, on a node of a region; None on a node of no region, whose ops views are the model
    database's own."""
    if not table_catalogs():
        return None
    model_db, record_db, state_db = state.model_db, state.record_db, state.tenant_db
    # bound with the org runtime and the region's stores
    assert model_db is not None and record_db is not None and state_db is not None
    schema = model_db.search_path
    assert schema is not None  # an org's model store is laid out in the org's schema
    return schema, record_db, state_db


def store_catalog(side: str, db: "Database") -> str:
    """The catalog the engine reads the region's ``side`` store under, for the org whose schema
    there ``db`` holds: one per store and org."""
    return f"provisa_{side}__{db.search_path}"


def view_trees(model_schema: str, record: "Database", held: "Database") -> dict[str, exp.Query]:
    """Every one of these views' SELECT, by name, as a tree (REQ-913): a view laid out in a
    region's store read from there, one that also names the model's tables over the model's
    catalog and the stores' (:func:`store_catalog`). Each engine writes them in its dialect."""
    from provisa.federation.sql_nodes import select_all, table

    stores = {
        RECORD: (store_catalog(RECORD, record), record.search_path),
        STATE: (store_catalog(STATE, held), held.search_path),
    }
    views: dict[str, exp.Query] = {
        name: select_all(table(catalog, schema, name))
        for side, (catalog, schema) in stores.items()
        for name in store_views(side)
    }
    catalogs = {MODEL: ("provisa_admin", model_schema), **stores}
    views.update({name: engine_view_tree(name, catalogs=catalogs) for name in engine_views()})
    return views


def engine_attachment(
    state: "AppState",
) -> tuple[str, dict[str, str], dict[str, exp.Query]] | None:
    """What DuckDB attaches and defines to read these views for the bound org, on a node of a
    region: the model's schema they are read under, the region's record and state stores by the
    catalog each is attached under (catalog -> libpq DSN), and every view's SELECT tree by name."""
    from provisa.federation.native_backend import libpq_dsn

    bound = region_stores(state)
    if bound is None:
        return None
    model_schema, record, held = bound
    stores = {
        store_catalog(RECORD, record): libpq_dsn(record.engine.url),
        store_catalog(STATE, held): libpq_dsn(held.engine.url),
    }
    return model_schema, stores, view_trees(model_schema, record, held)


def reads_region_views(ctx: "CompilationContext", table_ids: "Iterable[int]") -> bool:
    """Whether a statement reading ``table_ids`` reads one of these views where this node reads
    them under :data:`CATALOG` (a node of a region): the engine reads it, not the model's database."""
    ids = set(table_ids)
    return any(
        meta.catalog_name == CATALOG and meta.table_id in ids for meta in ctx.tables.values()
    )
