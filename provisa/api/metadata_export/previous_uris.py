# Copyright (c) 2026 Kenneth Stott
# Canary: e5667911-16cc-464c-8179-3ce8af77c7a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An exported object's previous URIs, sent as aliases of its current one (REQ-2294).

A rename, or a table's move to another domain, gives the object a new URI. A catalog, a lineage
store or a citation holding the old one still has to find it, so the export carries every URI the
object was published under before. They are read from the record of what was published
(:mod:`provisa.core.repositories.exported_uri`): a URI no publish ever sent is held by no catalog.
"""

# Requirements: REQ-2294

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from provisa.api.metadata_export.model import MetadataSnapshot
from provisa.core.model_uri import column_uri, table_uri
from provisa.core.models import Table
from provisa.core.repositories.exported_uri import source_object


def _table_object(fqn: str) -> str:
    return f"table:{fqn}"


def _column_object(fqn: str) -> str:
    return f"column:{fqn}"


def _relationship_object(relationship_id: str) -> str:
    return f"relationship:{relationship_id}"


def _product_object(product_id: str) -> str:
    return f"data-product:{product_id}"


def _term_object(term_id: int) -> str:
    return f"term:{term_id}"


def published_objects(snapshot: MetadataSnapshot) -> dict[str, str]:
    """``{object: semantic_uri}`` for every object ``snapshot`` publishes whose URI can change."""
    current = {source_object(s.id): s.semantic_uri for s in snapshot.sources}
    for table in snapshot.tables:
        current[_table_object(table.ref.fqn())] = table.semantic_uri
        for column in table.columns:
            current[_column_object(column.ref.fqn())] = column.semantic_uri
    current.update({_relationship_object(r.id): r.semantic_uri for r in snapshot.relationships})
    current.update({_product_object(p.id): p.semantic_uri for p in snapshot.data_products})
    current.update({_term_object(t.term_id): t.semantic_uri for t in snapshot.glossary_terms})
    return current


def advance(held: Mapping[str, str], current: Mapping[str, str]) -> dict[str, str]:
    """The record ``held`` (``{semantic_uri: object}``) once ``current`` (``{object:
    semantic_uri}``) is published.

    A URI whose recorded object is gone, and which another object now has, is the same model
    object re-platformed to another source (REQ-1385: the URI is the identity), so that object
    takes over the old one's whole record. A URI its recorded object was renamed away from, and
    which another object now has, is the new holder's alone."""
    after = dict(held)
    uris_of: dict[str, list[str]] = {}
    for uri, obj in after.items():
        uris_of.setdefault(obj, []).append(uri)
    for obj, uri in current.items():
        holder = after.get(uri)
        if holder is None or (holder in current and current[holder] != uri):
            after[uri] = obj
        elif holder not in current:
            for earlier in uris_of[holder]:
                after[earlier] = obj
    return after


def model_uris(tables: Iterable[Table], org_id: str | None) -> frozenset[str]:
    """The URI of every table and column in the model, published or not."""
    uris: set[str] = set()
    for table in tables:
        uris.add(table_uri(org_id, table))
        uris.update(column_uri(org_id, table, c.name, c.alias) for c in table.columns)
    return frozenset(uris)


def with_previous_uris(snapshot: MetadataSnapshot, held: Mapping[str, str]) -> MetadataSnapshot:
    """``snapshot`` with each object's previous URIs, from the record ``held``.

    A URI in use now is no alias: neither one ``snapshot`` publishes nor one an unpublished table
    of the model holds (``MetadataSnapshot.model_uris``)."""
    current = published_objects(snapshot)
    in_use = {*snapshot.model_uris, *current.values()}
    previous: dict[str, tuple[str, ...]] = {}
    for uri, obj in advance(held, current).items():
        if uri not in in_use:
            previous[obj] = (*previous.get(obj, ()), uri)
    if not previous:
        return snapshot

    def of(obj: str) -> tuple[str, ...]:
        return previous.get(obj, ())

    return replace(
        snapshot,
        sources=[replace(s, previous_uris=of(source_object(s.id))) for s in snapshot.sources],
        tables=[
            replace(
                table,
                previous_uris=of(_table_object(table.ref.fqn())),
                columns=[
                    replace(c, previous_uris=of(_column_object(c.ref.fqn()))) for c in table.columns
                ],
            )
            for table in snapshot.tables
        ],
        relationships=[
            replace(r, previous_uris=of(_relationship_object(r.id))) for r in snapshot.relationships
        ],
        data_products=[
            replace(p, previous_uris=of(_product_object(p.id))) for p in snapshot.data_products
        ],
        glossary_terms=[
            replace(t, previous_uris=of(_term_object(t.term_id))) for t in snapshot.glossary_terms
        ],
    )
