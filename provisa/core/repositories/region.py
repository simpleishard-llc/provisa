# Copyright (c) 2026 Kenneth Stott
# Canary: 809d0493-8e83-4b65-a387-ab6f04cac80a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Repository for an org's REGIONS and the STORES they name (REQ-1921, REQ-1922).

An org selects the platform regions it uses (``org_regions``) and names, for each kind of data,
the store it is kept in there (``stores``: a connection URL, kept as a secret reference). A source
or table that names a region must name one the org selects: :func:`require_selected` is the check
the source and table writes make, against the same rows a config load writes."""

# Requirements: REQ-1921, REQ-1922

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core import model_change, model_uri
from provisa.core.regions import OrgRegion, RegionGrant, StoreConfig
from provisa.core.schema_org import org_regions, stores

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.repositories.integrity import Dependent


class RegionNotSelected(ValueError):
    """A source or table names a region its org does not select."""

    def __init__(self, what: str, region: str, selected: list[str]) -> None:
        self.what, self.region, self.selected = what, region, selected
        if selected:
            why = f"which the org does not select ({', '.join(selected)})"
        else:
            why = "but the org selects no region (the platform declares none, or none is chosen)"
        super().__init__(f"{what} names region {region!r}, {why}")


class OrgNotInRegion(LookupError):
    """A node is asked to serve an org in a region the org does not select."""

    def __init__(self, org_id: str, region: str, selected: list[str]) -> None:
        self.org_id, self.region, self.selected = org_id, region, selected
        super().__init__(
            f"org {org_id!r} does not select region {region!r}, which this node serves "
            f"(it selects {', '.join(selected) if selected else 'none'})"
        )


async def upsert_store(conn: "Connection", store: StoreConfig) -> None:
    """Create a store, or replace its URL."""
    model_change.name(
        "upsert", model_change.uri(model_uri.kind_uri, "stores", store.id)
    )  # REQ-1524
    # The save refuses what the load refuses: the data the org keeps in a region stays readable
    # by its other regions with this store as it now is.
    declared = {s.id: s for s in await list_stores(conn)}
    await _require_named_readable(conn, await list_regions(conn), {**declared, store.id: store})
    await conn.upsert(
        stores,
        {"id": store.id, "url": store.url, "kind": store.kind},
        index_elements=["id"],
        update_columns=["url", "kind"],
    )


async def upsert_region(conn: "Connection", region: OrgRegion) -> None:
    """Select a platform region for the org, or replace the stores it names there."""
    model_change.name(
        "upsert", model_change.uri(model_uri.kind_uri, "regions", region.id)
    )  # REQ-1524
    # The save refuses what the load refuses (provisa/core/regions.py): every store the region
    # names is declared, and its engine store names an engine kind.
    from provisa.core.regions import (
        STORE_ROLES,
        require_engine_kind,
        require_one_materialize_store,
        require_reachable_engine,
    )
    from provisa.core import process_region

    declared = {s.id: s for s in await list_stores(conn)}
    for role in STORE_ROLES:
        if getattr(region, role) not in declared:
            raise ValueError(
                f"region {region.id!r} {role} store {getattr(region, role)!r} is not declared "
                "in stores"
            )
    require_engine_kind(region.id, declared[region.engine])
    require_reachable_engine(
        region.id, declared[region.engine], len(process_region.platform_regions())
    )
    require_one_materialize_store(region)
    regions = [r for r in await list_regions(conn) if r.id != region.id]
    await _require_named_readable(conn, [*regions, region], declared)
    values = region.model_dump()
    await conn.upsert(
        org_regions,
        values,
        index_elements=["id"],
        update_columns=[k for k in values if k != "id"],
    )


async def apply_default_grant(conn: "Connection", grant: "RegionGrant") -> bool:
    """Give a new org the platform's default grant (REQ-1922: "every new organization receives
    it"): its stores, then its regions. An org whose model already names regions -- a demo's
    configuration declares its own -- keeps them. Returns whether the grant was written."""
    if not grant.regions or await list_regions(conn):
        return False
    for store in grant.stores:
        await upsert_store(conn, store)
    for region in grant.regions:
        await upsert_region(conn, region)
    return True


async def list_regions(conn: "Connection") -> list[OrgRegion]:
    """The regions the org selects, by id."""
    rows = await conn.execute_core(select(org_regions).order_by(org_regions.c.id))
    return [OrgRegion.model_validate(dict(r._mapping)) for r in rows.fetchall()]


async def list_stores(conn: "Connection") -> list[StoreConfig]:
    """The stores the org's regions name, by id."""
    rows = await conn.execute_core(
        select(stores.c.id, stores.c.url, stores.c.kind).order_by(stores.c.id)
    )
    return [StoreConfig(id=r.id, url=r.url, kind=r.kind) for r in rows.fetchall()]


async def require_selected(conn: "Connection", what: str, region: str | None) -> None:
    """Refuse ``what`` (a source or table) naming a region its org does not select (REQ-1921).
    None — no region — is always allowed."""
    if region is None:
        return
    selected = [r.id for r in await list_regions(conn)]
    if region not in selected:
        raise RegionNotSelected(what, region, selected)


async def require_table_region(conn: "Connection", what: str, region: str | None) -> None:
    """Refuse a table naming a region its org does not select, or one the org's other regions
    cannot read it in (REQ-1921, REQ-1922): a table's region is where its data lives."""
    await require_selected(conn, what, region)
    if region is None:
        return
    from provisa.core.regions import require_readable_elsewhere

    declared = {s.id: s for s in await list_stores(conn)}
    require_readable_elsewhere(what, region, await list_regions(conn), declared)


async def _require_named_readable(
    conn: "Connection", regions: list[OrgRegion], declared: dict[str, StoreConfig]
) -> None:
    """Refuse a change to the org's regions or stores that leaves a table naming a region its
    other regions cannot read it in (REQ-1922; ``regions.require_readable_elsewhere``). A
    source's region is only a form default: no data lives there."""
    from provisa.core.regions import require_readable_elsewhere
    from provisa.core.schema_org import registered_tables

    if len(regions) < 2:
        return
    t = registered_tables
    named = await conn.execute_core(
        select(t.c.source_id, t.c.schema_name, t.c.table_name, t.c.region).where(
            t.c.region.isnot(None)
        )
    )
    out = [
        (f"table {r.source_id}/{r.schema_name}.{r.table_name}", r.region) for r in named.fetchall()
    ]
    selected = {r.id for r in regions}
    for what, region in out:
        if region in selected:  # a region no longer selected is held by the integrity guard
            require_readable_elsewhere(what, region, regions, declared)


async def require_serves_here(conn: "Connection", org_id: str, node_region: str) -> None:
    """Refuse serving ``org_id`` on a node in ``node_region`` when the org does not select that
    region (REQ-1922: a node serves its region of every org that selects it). The one implicit
    region (no platform regions) serves every org."""
    from provisa.core.regions import DEFAULT_REGION

    if node_region == DEFAULT_REGION:
        return
    selected = [r.id for r in await list_regions(conn)]
    if node_region not in selected:
        raise OrgNotInRegion(org_id, node_region, selected)


async def set_table_region(conn: "Connection", table_id: int, region: str | None) -> str:
    """Set (or, None, remove) the region a registered table's data lives in (REQ-1921) — the one
    place it changes after registration. Refused as a save of the table is. Returns the table's
    name."""
    from sqlalchemy import update

    from provisa.core.schema_org import registered_tables as t

    row = (
        await conn.execute_core(
            select(t.c.source_id, t.c.schema_name, t.c.table_name, t.c.domain_id, t.c.alias).where(
                t.c.id == table_id
            )
        )
    ).fetchone()
    if row is None:
        raise LookupError(f"table {table_id} is not registered")
    model_change.name(  # REQ-1524
        "update region of",
        model_change.uri(model_uri.named_table_uri, row.domain_id, row.alias or row.table_name),
    )
    await require_table_region(
        conn, f"table {row.source_id}/{row.schema_name}.{row.table_name}", region
    )
    await conn.execute_core(update(t).where(t.c.id == table_id).values(region=region))
    return row.table_name


async def set_source_region(conn: "Connection", source_id: str, region: str | None) -> None:
    """Set (or, None, remove) the region the admin form starts a source's new tables in
    (REQ-1921). It moves no existing table: each carries its own."""
    from sqlalchemy import update

    from provisa.core.schema_org import sources

    model_change.name(
        "update region of", model_change.uri(model_uri.source_uri, source_id)
    )  # REQ-1524
    await require_selected(conn, f"source {source_id}", region)
    done = await conn.execute_core(
        update(sources).where(sources.c.id == source_id).values(region=region)
    )
    if done.rowcount == 0:
        raise LookupError(f"source {source_id!r} is not registered")


class RegionDeleteRefused(ValueError):
    """A store or a region is still named by something that would be left pointing at nothing
    (REQ-1918): a store by a region, a region by a source or table."""

    def __init__(self, kind: str, key: str, blocking: "list[Dependent]") -> None:
        self.kind, self.key, self.blocking = kind, key, blocking
        named = ", ".join(f"{d.ref.kind} {d.name or d.ref.id}" for d in blocking)
        super().__init__(f"{kind} {key!r} is still named by: {named}")


async def delete_store(conn: "Connection", store_id: str) -> bool:
    """Remove one of the org's stores. False when there is no such store; refused
    (:class:`RegionDeleteRefused`) while a region names it."""
    return await _delete(conn, "store", stores, store_id)


async def delete_region(conn: "Connection", region_id: str) -> bool:
    """Stop selecting one platform region for the org. False when it is not selected; refused
    (:class:`RegionDeleteRefused`) while a source or table names it."""
    return await _delete(conn, "region", org_regions, region_id)


async def _delete(conn: "Connection", kind: str, table, key: str) -> bool:
    from sqlalchemy import delete

    from provisa.core.repositories.consequences import admit_delete
    from provisa.core.repositories.integrity import ObjectRef, remove_parts

    model_change.name("delete", model_change.uri(model_uri.kind_uri, f"{kind}s", key))  # REQ-1524
    exists = await conn.execute_core(select(table.c.id).where(table.c.id == key))
    if exists.fetchone() is None:
        return False
    ref = ObjectRef(kind, key)
    await admit_delete(conn, ref, lambda blocking: RegionDeleteRefused(kind, key, blocking))
    await remove_parts(conn, ref)
    await conn.execute_core(delete(table).where(table.c.id == key))
    return True
