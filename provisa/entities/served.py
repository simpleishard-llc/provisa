# Copyright (c) 2026 Kenneth Stott
# Canary: deb0bf44-4429-444d-95e9-bff116c442c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS, served: the hubs and link tables as ordinary governed tables.

Each entity's hub is a table of the Entities domain; each source domain's link table is a table of
that domain. Both are tables of the derived source (defined by Provisa, scanned from no system),
added to every schema build once built, and read from the materialize store, where the refresh
writes them (:mod:`provisa.entities.runner`): each is a replica-store table of the derived source,
under the one replica name (``replica_address.replica_table_name``), and the engine's read of its
registered name is routed there (``replica_routing.replica_routes``).

A table's id is negative, as a Class table's is (it is no registered table's), and below every
Class table id (``ontology_classes.CLASS_TABLE_ID_FLOOR``), so neither is read as the other.

The relationships an entity's groundings generate are added to the same build, between the
grounded tables and the hubs, through each domain's link table as the junction
(:mod:`provisa.entities.relationships`), and each entity's values table relates to its hub on
``hub_key``. A table whose store table is not built yet is not served,
and generates no relationship; the refresh that first builds it rebuilds the schema.
"""

# Requirements: REQ-2281

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from provisa.compiler.naming import domain_to_sql_name, junction_field_name, library_table_alias
from provisa.compiler.ontology_classes import CLASS_TABLE_ID_FLOOR
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import HUB_COLUMNS, LINK_COLUMNS, VALUE_COLUMNS
from provisa.entities.model import ENTITIES_DOMAIN_ID, KEY_ROLE

#: The schema every hub is registered under; a link table is registered under its domain's id.
ENTITY_SCHEMA = ENTITIES_DOMAIN_ID
#: The name of each domain's link table.
LINK_TABLE = "entity_links"
#: The name of each domain's entity edge table (REQ-2281, amended 2026-11-30).
EDGE_TABLE = "entity_edges"
#: The suffix of each entity's values table (``<entity>__values``), in the Entities domain.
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
#: REQ-2281 (amended 2026-12-03): the name of each domain's column alias table: the aliases its
#: alias columns hold, each with the names it maps to, in the store, never served; Context Health
#: and the text scanner's vocabulary read it.
ALIASES_TABLE = "entity_column_aliases"
#: REQ-2281 rule 13: the name of each domain's scanned mentions table: each entity mention of its
#: scanned texts with its span, spelling and score, in the store, never served; the MENTIONS edges
#: are read from it.
MENTIONS_TABLE = "entity_mentions"

_HUB_ID_BASE = -CLASS_TABLE_ID_FLOOR
# A values table's id is above every hub id a term id reaches, and below every link id.
_VALUES_ID_BASE = _HUB_ID_BASE + (_HUB_ID_BASE >> 1)
_LINK_ID_BASE = _HUB_ID_BASE << 10
_EDGE_ID_BASE = _HUB_ID_BASE << 11
# 40 bits: a link id stays below every hub id, an edge table id below every link id, and both
# within a 64-bit integer.
_DIGEST_HEX = 10

#: A build column's registered type, by the type the build writes it as.
_REGISTERED_TYPE = {
    "TEXT": "varchar",
    "DOUBLE PRECISION": "double",
    "BOOLEAN": "boolean",
    "TIMESTAMP": "timestamp",
}


def hub_table_id(term_id: int) -> int:
    return -(_HUB_ID_BASE + term_id)


def values_table_id(term_id: int) -> int:
    return -(_VALUES_ID_BASE + term_id)


def link_table_id(domain_id: str) -> int:
    digest = int(hashlib.sha256(domain_id.encode()).hexdigest()[:_DIGEST_HEX], 16)
    return -(_LINK_ID_BASE + digest)


def edge_table_id(domain_id: str) -> int:
    digest = int(hashlib.sha256(domain_id.encode()).hexdigest()[:_DIGEST_HEX], 16)
    return -(_EDGE_ID_BASE + digest)


def is_entity_table_id(table_id: int) -> bool:
    """Whether ``table_id`` is a hub's, a link table's or an edge table's."""
    return table_id <= -_HUB_ID_BASE


def _column(name: str, kind: str, *, key: bool, visible_to: list[str]) -> dict[str, Any]:
    """A served column, in the shape a registered table's column takes (``fetch_tables``)."""
    return {
        "column_name": name,
        "data_type": _REGISTERED_TYPE[kind],
        "visible_to": list(visible_to),
        "masks": [],
        "alias": None,
        "description": None,
        "path": None,
        "is_primary_key": key,
        "object_fields": [],
        "native_filter_type": None,
        "native_filter_required": None,
        "required_by_steward": False,
        "scope": "domain",
        "gql_selection": None,
        "epoch_unit": None,
        "array_depth": 0,
        "element_type": None,
        "native_type": None,
        "native_platform": None,
        "subtype": None,
        "fake": None,
        "fake_stable": False,
        "fake_stable_version": None,
        "synthetic_rule": None,
        "fake_why": None,
        "embedding": False,
        "embedding_model": None,
    }


@dataclass(frozen=True)
class ServedTable:
    """A hub or a link table, as the build serves it."""

    id: int
    domain_id: str
    schema_name: str
    table_name: str
    columns: tuple[tuple[str, str], ...]
    key: str | None
    description: str
    #: The model name it is served under: none for a hub, served as its entity's name, which no
    #: other table of the Entities domain shares; a values table is served as ``<name>__values``,
    #: given as its alias since a derived name reads the part before ``__`` as a domain prefix
    #: (``naming.bare_field_name``) and would name every values table ``values``; a link or edge
    #: table is named for its domain
    #: (REQ-2281: each domain's link and edge tables are served under its domain's name).
    alias: str | None

    def row(self, role_ids: list[str]) -> dict[str, Any]:
        """The table in the shape a registered table's row takes (``fetch_tables``). Each column
        is granted to every role of ``role_ids``: who reads it is who reaches its domain, as for
        any domain-scoped column (``rights.column_served``)."""
        return {
            "id": self.id,
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": self.domain_id,
            "schema_name": self.schema_name,
            "table_name": self.table_name,
            "alias": self.alias,
            "description": self.description,
            "unique_constraints": [],
            "l1_cluster": None,
            "l2_cluster": None,
            "l3_cluster": None,
            "enable_aggregates": True,
            "enable_group_by": True,
            "view_sql": None,
            "dq_contract": None,
            "profiler_source_id": None,
            "live": {},
            "push_debounce_quiet": 0.0,
            "push_debounce_max_delay": 5.0,
            "cache_ttl": None,
            "row_materialize": False,
            "role_ttl": {},
            "replicate": None,
            "load_protected": None,
            "region": None,
            "root_fields": {},
            "withdrawn": False,
            "source_withdrawn": False,
            "off_peak_window": None,
            "off_peak_tz": None,
            "file_glob": None,
            "source_file_column": None,
            "delta": None,
            "table_format": None,
            "change_signal": None,
            "watermark_column": None,
            "probe_type": None,
            "pagination": None,
            "landing_filter": None,
            "read_wait": None,
            "query_template": None,
            "business_key": None,
            "valid_time": None,
            "recorded_time": None,
            "mv_refresh_interval": None,
            "mv_allowed_lateness": None,
            "write_grants": [],
            "columns": [
                _column(n, k, key=n == self.key, visible_to=role_ids) for n, k in self.columns
            ],
        }


def hub_table(entity_name: str, term_id: int) -> ServedTable:
    return ServedTable(
        id=hub_table_id(term_id),
        domain_id=ENTITIES_DOMAIN_ID,
        schema_name=ENTITY_SCHEMA,
        table_name=entity_name,
        columns=HUB_COLUMNS,
        key="hub_key",
        description=f"The {entity_name} hub: one row per resolved {entity_name}",
        alias=None,
    )


def values_table(entity_name: str, term_id: int) -> ServedTable:
    return ServedTable(
        id=values_table_id(term_id),
        domain_id=ENTITIES_DOMAIN_ID,
        schema_name=ENTITY_SCHEMA,
        table_name=f"{entity_name}{VALUES_SUFFIX}",
        columns=VALUE_COLUMNS,
        key=None,
        description=(
            f"The {entity_name} hub rows' values: normalized names, one identifier per kind, "
            "each attribute's survivor and the broader entities' hub rows"
        ),
        alias=f"{entity_name}{VALUES_SUFFIX}",
    )


def link_table(domain_id: str) -> ServedTable:
    return ServedTable(
        id=link_table_id(domain_id),
        domain_id=domain_id,
        schema_name=domain_id,
        table_name=LINK_TABLE,
        alias=library_table_alias(LINK_TABLE, domain_id),
        columns=LINK_COLUMNS,
        key=None,
        description=(
            f"Domain {domain_id}'s entity links: each grounded value of its source rows and the "
            "hub key its row resolves to, with a score and how it matched"
        ),
    )


def edge_table(domain_id: str) -> ServedTable:
    from provisa.entities.graph import EDGE_COLUMNS

    return ServedTable(
        id=edge_table_id(domain_id),
        domain_id=domain_id,
        schema_name=domain_id,
        table_name=EDGE_TABLE,
        alias=library_table_alias(EDGE_TABLE, domain_id),
        columns=EDGE_COLUMNS,
        key=None,
        description=(
            f"Domain {domain_id}'s entity edges: each relationship its tables state between two "
            "hub rows, typed by its confirmed term edge, with a score and its source row, and each "
            "mention its documents' texts make of a hub row, with its span and spelling"
        ),
    )


def served_edge_candidates(declarations: Iterable[dict]) -> list[ServedTable]:
    """The edge table of every domain one of ``declarations`` (``mention_edges.stating``
    rows) is in, built or not."""
    return [edge_table(d) for d in sorted({row["domain_id"] for row in declarations})]


def edge_relationship_id(type_name: str, domain_id: str, from_entity: str, to_entity: str) -> str:
    """One name may type edges between several pairs of entities (REQ-2281 rule 3), so a
    generated edge relationship is named by its type, its two entities and its domain."""
    return f"entity-edge:{type_name}:{from_entity}:{to_entity}:{domain_id}"


def edge_field_name(type_name: str, domain_id: str, to_entity: str) -> str:
    """The GraphQL (and gRPC) field a domain's edges of one type are served under on their from
    hub: the type's field qualified by the domain, as the domain's edge table is
    (``<domain>_entity_edges``, REQ-2281 amended 2026-12-01), so two domains stating one type
    between the same entities are two fields of the hub, never one name taken twice. Cypher walks
    both under the type's one name (REQ-2281 rule 3). A document entity mentions any number of
    entities (rule 13), so a MENTIONS field also names the entity it reaches."""
    from provisa.entities.graph import MENTIONS

    named = f"{type_name}_{to_entity}" if type_name == MENTIONS else type_name
    return junction_field_name(
        "column",
        "one-to-many",
        type_value=f"{domain_to_sql_name(domain_id).lower()}_{named}",
    )


def edge_build_rows(
    entities: Iterable[dict],
    declarations: Iterable[dict],
    *,
    naming_rules: list[dict],
    role_ids: list[str],
    built: Callable[[ServedTable], bool],
) -> tuple[list[dict], list[dict]]:
    """The edge tables and relationships a schema build adds (REQ-2281, amended 2026-11-30): each
    built edge table, and per domain and type it states (``mention_edges.stating``
    rows: a name and its from and to entities), a relationship from the type's from hub to its to
    hub through the domain's edge table, discriminated by ``type`` and served under the type's
    name (REQ-2281 rule 3: a term edge's alias, else its type). Cypher walks it either way under
    that one name. A reader walks an edge only by reading that domain's edge table."""
    from provisa.entities.relationships import GeneratedRelationship

    listed = list(declarations)
    hubs = {e["name"]: hub_table(e["name"], e["term_id"]) for e in entities}
    served_edges = {t.domain_id: t for t in served_edge_candidates(listed) if built(t)}
    stated: dict[str, set[tuple[str, str, str]]] = {}
    for d in listed:
        stated.setdefault(d["domain_id"], set()).add(
            (d["edge_type"], d["from_entity"], d["to_entity"])
        )
    rels: list[dict] = []
    for domain_id, table in sorted(served_edges.items()):
        for name, from_entity, to_entity in sorted(stated.get(domain_id, ())):
            source, target = hubs.get(from_entity), hubs.get(to_entity)
            if source is None or target is None or not (built(source) and built(target)):
                continue
            rel = GeneratedRelationship(
                id=edge_relationship_id(name, domain_id, from_entity, to_entity),
                source_table_id=source.id,
                source_column="hub_key",
                target_table_id=target.id,
                target_column="hub_key",
                via_table_id=table.id,
                via_source_column="from_key",
                via_target_column="to_key",
                via_type_column="type",
                via_type_value=name,
                alias=name,
                cardinality="one-to-many",
                via_label_source="column",
                graphql_alias=edge_field_name(name, domain_id, to_entity),
            )
            rels.append(
                rel.as_row(
                    target_table_name=target.table_name,
                    via_table_name=EDGE_TABLE,
                    naming_rules=naming_rules,
                )
            )
    return [t.row(role_ids) for t in served_edges.values()], rels


def served_candidates(
    entities: Iterable[dict], sources: Iterable[dict]
) -> tuple[list[ServedTable], list[ServedTable]]:
    """Every hub and values table of ``entities`` (rows with ``name`` and ``term_id``) and every
    link table of a domain one of their ``sources`` (``groundings.entity_sources`` rows) is in,
    built or not."""
    listed = list(entities)
    named = {e["name"] for e in listed}
    hubs = [
        t
        for e in listed
        for t in (hub_table(e["name"], e["term_id"]), values_table(e["name"], e["term_id"]))
    ]
    domains = sorted({c["domain_id"] for c in sources if c["entity"] in named})
    return hubs, [link_table(d) for d in domains]


#: REQ-2281 (amended 2026-12-01): the roles whose groundings relate their table to the hub. An
#: attribute is carried, not matched, so its values relate nothing; there is no surrogate role
#: (amended 2026-12-02). A keyed entity's authoritative key relates its table to the hub (amended
#: 2026-12-03, cddda6318b): each authoritative row is one hub row, linked from its key. A grounding
#: of any data type relates its table: its link rows hold its value as text (CAST AS TEXT,
#: ``build._table_observations``), and the junction join casts the column to text where its type
#: is not (sql_rewrite.join_equality, REQ-1586).
RELATED_ROLES = frozenset({"name", "identifier", KEY_ROLE})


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


# The Cypher type of a values table's relationship to its hub, pinned so it never takes the type an
# entity's source tables reach the hub under (IS_<ENTITY>): ``(x)-[:IS_PARTY]->(:Party)`` walks
# only source rows, never values rows (REQ-2281).
VALUES_RELATIONSHIP_TYPE = "VALUE_OF"


def values_relationship_row(
    entity_name: str, values: ServedTable, hub: ServedTable, naming_rules: list[dict]
) -> dict[str, Any]:
    """The relationship from an entity's values table to its hub on ``hub_key``: each values row
    belongs to one hub row. Generated as a link table's is, so a reader of both tables joins them
    as an approved relationship, served under :data:`VALUES_RELATIONSHIP_TYPE` (REQ-2281)."""
    from provisa.entities.relationships import GeneratedRelationship

    return GeneratedRelationship(
        id=values_relationship_id(entity_name),
        source_table_id=values.id,
        source_column="hub_key",
        target_table_id=hub.id,
        target_column="hub_key",
        alias=VALUES_RELATIONSHIP_TYPE,
        via_label_source=None,
    ).as_row(target_table_name=hub.table_name, via_table_name=None, naming_rules=naming_rules)


def build_rows(
    entities: Iterable[dict],
    sources: Iterable[dict],
    *,
    registered: Iterable[dict],
    naming_rules: list[dict],
    role_ids: list[str],
    built: Callable[[ServedTable], bool],
) -> tuple[list[dict], list[dict]]:
    """The table rows and relationship rows a schema build adds: each built hub and values table,
    each built link table, one relationship from each built values table to its hub on
    ``hub_key``, and one relationship from each table with a name, identifier or authoritative
    key grounding (:data:`RELATED_ROLES`) to its built hub through its domain's built link table. ``sources`` are the
    ``groundings.entity_sources`` rows; ``registered`` the build's registered relationships, which
    suppress a generated one on the same columns."""
    from provisa.entities.relationships import generated_relationships

    listed = list(entities)
    columns = list(sources)
    hubs, links = served_candidates(listed, columns)
    served_hubs = {h.table_name: h for h in hubs if built(h)}
    served_links = {t.domain_id: t for t in links if built(t)}
    held = list(registered)
    rels: list[dict] = []
    for entity in listed:
        hub = served_hubs.get(entity["name"])
        if hub is None:
            continue
        values = served_hubs.get(f"{entity['name']}{VALUES_SUFFIX}")
        if values is not None:
            rels.append(values_relationship_row(entity["name"], values, hub, naming_rules))
        grounded = {
            (c["table_id"], c["column_name"]): _Declared(
                c["table_id"], c["domain_id"], c["table_name"], c["column_name"], c["role"]
            )
            for c in columns
            if c["entity"] == entity["name"]
            and c["role"] in RELATED_ROLES
            and c["domain_id"] in served_links
        }
        for rel in generated_relationships(
            entity["name"],
            [grounded[k] for k in sorted(grounded)],
            hub_table_id=hub.id,
            link_table_id=lambda d: served_links[d].id,
            registered=held,
            owned={
                (c["table_id"], c["column_name"])
                for c in columns
                if c["entity"] == entity["name"] and c["owned"]
            },
        ):
            rels.append(
                rel.as_row(
                    target_table_name=hub.table_name,
                    via_table_name=LINK_TABLE,
                    naming_rules=naming_rules,
                )
            )
    tables = [*served_hubs.values(), *served_links.values()]
    return [t.row(role_ids) for t in tables], rels


# -- the tables each org environment serves, as the last schema build published them -------------

_SERVED: dict[tuple[str, str], tuple[ServedTable, ...]] = {}


#: REQ-2281 rule 13: the MENTIONS relationships each org environment serves (:func:`mention_keys`).
_SERVED_MENTIONS: dict[tuple[str, str], frozenset[tuple]] = {}


def mention_keys(declarations: Iterable[dict]) -> frozenset[tuple]:
    """What the mentions among ``declarations`` (``mention_edges.stating`` rows) are served by:
    each document text and the two entities its edges relate."""
    return frozenset(
        (d["table_id"], d["source_column"], d["from_entity"], d["to_entity"])
        for d in declarations
        if d["origin"] == "mention"
    )


def publish(
    org_id: str, env: str, tables: Iterable[ServedTable], declarations: Iterable[dict]
) -> None:
    """Record the hubs and link tables ``org_id``'s environment ``env`` serves: what the replica
    routes address to the store (``replica_routing.replica_routes``), and the mentions among the
    ``declarations`` its edges are served by."""
    _SERVED[(org_id, env)] = tuple(tables)
    _SERVED_MENTIONS[(org_id, env)] = mention_keys(declarations)


def served_mentions(org_id: str, env: str) -> frozenset[tuple]:
    """The mentions ``org_id``'s environment ``env`` serves (none before its first build)."""
    return _SERVED_MENTIONS.get((org_id, env), frozenset())


def served(org_id: str, env: str) -> tuple[ServedTable, ...]:
    """The hubs and link tables ``org_id``'s environment ``env`` serves (none before its first
    build)."""
    return _SERVED.get((org_id, env), ())


def entity_routes(
    engine: Any, backend: Any, state: Any, *, read_catalog: str | None
) -> dict[Any, Any]:
    """The replica routes of the hubs and link tables the bound org environment serves: each read
    of a served table's registered name is addressed to the store table the refresh writes."""
    from provisa.core.request_context import active_env, require_current_org
    from provisa.federation.replica_address import ReplicaRoute, engine_table_keys

    catalog = state.source_catalogs[DERIVED_SOURCE_ID]
    routes: dict[Any, Any] = {}
    for table in served(require_current_org(), active_env()):
        address = backend.replica_address(
            state,
            source_id=DERIVED_SOURCE_ID,
            schema_name=table.schema_name,
            table_name=table.table_name,
        )
        route = ReplicaRoute(
            source_id=DERIVED_SOURCE_ID,
            table_name=table.table_name,
            target=(read_catalog, address.schema, address.table),
        )
        for key in engine_table_keys(engine, catalog, table.schema_name, table.table_name):
            routes[key] = route
    return routes
