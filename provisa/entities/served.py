# Copyright (c) 2026 Kenneth Stott
# Canary: deb0bf44-4429-444d-95e9-bff116c442c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS, served: the hubs, link, edge and values tables as registered
materialized views.

Each entity's hub and values table is a view of the Entities domain; each source domain's link
table and entity edge table is a view of that domain. Each is a registered table of the derived
source (``registered_tables``) under the schema :data:`VIEW_SCHEMA`, registered and removed as a
set by :mod:`provisa.entities.views`, listed on the Tables page and in the SQL explorer like any
table, governed by ordinary domain and table rights, and built, refreshed, scheduled, signalled and
reported by the materialized view machinery, whose build of it is the entity build
(:mod:`provisa.entities.views`). Each is stored as a materialized view is: ``mv_<table name>`` in
the materialize store's view schema, where the entity build writes it (:mod:`provisa.entities.runner`).

Each is registered under a stored name unique in the environment (``entity_<kind>__<slug>``) and
served under its model name, its alias: the entity's name for a hub, ``<entity>__values`` for a
values table, ``<domain>_entity_links`` and ``<domain>_entity_edges`` for a domain's link and
edge tables.

The relationships an entity's groundings generate are added to each schema build, between the
grounded tables and the hubs, through each domain's link table as the junction
(:mod:`provisa.entities.relationships`), and each entity's values table relates to its hub on
``hub_key``, by the ids the registered views hold in that build.
"""

# Requirements: REQ-2281

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from provisa.compiler.naming import library_table_alias
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import HUB_COLUMNS, LINK_COLUMNS, VALUE_COLUMNS
from provisa.entities.model import ENTITIES_DOMAIN_ID

#: The schema every entity view is registered under: no person's view is (``config_loader``
#: registers those under ``views``), so a registered row of the derived source under it is one
#: of the entity views and nothing else.
VIEW_SCHEMA = "entity_views"
#: The schema a generated relationship's hub end names its target under (its field names).
ENTITY_SCHEMA = ENTITIES_DOMAIN_ID
#: The kinds of entity view, each the prefix of its stored name.
HUB = "hub"
VALUES = "values"
LINKS = "links"
EDGES = "edges"
KINDS = (HUB, VALUES, LINKS, EDGES)
#: The model name of each domain's link table (``<domain>_entity_links``), and what a generated
#: relationship's junction is named by.
LINK_TABLE = "entity_links"
#: The model name of each domain's entity edge table (REQ-2281, amended 2026-11-30).
EDGE_TABLE = "entity_edges"
#: The suffix of each entity's values table's model name (``<entity>__values``).
VALUES_SUFFIX = "__values"
#: The names of each domain's observation tables: what its links and edges are resolved from in
#: the store, never served.
OBS_TABLE = "entity_observations"
EDGE_OBS_TABLE = "entity_edge_observations"
#: The name of each domain's veto table: its rows' vetoed pairs (REQ-2373), in the store, never
#: served; Context Health reads it.
VETO_TABLE = "entity_vetoes"
#: REQ-2372: the name of each domain's weights table: the weight of each name its rows of an
#: entity hold, in the store, never served; a pair's explanation reads it.
WEIGHTS_TABLE = "entity_name_weights"
#: REQ-2374: the name of each domain's blocks table: the blocks of its rows past their entity's
#: block size limit, never compared, in the store, never served; Context Health reads it.
BLOCKS_TABLE = "entity_blocks"

#: A build column's registered type, by the type the build writes it as.
_REGISTERED_TYPE = {
    "TEXT": "varchar",
    "DOUBLE PRECISION": "double",
    "BOOLEAN": "boolean",
    "TIMESTAMP": "timestamp",
}


def registered_type(kind: str) -> str:
    """The registered type of a build column written as ``kind``."""
    return _REGISTERED_TYPE[kind]


def _slug(key: str) -> str:
    """``key`` as part of a stored name: its letters, digits and underscores, with a digest of
    the whole key, so two entities or domains never share a view."""
    plain = re.sub(r"[^a-z0-9_]", "_", key.lower())  # naming-ok: stored name; the alias is served
    return f"{plain}_{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def stored_name(kind: str, key: str) -> str:
    """The registered table name of the ``kind`` view of ``key`` (an entity or a domain)."""
    return f"entity_{kind}__{_slug(key)}"  # naming-ok: stored name; the alias is served


@dataclass(frozen=True)
class ServedTable:
    """An entity view: its kind, its key (the entity's name for a hub or values table, the
    domain's id for a link or edge table), its domain, stored name, columns, key column,
    description and the model name it is served under (its alias)."""

    kind: str
    key: str
    domain_id: str
    table_name: str
    alias: str
    columns: tuple[tuple[str, str], ...]
    primary: str | None
    description: str

    @property
    def schema_name(self) -> str:
        return VIEW_SCHEMA

    @property
    def mv_id(self) -> str:
        """The id its build is registered under in the view registry (``app_rebuild``)."""
        return f"view-{self.table_name}"

    @property
    def target_table(self) -> str:
        """The table it is stored in, in the materialize store's view schema."""
        return f"mv_{self.table_name}"


def hub_table(entity_name: str) -> ServedTable:
    return ServedTable(
        kind=HUB,
        key=entity_name,
        domain_id=ENTITIES_DOMAIN_ID,
        table_name=stored_name(HUB, entity_name),
        alias=entity_name,
        columns=HUB_COLUMNS,
        primary="hub_key",
        description=f"The {entity_name} hub: one row per resolved {entity_name} (REQ-2281)",
    )


def values_table(entity_name: str) -> ServedTable:
    return ServedTable(
        kind=VALUES,
        key=entity_name,
        domain_id=ENTITIES_DOMAIN_ID,
        table_name=stored_name(VALUES, entity_name),
        # A derived name reads the part before ``__`` as a domain prefix
        # (``naming.bare_field_name``), so the model name is given whole as the alias.
        alias=f"{entity_name}{VALUES_SUFFIX}",
        columns=VALUE_COLUMNS,
        primary=None,
        description=(
            f"The {entity_name} hub rows' values: normalized names, one identifier per kind, "
            "each attribute's survivor and the broader entities' hub rows (REQ-2281)"
        ),
    )


def link_table(domain_id: str) -> ServedTable:
    return ServedTable(
        kind=LINKS,
        key=domain_id,
        domain_id=domain_id,
        table_name=stored_name(LINKS, domain_id),
        alias=library_table_alias(LINK_TABLE, domain_id),
        columns=LINK_COLUMNS,
        primary=None,
        description=(
            f"Domain {domain_id}'s entity links: each grounded value of its source rows and the "
            "hub key its row resolves to, with a score and how it matched (REQ-2281)"
        ),
    )


def edge_table(domain_id: str) -> ServedTable:
    from provisa.entities.graph import EDGE_COLUMNS

    return ServedTable(
        kind=EDGES,
        key=domain_id,
        domain_id=domain_id,
        table_name=stored_name(EDGES, domain_id),
        alias=library_table_alias(EDGE_TABLE, domain_id),
        columns=EDGE_COLUMNS,
        primary=None,
        description=(
            f"Domain {domain_id}'s entity edges: each relationship its tables state between two "
            "hub rows, typed from the closed list, with a score and its source row (REQ-2281)"
        ),
    )


_MAKERS = {HUB: hub_table, VALUES: values_table, LINKS: link_table, EDGES: edge_table}


def entity_view(kind: str, key: str) -> ServedTable:
    """The ``kind`` view of ``key``."""
    return _MAKERS[kind](key)


def is_entity_view(row: Mapping[str, Any]) -> bool:
    """Whether the registered table ``row`` is an entity view."""
    return row.get("source_id") == DERIVED_SOURCE_ID and row.get("schema_name") == VIEW_SCHEMA


def view_of(row: Mapping[str, Any]) -> ServedTable | None:
    """The entity view the registered table ``row`` is, None for any other table. Its kind is its
    stored name's prefix; its key its domain (a link or edge table) or its alias (a hub or values
    table)."""
    if not is_entity_view(row):
        return None
    name: str = row["table_name"]
    for kind in KINDS:
        if not name.startswith(f"entity_{kind}__"):
            continue
        if kind in (LINKS, EDGES):
            key = row["domain_id"]
        else:
            alias = row.get("alias") or ""
            key = alias[: -len(VALUES_SUFFIX)] if kind == VALUES else alias
        view = entity_view(kind, key)
        return view if view.table_name == name else None
    return None


def served_ids(tables: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """The id of each entity view among the build's ``tables``, by (kind, key)."""
    out: dict[tuple[str, str], int] = {}
    for row in tables:
        view = view_of(row)
        if view is not None:
            out[(view.kind, view.key)] = int(row["id"])
    return out


def edge_relationship_id(type_name: str, domain_id: str) -> str:
    return f"entity-edge:{type_name}:{domain_id}"


def edge_relationships(
    types: Iterable[Any],
    declarations: Iterable[dict],
    *,
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
) -> list[dict]:
    """The relationships each domain's edge table yields (REQ-2281, amended 2026-11-30): per
    domain and type it states, a relationship from the type's from hub to its to hub through the
    domain's edge table, discriminated by ``type`` and served under the type's name, and one the
    other way round over the same edges served under its inverse name (REQ-2371). ``ids`` are the
    registered views' ids (:func:`served_ids`); a view not registered yields nothing."""
    from provisa.entities.relationships import GeneratedRelationship

    listed = {t.name: t for t in types}
    by_inverse = {t.inverse_name: t.name for t in listed.values()}
    stated: dict[str, set[str]] = {}
    for d in declarations:
        named = [d["edge_type"]] if d["edge_type"] is not None else (d["kind_map"] or {}).values()
        for n in named:
            name = n if n in listed else by_inverse.get(n)
            if name is not None:
                stated.setdefault(d["domain_id"], set()).add(name)
    rels: list[dict] = []
    for domain_id in sorted(stated):
        edge_id = ids.get((EDGES, domain_id))
        if edge_id is None:
            continue
        for name in sorted(stated[domain_id]):
            t = listed[name]
            source, target = ids.get((HUB, t.from_entity)), ids.get((HUB, t.to_entity))
            if source is None or target is None:
                continue
            forward = GeneratedRelationship(
                id=edge_relationship_id(name, domain_id),
                source_table_id=source,
                source_column="hub_key",
                target_table_id=target,
                target_column="hub_key",
                via_table_id=edge_id,
                via_source_column="from_key",
                via_target_column="to_key",
                via_type_column="type",
                via_type_value=name,
                alias=name,
                cardinality="one-to-many",
                via_label_source="column",
            )
            # REQ-2371 (amended 2026-12-02): the inverse name reads the same edges (those typed
            # by the type's name) the other way round, so the two names cannot drift apart.
            inverse = GeneratedRelationship(
                id=edge_relationship_id(t.inverse_name, domain_id),
                source_table_id=target,
                source_column="hub_key",
                target_table_id=source,
                target_column="hub_key",
                via_table_id=edge_id,
                via_source_column="to_key",
                via_target_column="from_key",
                via_type_column="type",
                via_type_value=name,
                alias=t.inverse_name,
                cardinality="one-to-many",
                via_label_source="fixed",
            )
            for rel, reached in ((forward, t.to_entity), (inverse, t.from_entity)):
                rels.append(
                    rel.as_row(
                        target_table_name=reached,
                        via_table_name=EDGE_TABLE,
                        naming_rules=naming_rules,
                    )
                )
    return rels


#: REQ-2281 (amended 2026-12-01): the roles whose groundings relate their table to the hub. An
#: attribute is carried, not matched, so its values relate nothing.
RELATED_ROLES = frozenset({"name", "identifier", "surrogate"})


def _joinable(source: dict) -> bool:
    """Whether a grounding's column joins its link table's text ``raw_value`` as it is: a text
    column. A surrogate of another type still locates its rows in the link table (by
    ``row_key``), and its table is related to the hub through its text groundings."""
    from provisa.security.masking import is_text_type

    return source.get("data_type") is not None and is_text_type(source["data_type"])


@dataclass(frozen=True)
class _Declared:
    """A grounding as its generated relationship names it."""

    table_id: int
    domain_id: str
    table_name: str
    column_name: str
    role: str


def values_relationship_id(entity_name: str) -> str:
    return f"entity-values:{entity_name}"


def values_relationship_row(
    entity_name: str, values_id: int, hub_id: int, naming_rules: list[dict]
) -> dict[str, Any]:
    """The relationship from an entity's values table to its hub on ``hub_key``: each values row
    belongs to one hub row. Generated as a link table's is, so a reader of both tables joins them
    as an approved relationship (REQ-2281)."""
    from provisa.entities.relationships import GeneratedRelationship

    return GeneratedRelationship(
        id=values_relationship_id(entity_name),
        source_table_id=values_id,
        source_column="hub_key",
        target_table_id=hub_id,
        target_column="hub_key",
        alias=None,
        via_label_source=None,
    ).as_row(target_table_name=entity_name, via_table_name=None, naming_rules=naming_rules)


def relationships(
    entities: Iterable[dict],
    sources: Iterable[dict],
    *,
    registered: Iterable[dict],
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
) -> list[dict]:
    """The relationship rows a schema build adds: one from each registered values table to its
    hub on ``hub_key``, and one from each table with a name, identifier or surrogate grounding to
    its registered hub through its domain's registered link table. ``sources`` are the
    ``groundings.entity_sources`` rows; ``registered`` the build's registered relationships, which
    suppress a generated one on the same columns; ``ids`` the registered views' ids
    (:func:`served_ids`)."""
    from provisa.entities.relationships import generated_relationships

    columns = list(sources)
    held = list(registered)
    rels: list[dict] = []
    for entity in entities:
        name = entity["name"]
        hub_id = ids.get((HUB, name))
        if hub_id is None:
            continue
        values_id = ids.get((VALUES, name))
        if values_id is not None:
            rels.append(values_relationship_row(name, values_id, hub_id, naming_rules))
        grounded = {
            (c["table_id"], c["column_name"]): _Declared(
                c["table_id"], c["domain_id"], c["table_name"], c["column_name"], c["role"]
            )
            for c in columns
            if c["entity"] == name
            and c["role"] in RELATED_ROLES
            and _joinable(c)
            and (LINKS, c["domain_id"]) in ids
        }
        for rel in generated_relationships(
            name,
            [grounded[k] for k in sorted(grounded)],
            hub_table_id=hub_id,
            link_table_id=lambda d: ids[(LINKS, d)],
            registered=held,
        ):
            rels.append(
                rel.as_row(
                    target_table_name=name,
                    via_table_name=LINK_TABLE,
                    naming_rules=naming_rules,
                )
            )
    return rels
