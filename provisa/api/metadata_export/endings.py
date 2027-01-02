# Copyright (c) 2026 Kenneth Stott
# Canary: 7a1f52c8-94de-4b06-8c3b-d5e06f2a9b41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is published of a retired object (REQ-1387, ENDINGS ARE PUBLISHED).

A retired term, table or column stays in each catalog an earlier publish put it in, marked retired:
by the catalog's own deprecation, or by a note opening its description where it has none. Its
binding is kept, so the mark lands on the entity the catalog already has. Nothing is created
retired: a catalog that never held the object is told nothing of it, and a draft, which never
publishes, has no ending to publish.

The snapshot carries the retired objects apart from those in service, and :func:`for_target` puts
into what one target is sent the ones that target holds. Everything else built on a snapshot (the
import review, the record of what was published) reads what is in service alone.
"""

# Requirements: REQ-1387

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from provisa.api.metadata_export.model import (
    AssetKind,
    AssetRef,
    ColumnAsset,
    DomainAsset,
    MetadataSnapshot,
    SourceAsset,
    TableAsset,
    ending_note,
    noted,
)
from provisa.api.metadata_export.previous_uris import published_objects, term_object
from provisa.core.model_uri import domain_uri, named_column_uri, named_table_uri, source_uri

if TYPE_CHECKING:
    from provisa.api.metadata_export.provider import MetadataExport
    from provisa.core.database import Connection


@dataclass(frozen=True)
class RetiredRows:
    """The store's retired objects, as the repositories read them."""

    #: Every retired table, each with its ``columns`` and ``retired_columns``.
    tables: list[dict] = field(default_factory=list)
    #: The retired columns of each table in service, by its address (source, schema, table).
    columns: Mapping[tuple[str, ...], list[dict]] = field(default_factory=dict)
    #: Every source and domain, live or retired, by the key its tables name it by.
    sources: Mapping[str, dict] = field(default_factory=dict)
    domains: Mapping[str, dict] = field(default_factory=dict)


async def load(conn: "Connection") -> RetiredRows:
    """Every retired table and column of the org, with the sources and domains they sit in."""
    from sqlalchemy import select

    from provisa.core.repositories import domain as domain_repo
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import registered_tables as rt

    columns = await table_repo.retired_columns_by_table(conn)
    tables = await table_repo.list_all(conn, retired=True)
    for row in tables:
        row["retired_columns"] = columns.pop(row["id"], [])
    addresses = {
        r.id: (r.source_id, r.schema_name, r.table_name)
        for r in (
            await conn.execute_core(
                select(rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name).where(
                    rt.c.id.in_(list(columns))
                )
            )
        ).fetchall()
    }
    return RetiredRows(
        tables=tables,
        columns={addresses[table_id]: rows for table_id, rows in columns.items()},
        sources={
            r["id"]: r
            for retired in (False, True)
            for r in await source_repo.list_all(conn, retired=retired)
        },
        domains={
            r["id"]: r
            for retired in (False, True)
            for r in await domain_repo.list_all(conn, retired=retired)
        },
    )


def _live_id(row: dict) -> str:
    """The id a source or domain is known by: a retired one is kept under a key of its own, with
    the id it had beside it (REQ-2248)."""
    return row["retired_id"] if row["retired"] else row["id"]


def _container_note(row: dict) -> str | None:
    return ending_note(row["status_reason"]) if row["retired"] else None


def _column(
    row: dict, table: tuple[str, ...], domain_id: str | None, name: str, org_id: str | None
) -> ColumnAsset:
    """A column row of a table addressed ``table`` and named ``name`` in ``domain_id``."""
    return ColumnAsset(
        ref=AssetRef(kind=AssetKind.COLUMN, parts=(*table, row["column_name"])),
        name=row["column_name"],
        data_type=row["data_type"] or "",
        description=row["description"] or "",
        aliases=(row["alias"],) if row["alias"] else (),
        semantic_uri=named_column_uri(org_id, domain_id, name, row["column_name"], row["alias"]),
        subtype=row["subtype"],
        ending=ending_note(row["status_reason"]) if row.get("retired") else None,
    )


def _table(row: dict, rows: RetiredRows, org_id: str | None) -> TableAsset:
    source_id = _live_id(rows.sources[row["source_id"]])
    domain = rows.domains.get(row["domain_id"])  # '' for a table in no domain
    domain_id = _live_id(domain) if domain is not None else row["domain_id"]
    address = (source_id, row["schema_name"], row["table_name"])
    name = row["alias"] or row["table_name"]
    return TableAsset(
        ref=AssetRef(kind=AssetKind.TABLE, parts=address),
        name=row["table_name"],
        source_id=source_id,
        domain_id=domain_id,
        description=row["description"] or "",
        aliases=(row["alias"],) if row["alias"] else (),
        columns=[
            _column(c, address, domain_id, name, org_id)
            for c in (*row["columns"], *row["retired_columns"])
        ],
        semantic_uri=named_table_uri(org_id, domain_id, name),
        primary_key=tuple(c["column_name"] for c in row["columns"] if c["is_primary_key"]),
        is_view=row["view_sql"] is not None,
        ending=ending_note(row["status_reason"]),
    )


def _containers(
    tables: list[dict], rows: RetiredRows, org_id: str | None
) -> tuple[list[SourceAsset], list[DomainAsset]]:
    """The sources and domains the retired ``tables`` sit in, each under the id it is known by: a
    catalog seats a table in its source, and the source of a retired table may publish nothing
    else. No catalog here has a deprecation of a source or a domain, so a retired one's
    description says it."""
    sources: dict[str, SourceAsset] = {}
    domains: dict[str, DomainAsset] = {}
    for table in tables:
        # A view's source is the derived layer's (MetadataSnapshot.container_sources seats it).
        if table["view_sql"] is None:
            row = rows.sources[table["source_id"]]
            live_id = _live_id(row)
            sources[live_id] = SourceAsset(
                ref=AssetRef(kind=AssetKind.SOURCE, parts=(live_id,)),
                id=live_id,
                source_type=row["type"],
                description=noted(_container_note(row), row["description"] or ""),
                semantic_uri=source_uri(org_id, live_id),
                database=row["database"] or "",
            )
        domain = rows.domains.get(table["domain_id"])
        if domain is not None and domain["retired"]:
            live_id = _live_id(domain)
            domains[live_id] = DomainAsset(
                id=live_id,
                description=noted(_container_note(domain), domain["description"] or ""),
                steward=None,
                pending=False,  # out of service: nothing is waiting for a steward
                semantic_uri=domain_uri(org_id, live_id),
                retired=True,
            )
    return list(sources.values()), list(domains.values())


def with_endings(
    snapshot: MetadataSnapshot,
    rows: RetiredRows,
    published: Mapping[str, str],
    live_tables: set[tuple[str, ...]],
) -> MetadataSnapshot:
    """``snapshot`` with the retired objects that have an ending to publish.

    A term is one that was published: the record of it, ``published`` (``{semantic_uri:
    object}``), names the term, so a retired draft is left out. Anything whose URI an object in
    service has now is left out too, the catalog's entity being that object's; so is a table
    whose address one of ``live_tables`` has. Of two retired tables at one URI the later retired
    is the one the catalog holds."""
    org_id = snapshot.uri_org_id
    in_use = {*snapshot.model_uris, *published_objects(snapshot).values()}
    terms = [
        t
        for t in snapshot.retired_terms
        if t.semantic_uri not in in_use and published.get(t.semantic_uri) == term_object(t.term_id)
    ]
    # REQ-1387: a successor is named only when a catalog may be told its name: it is published
    # itself, in service or retired. A draft or a withheld term is neither.
    names = {t.term_id: t.name for t in (*snapshot.glossary_terms, *terms)}
    edges = [
        e
        for e in snapshot.retired_term_edges
        if e.from_term_id in names and e.to_term_id in {t.term_id for t in terms}
    ]
    terms = [
        replace(
            t,
            replaced_by=tuple(
                sorted(names[e.from_term_id] for e in edges if e.to_term_id == t.term_id)
            ),
        )
        for t in terms
    ]
    latest: dict[str, tuple[dict, TableAsset]] = {}
    for row in sorted(rows.tables, key=lambda r: r["status_at"]):
        table = _table(row, rows, org_id)
        if table.semantic_uri not in in_use and table.ref.parts not in live_tables:
            latest[table.semantic_uri] = (row, table)
    sources, domains = _containers([row for row, _ in latest.values()], rows, org_id)
    return replace(
        snapshot,
        retired_terms=terms,
        retired_term_edges=edges,
        retired_tables=[table for _, table in latest.values()],
        retired_table_sources=sources,
        retired_domains=domains,
        tables=[
            replace(
                table,
                retired_columns=[
                    column
                    for column in (
                        _column(
                            row,
                            table.ref.parts,
                            table.domain_id,
                            table.aliases[0] if table.aliases else table.name,
                            org_id,
                        )
                        for row in rows.columns.get(table.ref.parts, ())
                    )
                    if column.semantic_uri not in in_use
                ],
            )
            for table in snapshot.tables
        ],
    )


def ending_uris(snapshot: MetadataSnapshot) -> set[str]:
    """Every URI whose binding an ending keeps, sent or not."""
    uris = {term.semantic_uri for term in snapshot.retired_terms}
    for table in snapshot.retired_tables:
        uris.add(table.semantic_uri)
        uris.update(column.semantic_uri for column in table.columns)
    uris.update(c.semantic_uri for table in snapshot.tables for c in table.retired_columns)
    # A source bound of its own (Alation) is held by the retired tables in it.
    uris.update(source.semantic_uri for source in snapshot.retired_table_sources)
    return uris


def for_target(snapshot: MetadataSnapshot, exporter: "MetadataExport") -> MetadataSnapshot:
    """``snapshot`` as ``exporter`` is sent it: with the endings of what its target holds, the
    binding an earlier publish kept being what says it does. An exporter that serves data is sent
    no retired table or column: a retired one is not served (REQ-2248)."""
    held = exporter.stored_bindings
    terms = [t for t in snapshot.retired_terms if t.semantic_uri in held]
    if terms:
        sent = [*snapshot.glossary_terms, *terms]
        ids = {t.term_id for t in sent}
        snapshot = replace(
            snapshot,
            glossary_terms=sent,
            glossary_edges=[
                *snapshot.glossary_edges,
                *(
                    e
                    for e in snapshot.retired_term_edges
                    if e.from_term_id in ids and e.to_term_id in ids
                ),
            ],
        )
    retired = [t for t in snapshot.retired_tables if t.semantic_uri in held]
    if not retired and not any(t.retired_columns for t in snapshot.tables):
        return snapshot
    if exporter.serves_data:
        return snapshot

    def column(c: ColumnAsset) -> ColumnAsset:
        if c.ending is None or AssetKind.COLUMN in exporter.deprecates:
            return c
        return replace(c, description=noted(c.ending, c.description))

    tables = [
        replace(
            t,
            columns=[*t.columns, *(column(c) for c in t.retired_columns if c.semantic_uri in held)],
        )
        if t.retired_columns
        else t
        for t in snapshot.tables
    ]
    for table in retired:
        described = (
            table.description
            if AssetKind.TABLE in exporter.deprecates
            else noted(table.ending, table.description)
        )
        tables.append(
            replace(
                table,
                description=described,
                columns=[column(c) for c in table.columns if c.semantic_uri in held],
            )
        )
    seated = {t.source_id for t in retired} - {s.id for s in snapshot.sources}
    placed = {t.domain_id for t in retired} - {d.id for d in snapshot.domains}
    return replace(
        snapshot,
        tables=tables,
        sources=[
            *snapshot.sources,
            *(s for s in snapshot.retired_table_sources if s.id in seated),
        ],
        domains=[*snapshot.domains, *(d for d in snapshot.retired_domains if d.id in placed)],
    )
