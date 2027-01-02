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
materialized views, and each entity's golden record as a plain one.

Each entity's hub and values table is a view of the Entities domain; each source domain's link
table and entity edge table is a view of that domain. Each is a registered table of the derived
source (``registered_tables``) under the schema :data:`VIEW_SCHEMA`, registered and removed as a
set by :mod:`provisa.entities.views`, listed on the Tables page and in the SQL explorer like any
table, governed by ordinary domain and table rights, and built, refreshed, scheduled, signalled and
reported by the materialized view machinery, whose build of it is the entity build
(:mod:`provisa.entities.views`). Its build's stored table is the derived source's replica address
of its registration (``views.stored_target``), where the entity build writes it
(:mod:`provisa.entities.runner`) on every engine.

THE GOLDEN RECORD IS SERVED (amended 2026-12-25): beside its hub and values table each entity has
a plain view, ``<entity>__golden``, the pivot of the values table (:mod:`provisa.entities.golden`).
It is no build: a read of it is a read of the hub and the values table, governed as they are.

Each is registered under a stored name unique in the environment (``entity_<kind>__<slug>``) and
served under its model name, its alias: the entity's name for a hub, ``<entity>__values`` for a
values table, ``<entity>__golden`` for a golden record, ``<domain>_entity_links`` and ``<domain>_entity_edges`` for a domain's link and
edge tables.

TWO DOMAINS' KEY MAP (amended 2026-12-20, CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS): two domains
grounding one entity have a plain view, ``<domain>__<domain>__entity_pairs``, of their two link tables
joined on ``hub_key``: the junction their grounded tables relate to each other through. It holds
keys and no resolved value, stores nothing, and a read of it is a read of the two link tables,
governed as they are. It is a table of the first of the two domains by name, served to the readers
of both link tables and to no one else (``views._pair_readers``): a table none of whose columns a
reader is served is not described to them, so a reader of one domain is not told of the other. Nor
is it one of the Entities domain, which its readers need hold no right in.

The relationships an entity's groundings generate are added to each schema build, between the
grounded tables and the hubs, through each domain's link table as the junction
(:mod:`provisa.entities.relationships`), and each entity's values table relates to its hub on
``hub_key``, by the ids the registered views hold in that build. The same groundings relate each
source table to the entity's golden record, and to each materialized view a domain adopted its
golden records as (:func:`golden_relationships`), and to the entity's source tables in every other
domain (:func:`cross_domain_relationships`).
"""

# Requirements: REQ-2281, REQ-1375

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from itertools import combinations
from typing import TYPE_CHECKING, Any

from provisa.compiler.naming import domain_to_sql_name, junction_field_name, library_table_alias
from provisa.compiler.stated_edges import STATED_BY
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import HUB_COLUMNS, LINK_COLUMNS, VALUE_COLUMNS
from provisa.entities.model import ENTITIES_DOMAIN_ID, KEY_ROLE

if TYPE_CHECKING:
    from provisa.entities.relationships import GeneratedRelationship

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
GOLDEN = "golden"
PAIRS = "pairs"
#: Every kind, each after the kinds a view of it reads.
KINDS = (HUB, VALUES, LINKS, EDGES, GOLDEN, PAIRS)
#: The kinds whose view is a plain one: nothing builds or stores its rows.
_PLAIN = frozenset({GOLDEN, PAIRS})
#: The model name of each domain's link table (``<domain>_entity_links``), and what a generated
#: relationship's junction is named by.
LINK_TABLE = "entity_links"
#: The model name of each domain's entity edge table (REQ-2281, amended 2026-11-30).
EDGE_TABLE = "entity_edges"
#: The suffix of each entity's values table's model name (``<entity>__values``).
VALUES_SUFFIX = "__values"
#: The suffix of each entity's golden record's model name (``<entity>__golden``).
GOLDEN_SUFFIX = "__golden"
#: What a key map is named by (``<domain>__<domain>__entity_pairs``), and what a client knows it by
#: as a junction.
PAIR_TABLE = "entity_pairs"
#: A key map's columns: which entity and which two grounded columns its row links
#: (``relationships.pair_value``), the hub key both links hold, and the two values.
PAIR_COLUMNS: tuple[tuple[str, str], ...] = (
    ("pair", "TEXT"),
    ("hub_key", "TEXT"),
    ("first_value", "TEXT"),
    ("second_value", "TEXT"),
)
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
#: REQ-2375: the name of each domain's held table: the hub rows holding a row of its that gather too
#: much to merge, held for a steward, in the store, never served; Context Health reads it.
HELD_TABLE = "entity_held"
#: REQ-2281 (amended 2026-12-03): the name of each domain's column alias table: the aliases its
#: alias columns hold, each with the names it maps to, in the store, never served; Context Health
#: and the text scanner's vocabulary read it.
ALIASES_TABLE = "entity_column_aliases"
#: REQ-2281 rule 13: the name of each domain's scanned mentions table: each entity mention of its
#: scanned texts with its span, spelling and score, in the store, never served; the MENTIONS edges
#: are read from it.
MENTIONS_TABLE = "entity_mentions"
#: REQ-2394: what each entity's hub keys and row keys tables are named for, beside its name
#: (``<entity>__hub_keys``, ``<entity>__row_keys``, ``runner``): what each key is held against, in
#: the store, never served.
HUB_KEYS_PART = "hub_keys"
ROW_KEYS_PART = "row_keys"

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
    description and the model name it is served under (its alias): the entity's name for a hub,
    which no other table of the Entities domain shares; ``<name>__values`` for a values table,
    given whole since a derived name reads the part before ``__`` as a domain prefix
    (``naming.bare_field_name``); a link or edge table named for its domain (REQ-2281: each
    domain's link and edge tables are served under its domain's name)."""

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
    def stored(self) -> bool:
        """Whether its rows are the entity build's, in a stored table: every kind's but a golden
        record's, a plain view of the hub and the values table, and a key map's, one of two link
        tables."""
        return self.kind not in _PLAIN

    @property
    def mv_id(self) -> str:
        """The id its build is registered under in the view registry (``app_rebuild``)."""
        from provisa.core.view_builds import view_build_id

        return view_build_id(VIEW_SCHEMA, self.table_name)


def hub_table(entity_name: str) -> ServedTable:
    return ServedTable(
        kind=HUB,
        key=entity_name,
        domain_id=ENTITIES_DOMAIN_ID,
        table_name=stored_name(HUB, entity_name),
        alias=entity_name,
        columns=HUB_COLUMNS,
        primary="hub_key",
        description=f"The {entity_name} hub: one row per resolved {entity_name}",
    )


def values_table(entity_name: str) -> ServedTable:
    return ServedTable(
        kind=VALUES,
        key=entity_name,
        domain_id=ENTITIES_DOMAIN_ID,
        table_name=stored_name(VALUES, entity_name),
        alias=f"{entity_name}{VALUES_SUFFIX}",
        columns=VALUE_COLUMNS,
        primary=None,
        description=(
            f"The {entity_name} hub rows' values: normalized names, one identifier per kind, "
            "each attribute's survivor, the source tables matched and the broader entities' hub rows"
        ),
    )


def golden_table(entity_name: str, columns: tuple[tuple[str, str], ...] = ()) -> ServedTable:
    """REQ-2281 (amended 2026-12-25): the golden record of ``entity_name``. ``columns`` are the
    entity's (``golden.column_names``), which its name does not tell: none for a view named by its
    registration (:func:`view_of`), whose columns are the registration's."""
    return ServedTable(
        kind=GOLDEN,
        key=entity_name,
        domain_id=ENTITIES_DOMAIN_ID,
        table_name=stored_name(GOLDEN, entity_name),
        alias=f"{entity_name}{GOLDEN_SUFFIX}",
        columns=columns,
        primary="hub_key",
        description=(
            f"The {entity_name} golden record: one row per {entity_name} in service, with its "
            "display name, its aliases, the source tables it was matched from and one column per "
            "identifier kind and attribute"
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
            "hub key its row resolves to, with a score and how it matched"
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
            "hub rows, typed by that relationship, with a score and its source row, and each "
            "mention its documents' texts make of a hub row, with its span and spelling"
        ),
    )


def pair_alias(first: str, second: str) -> str:
    """The model name of the key map of domains ``first`` and ``second``, in either order."""
    named = (domain_to_sql_name(d).lower() for d in sorted((first, second)))
    return "__".join((*named, PAIR_TABLE))


def _pairs_named(alias: str, domain_id: str) -> ServedTable:
    return ServedTable(
        kind=PAIRS,
        key=alias,
        domain_id=domain_id,
        table_name=stored_name(PAIRS, alias),
        alias=alias,
        columns=PAIR_COLUMNS,
        primary=None,
        description=(
            "Two domains' entity links on one hub key: which values of their grounded columns "
            "name the same record"
        ),
    )


def pair_table(first: str, second: str) -> ServedTable:
    """REQ-2281 (amended 2026-12-20): the key map of domains ``first`` and ``second``, in either
    order: a table of the first of them by name."""
    return _pairs_named(pair_alias(first, second), min(first, second))


def domain_pairs(sources: Iterable[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """Each two domains that ground one entity by a column its rows are linked by
    (:data:`RELATED_ROLES`), of the ``groundings.entity_sources`` rows ``sources``, each pair once
    and in order."""
    domains: dict[str, set[str]] = {}
    for s in sources:
        if s["role"] in RELATED_ROLES:
            domains.setdefault(s["entity"], set()).add(s["domain_id"])
    return sorted({pair for held in domains.values() for pair in combinations(sorted(held), 2)})


_MAKERS = {
    HUB: hub_table,
    VALUES: values_table,
    LINKS: link_table,
    EDGES: edge_table,
    GOLDEN: golden_table,
}


def entity_view(kind: str, key: str) -> ServedTable:
    """The ``kind`` view of ``key``, of any kind but a key map, which two domains name
    (:func:`pair_table`)."""
    return _MAKERS[kind](key)


def technical_columns(names: Iterable[str]) -> Any:
    """REQ-2281 (amended 2026-12-21, ENTITY MACHINERY IS TECHNICAL): the tags the entity build
    supplies for a view of columns ``names``: technical on each, so none reaches or seeds a term.
    The view itself keeps no tag: its entity's Class term labels the hub."""
    from provisa.core.ontology_exclusion import EXCLUDING_TAG
    from provisa.core.registration_tags import SuppliedTags

    return SuppliedTags(columns={name: (EXCLUDING_TAG,) for name in names})


def supplied_tags(table: Any, manifest: Any) -> Any:  # a Table being registered; no code: None
    """The derived source's ``supplied_tags`` hook (REQ-1375, SOURCE-SUPPLIED TAGS): an entity
    view's (:func:`technical_columns`), applied at its first registration before its columns'
    glossary refs, so they derive no term from the moment they are registered. Any other table of
    the derived source (a person's view) is supplied none."""
    from provisa.core.registration_tags import SuppliedTags

    view = view_of(
        {
            "source_id": table.source_id,
            "schema_name": table.schema_name,
            "table_name": table.table_name,
            "domain_id": table.domain_id,
            "alias": table.alias,
        }
    )
    return SuppliedTags() if view is None else technical_columns(c.name for c in table.columns)


def is_entity_view(row: Mapping[str, Any]) -> bool:
    """Whether the registered table ``row`` is an entity view."""
    return row.get("source_id") == DERIVED_SOURCE_ID and row.get("schema_name") == VIEW_SCHEMA


#: What the alias of an entity's view adds to the entity's name; nothing for its hub.
_SUFFIXES = {VALUES: VALUES_SUFFIX, GOLDEN: GOLDEN_SUFFIX}


def view_of(row: Mapping[str, Any]) -> ServedTable | None:
    """The entity view the registered table ``row`` is, None for any other table. Its kind is its
    stored name's prefix; its key its domain (a link or edge table) or its alias (a hub, values
    table, golden record or key map)."""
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
            key = alias.removesuffix(_SUFFIXES.get(kind, ""))
        view = _pairs_named(key, row["domain_id"]) if kind == PAIRS else entity_view(kind, key)
        return view if view.table_name == name else None
    return None


def stored_view_of(row: Mapping[str, Any]) -> ServedTable | None:
    """The entity view the registered table ``row`` is whose rows the entity build stores; None
    for any other table, a golden record (a plain view, read as any person's is) among them."""
    view = view_of(row)
    return view if view is not None and view.stored else None


#: The name a generated relationship's junction is known to a client by, per junction kind.
_JUNCTION_NAMES = {LINKS: LINK_TABLE, EDGES: EDGE_TABLE, PAIRS: PAIR_TABLE}


def junction_name(schema_name: str, registered_name: str) -> str:
    """The name a client knows a relationship's junction by (REQ-1586, REQ-2281): a domain's link
    or edge view, or two domains' key map, by its kind's model name (``entity_links``,
    ``entity_edges``, ``entity_pairs``), the same for every domain, never the stored name it is registered under; any other junction by its registered
    name. The Entities page tells an entity edge from any other relationship by it
    (provisa-ui/src/api/entityInstances.ts)."""
    if schema_name == VIEW_SCHEMA:
        for kind, name in _JUNCTION_NAMES.items():
            if registered_name.startswith(f"entity_{kind}__"):
                return name
    return registered_name


def served_ids(tables: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """The id of each entity view among the build's ``tables``, by (kind, key)."""
    out: dict[tuple[str, str], int] = {}
    for row in tables:
        view = view_of(row)
        if view is not None:
            out[(view.kind, view.key)] = int(row["id"])
    return out


def edge_relationship_id(type_name: str, domain_id: str, from_entity: str, to_entity: str) -> str:
    """One name may type edges between several pairs of entities (REQ-2281 rule 3), so a
    generated edge relationship is named by its type, its two entities and its domain."""
    return f"entity-edge:{type_name}:{from_entity}:{to_entity}:{domain_id}"


def edge_field_name(
    type_name: str, domain_id: str, to_entity: str, *, several: bool = False
) -> str:
    """The GraphQL (and gRPC) field a domain's edges of one type are served under on their from
    hub: the type's field qualified by the domain, as the domain's edge table is
    (``<domain>_entity_edges``, REQ-2281 amended 2026-12-01), so two domains stating one type
    between the same entities are two fields of the hub, never one name taken twice. Cypher walks
    both under the type's one name (REQ-2281 rule 3). A document entity mentions any number of
    entities (rule 13), so a MENTIONS field also names the entity it reaches, as does the field of a
    type reaching ``several`` entities from one hub (a relationship whose end resolves to an entity
    and to the broader one it is a kind of)."""
    from provisa.entities.graph import MENTIONS

    named = f"{type_name}_{to_entity}" if several or type_name == MENTIONS else type_name
    return junction_field_name(
        "column",
        "one-to-many",
        type_value=f"{domain_to_sql_name(domain_id).lower()}_{named}",
    )


def edge_relationships(
    entities: Iterable[dict],
    declarations: Iterable[dict],
    *,
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
) -> list[dict]:
    """The relationships each domain's edge table yields (REQ-2281, amended 2026-11-30): per
    domain and type it states (``mention_edges.stating`` rows: a name and its from and to
    entities), a relationship from the type's from hub to its to hub through the domain's edge
    table, discriminated by ``type`` and served under the type's name (REQ-2281 rule 3: its table
    relationship's). Cypher walks it either way under that one name. A reader walks
    an edge only by reading that domain's edge table. ``ids`` are the registered views' ids
    (:func:`served_ids`); a view not registered yields nothing."""
    from provisa.entities.relationships import GeneratedRelationship

    listed = list(declarations)
    named = {e["name"] for e in entities}
    stated: dict[str, set[tuple[str, str, str]]] = {}
    # What states each domain's edges of one type between two entities: each declaration's table
    # and stating columns, which a role reads the edges by (``stated_edges.states_to``).
    sources: dict[tuple[str, str, str, str], dict[tuple, dict]] = {}
    for d in listed:
        key = (d["edge_type"], d["from_entity"], d["to_entity"])
        stated.setdefault(d["domain_id"], set()).add(key)
        source = {"table_id": d["table_id"], "stated_columns": list(d["stated_columns"])}
        sources.setdefault((d["domain_id"], *key), {})[
            (d["table_id"], tuple(d["stated_columns"]))
        ] = source
    rels: list[dict] = []
    for domain_id in sorted(stated):
        edge_id = ids.get((EDGES, domain_id))
        if edge_id is None:
            continue
        reached = Counter((name, from_entity) for name, from_entity, _ in stated[domain_id])
        for name, from_entity, to_entity in sorted(stated[domain_id]):
            if from_entity not in named or to_entity not in named:
                continue
            source, target = ids.get((HUB, from_entity)), ids.get((HUB, to_entity))
            if source is None or target is None:
                continue
            rel = GeneratedRelationship(
                id=edge_relationship_id(name, domain_id, from_entity, to_entity),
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
                graphql_alias=edge_field_name(
                    name, domain_id, to_entity, several=reached[(name, from_entity)] > 1
                ),
            )
            row = rel.as_row(
                target_table_name=to_entity,
                via_table_name=EDGE_TABLE,
                naming_rules=naming_rules,
            )
            # A role walks these edges only where it reads what states one of them.
            row[STATED_BY] = list(sources[(domain_id, name, from_entity, to_entity)].values())
            rels.append(row)
    return rels


#: REQ-2281 rule 13 (amended 2026-12-26): the Cypher type a hub reaches the rows naming it under,
#: apart from MENTIONS, as a source table's is (:func:`source_relationship_type`).
MENTIONED_IN = "MENTIONED_IN"


def mention_relationships(
    mentions: Iterable[Mapping[str, Any]],
    sources: Iterable[Mapping[str, Any]],
    *,
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
    tables: Mapping[int, Mapping[str, Any]],
    adopted: Iterable["GoldenView"] = (),
) -> list[dict]:
    """REQ-2281 rule 13 (amended 2026-12-26): the relationships of each table whose text was
    scanned to the hub of each entity its texts name, and of the hub back to it (THE HUB REACHES
    ITS SOURCES), through the domain's link table on the text itself. The row need not be an
    entity's. ``mentions`` are ``mention_edges.text_mentions`` rows, ``sources`` the
    ``groundings.entity_sources`` rows.

    A text names any number of entities and an entity is named in any number of texts, so both
    ways are to-many. A column grounded to the entity it names is related to it already, through
    link rows of the same source, and yields none here.

    Each view a domain ``adopted`` the entity's golden records as is related as the hub is, by the
    hub key its rows hold, so a domain reaches what its texts name within its own tables."""
    from provisa.entities.graph import MENTIONS
    from provisa.entities.relationships import GeneratedRelationship, table_part

    grounded = {
        (s["table_id"], s["column_name"], s["entity"])
        for s in sources
        if s["role"] in RELATED_ROLES
    }
    listed = [
        m
        for m in mentions
        if (m["table_id"], m["column_name"], m["entity"]) not in grounded
        and m["table_id"] in tables
        and (HUB, m["entity"]) in ids
        and (LINKS, m["domain_id"]) in ids
    ]
    # A table naming an entity in several of its columns has a field for each.
    columns = Counter((m["table_id"], m["entity"]) for m in listed)

    def field(m: Mapping[str, Any], *words: str) -> str:
        if columns[(m["table_id"], m["entity"])] > 1:
            words = (*words, m["column_name"])
        return junction_field_name("column", "one-to-many", type_value="_".join(words))

    # Two tables of one name in one domain would take one field of the hub back to them: one
    # served under an alias is named for that too (two tables of a domain share no served name).
    named_alike: dict[tuple[str, str, str], set[int]] = {}
    for m in listed:
        alike = (m["entity"], m["domain_id"], m["table_name"])
        named_alike.setdefault(alike, set()).add(m["table_id"])

    def table_words(m: Mapping[str, Any]) -> tuple[str, ...]:
        alias = tables[m["table_id"]]["alias"]
        alike = named_alike[(m["entity"], m["domain_id"], m["table_name"])]
        return (m["table_name"], alias) if len(alike) > 1 and alias else (m["table_name"],)

    # Each entity's records: what its relationships' ids begin with, the table that holds them,
    # its name, and the words a field reaching it is named for.
    records: dict[str, list[tuple[str, str, int, str, str]]] = {
        e: [("entity-mention", e, ids[(HUB, e)], e, e)] for _, e in columns
    }
    for view in adopted:
        if view.entity in records:
            key = f"{view.entity}:{view.domain_id}.{view.table_name}"
            words = golden_words(view, records)
            records[view.entity].append(
                ("entity-golden-mention", key, view.table_id, view.name, words)
            )

    rels: list[dict] = []
    for m, (kind, key, record_id, record_name, words) in (
        (m, record) for m in listed for record in records[m["entity"]]
    ):
        table = table_part(m["domain_id"], m["table_name"], m["table_id"])
        named = f"{key}:{table}:{m['column_name']}"
        forward = GeneratedRelationship(
            id=f"{kind}:{named}",
            source_table_id=m["table_id"],
            source_column=m["column_name"],
            target_table_id=record_id,
            target_column="hub_key",
            via_table_id=ids[(LINKS, m["domain_id"])],
            via_source_column="raw_value",
            via_target_column="hub_key",
            via_type_column="source_ref",
            via_type_value=m["source_ref"],
            alias=MENTIONS,
            cardinality="one-to-many",
            graphql_alias=field(m, "mentions", words),
        )
        back = forward.reverse(
            id=f"{kind}ed-in:{named}",
            alias=MENTIONED_IN,
            graphql_alias=field(
                m, "mentioned_in", domain_to_sql_name(m["domain_id"]).lower(), *table_words(m)
            ),
        )
        for rel, target in ((forward, record_name), (back, m["table_name"])):
            rels.append(
                rel.as_row(
                    target_table_name=target, via_table_name=LINK_TABLE, naming_rules=naming_rules
                )
            )
    return rels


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
    entity_name: str, values_id: int, hub_id: int, naming_rules: list[dict]
) -> dict[str, Any]:
    """The relationship from an entity's values table to its hub on ``hub_key``: each values row
    belongs to one hub row. Generated as a link table's is, so a reader of both tables joins them
    as an approved relationship, served under :data:`VALUES_RELATIONSHIP_TYPE` (REQ-2281)."""
    from provisa.entities.relationships import GeneratedRelationship

    return GeneratedRelationship(
        id=values_relationship_id(entity_name),
        source_table_id=values_id,
        source_column="hub_key",
        target_table_id=hub_id,
        target_column="hub_key",
        alias=VALUES_RELATIONSHIP_TYPE,
        via_label_source=None,
    ).as_row(target_table_name=entity_name, via_table_name=None, naming_rules=naming_rules)


def source_field_names(
    forward: Iterable[tuple[str, Mapping[str, Any]]], naming_rules: list[dict], prefix: str = ""
) -> list[str]:
    """The fields one hub reaches its source tables under (REQ-2281, amended 2026-12-20: THE HUB
    REACHES ITS SOURCES), one per ``(domain_id, table)`` pair, ``table`` the source table's row
    as the build holds it: each named for its table as a registered one-to-many relationship to
    it is (its GraphQL field, plural, in the convention in force:
    ``relationship.store_effective_names``). Two source tables of one name in different
    domains would take one field of the hub, so each of those is named for its domain and table
    (``crm_customers``). ``prefix`` begins each name."""
    from provisa.compiler.naming import active_gql_convention
    from provisa.compiler.schema_gen import table_convention
    from provisa.core.relationship_names import derive_graphql_alias, target_field_name

    convention = active_gql_convention()

    def field(table_field: str) -> str:
        named = derive_graphql_alias(f"{prefix}{table_field}", "one-to-many", convention)
        # A one-to-many relationship reaching a table is always named (derive_graphql_alias
        # returns None only for one reaching no table).
        assert named is not None, table_field
        return named

    pairs = list(forward)
    table_fields = [
        target_field_name(
            t["table_name"],
            t.get("alias"),
            naming_rules,
            table_convention(t),
            schema_name=t["schema_name"],
        )
        for _, t in pairs
    ]
    plain = [field(f) for f in table_fields]
    return [
        field(f"{domain_to_sql_name(domain_id).lower()}_{table_field}")
        if plain.count(name) > 1
        else name
        for (domain_id, _), table_field, name in zip(pairs, table_fields, plain, strict=True)
    ]


def source_relationship_type(table_name: str) -> str:
    """The Cypher type a hub reaches its source table ``table_name`` under (REQ-2281, amended
    2026-12-20): a one-to-many relationship's derived type, ``HAS_`` and the table's name singular
    (``customers`` is ``HAS_CUSTOMER``), apart from the ``IS_<ENTITY>`` type its rows reach the hub
    under, so neither walk returns the other's edges."""
    from provisa.core.relationship_names import derive_cypher_alias

    return derive_cypher_alias(table_name, "one-to-many")


@dataclass(frozen=True)
class GoldenView:
    """REQ-2281 (amended 2026-12-25): a view holding ``entity``'s golden records, by its
    registration: the one served in the Entities domain, or one a domain adopted them as."""

    entity: str
    table_id: int
    domain_id: str
    table_name: str
    #: The name it is served under.
    name: str


def _words(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def golden_words(view: GoldenView, entities: Iterable[str]) -> str:
    """What the relationships of ``view`` are named for: its name. An adopted view named as a hub
    or a served golden record is (``company_golden`` beside ``company__golden``) is named for its
    domain too, so no two relationships of one source table share a type or a field."""
    words = _words(view.name)
    if view.domain_id == ENTITIES_DOMAIN_ID:
        return words
    served = {_words(f"{e}{suffix}") for e in entities for suffix in ("", GOLDEN_SUFFIX)}
    return f"{_words(view.domain_id)}_{words}" if words in served else words


def golden_relationship_id(view: GoldenView, *source: str) -> str:
    """The id of the relationship reaching ``view`` from the source table ``source``
    (``relationships.table_part``), or from the hub where none is given."""
    return ":".join(("entity-golden", view.entity, view.table_name, *source))


def golden_source_relationship_id(view: GoldenView, *source: str) -> str:
    """The id of :func:`golden_relationship_id`'s reverse."""
    return ":".join(("entity-golden-source", view.entity, view.table_name, *source))


def golden_relationships(
    view: GoldenView,
    forward: "Iterable[GeneratedRelationship]",
    *,
    words: str,
    hub_id: int,
    domain_of: Mapping[int, str],
    registered: Iterable[dict],
    naming_rules: list[dict],
    tables: Mapping[int, Mapping[str, Any]],
) -> list[dict]:
    """REQ-2281 (amended 2026-12-25, THE GOLDEN RECORD IS SERVED, ADOPTING RELATES THE VIEW): the
    relationships of ``view``, each named for it (``words``, :func:`golden_words`): from each
    source table of the entity through the link table its relationship to the hub (``forward``)
    goes through, from the hub on ``hub_key``, and the reverse of each. One a ``registered``
    relationship already makes is left out."""
    from provisa.compiler.naming import (
        active_gql_convention,
        entity_relationship_type,
        golden_record_relationship_type,
    )
    from provisa.core.relationship_names import derive_graphql_alias
    from provisa.entities.relationships import GeneratedRelationship, joins, table_part

    def part(table_id: int) -> str:
        return table_part(domain_of[table_id], tables[table_id]["table_name"], table_id)

    held = list(registered)
    label = words.upper()
    out: list[dict] = []
    if not any(joins(r, hub_id, "hub_key", view.table_id, "hub_key") for r in held):
        # Named whole: a derived field reads the part of a name before ``__`` as a prefix.
        field = derive_graphql_alias(words, "one-to-one", active_gql_convention())
        to_view = GeneratedRelationship(
            id=golden_relationship_id(view),
            source_table_id=hub_id,
            source_column="hub_key",
            target_table_id=view.table_id,
            target_column="hub_key",
            alias=golden_record_relationship_type(words),
            cardinality="one-to-one",
            via_label_source=None,
            graphql_alias=field,
        )
        # Named for its own type, never for the hub: an identifier kind named as its entity (an
        # LEI entity's ``lei``) is a column of the view, which a field named for the hub would hide.
        to_hub = replace(
            to_view,
            id=golden_source_relationship_id(view),
            source_table_id=view.table_id,
            target_table_id=hub_id,
            alias=f"{label}_OF",
            graphql_alias=derive_graphql_alias(
                f"{words}_of", "one-to-one", active_gql_convention()
            ),
        )
        for rel, target in ((to_view, view.name), (to_hub, view.entity)):
            out.append(
                rel.as_row(target_table_name=target, via_table_name=None, naming_rules=naming_rules)
            )
    related = [
        replace(
            rel,
            id=golden_relationship_id(view, part(rel.source_table_id)),
            target_table_id=view.table_id,
            alias=entity_relationship_type(words),
        )
        for rel in forward
        if rel.source_table_id in tables
        and not any(
            joins(r, rel.source_table_id, rel.source_column, view.table_id, "hub_key") for r in held
        )
    ]
    fields = source_field_names(
        [(domain_of[r.source_table_id], tables[r.source_table_id]) for r in related], naming_rules
    )
    for rel, field in zip(related, fields, strict=True):
        table_name = tables[rel.source_table_id]["table_name"]
        back = rel.reverse(
            id=golden_source_relationship_id(view, part(rel.source_table_id)),
            # Its own type, so a walk from the hub to its sources returns no golden record's.
            alias=f"{label}_{source_relationship_type(table_name)}",
            graphql_alias=field,
        )
        for each, target in ((rel, view.name), (back, table_name)):
            out.append(
                each.as_row(
                    target_table_name=target, via_table_name=LINK_TABLE, naming_rules=naming_rules
                )
            )
    return out


def cross_domain_relationships(
    entity_name: str,
    forward: "Iterable[GeneratedRelationship]",
    *,
    domain_of: Mapping[int, str],
    registered: Iterable[dict],
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
    tables: Mapping[int, Mapping[str, Any]],
) -> list[dict]:
    """REQ-2281 (amended 2026-12-20, CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS): from each source
    table of ``entity_name`` (``forward``: its relationship to the hub) to each source table of
    another domain, through the two domains' key map. Each is named for the entity and the target
    table (``party_accounts``, ``PARTY_HAS_ACCOUNT``), and for the target's domain where two
    domains hold a table of that name. Two tables a ``registered`` relationship already joins on
    the same columns are given none."""
    from provisa.compiler.naming import entity_relationship_type
    from provisa.entities.relationships import cross_domain, joins, table_part

    held = list(registered)
    listed = list(forward)
    label = entity_relationship_type(entity_name).removeprefix("IS_")
    out: list[dict] = []
    for source in listed:
        domain = domain_of[source.source_table_id]
        reached = [
            target
            for target in listed
            if domain_of[target.source_table_id] != domain
            and (PAIRS, pair_alias(domain, domain_of[target.source_table_id])) in ids
            and not any(
                joins(
                    r,
                    source.source_table_id,
                    source.source_column,
                    target.source_table_id,
                    target.source_column,
                )
                for r in held
            )
        ]
        fields = source_field_names(
            [(domain_of[t.source_table_id], tables[t.source_table_id]) for t in reached],
            naming_rules,
            prefix=f"{_words(entity_name)}_",
        )
        for target, field in zip(reached, fields, strict=True):
            other = domain_of[target.source_table_id]
            table_name = tables[target.source_table_id]["table_name"]
            here = table_part(
                domain, tables[source.source_table_id]["table_name"], source.source_table_id
            )
            there = table_part(other, table_name, target.source_table_id)
            out.append(
                cross_domain(
                    entity_name,
                    source,
                    target,
                    id=f"entity-cross:{entity_name}:{here}:{there}",
                    alias=f"{label}_{source_relationship_type(table_name)}",
                    graphql_alias=field,
                    pair_table_id=ids[(PAIRS, pair_alias(domain, other))],
                    forward=domain < other,
                ).as_row(
                    target_table_name=table_name,
                    via_table_name=PAIR_TABLE,
                    naming_rules=naming_rules,
                )
            )
    return out


#: The Cypher type of the relationship between two domains' link tables.
LINKS_RELATIONSHIP_TYPE = "SAME_ENTITY_AS"


def link_relationships(
    sources: Iterable[Mapping[str, Any]],
    *,
    registered: Iterable[dict],
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
) -> list[dict]:
    """The relationship between the link tables of each two domains with a key map, on ``hub_key``:
    the join the key map reads them by, which a reader's query is held to as any join is (V002)."""
    from provisa.compiler.naming import active_gql_convention
    from provisa.core.relationship_names import derive_graphql_alias
    from provisa.entities.relationships import GeneratedRelationship, joins

    held = list(registered)
    out: list[dict] = []
    for first, second in domain_pairs(sources):
        if (PAIRS, pair_alias(first, second)) not in ids:
            continue
        here, there = ids[(LINKS, first)], ids[(LINKS, second)]
        if any(joins(r, here, "hub_key", there, "hub_key") for r in held):
            continue
        name = link_table(second).alias
        out.append(
            GeneratedRelationship(
                id=f"entity-links:{first}:{second}",
                source_table_id=here,
                source_column="hub_key",
                target_table_id=there,
                target_column="hub_key",
                alias=LINKS_RELATIONSHIP_TYPE,
                cardinality="one-to-many",
                via_label_source=None,
                graphql_alias=derive_graphql_alias(name, "one-to-many", active_gql_convention()),
                describes_ends=False,
            ).as_row(target_table_name=name, via_table_name=None, naming_rules=naming_rules)
        )
    return out


def relationships(
    entities: Iterable[dict],
    sources: Iterable[dict],
    *,
    registered: Iterable[dict],
    naming_rules: list[dict],
    ids: Mapping[tuple[str, str], int],
    tables: Mapping[int, Mapping[str, Any]],
    adopted: Iterable[GoldenView] = (),
) -> list[dict]:
    """The relationship rows a schema build adds: one from each registered values table to its
    hub on ``hub_key``, and one from each table with a name, identifier or authoritative key
    grounding (:data:`RELATED_ROLES`) to its registered hub through its domain's registered link
    table, with its reverse from the hub to the table (amended 2026-12-20). ``sources`` are the
    ``groundings.entity_sources`` rows; ``registered`` the build's registered relationships, which
    suppress a generated one on the same columns; ``ids`` the registered views' ids
    (:func:`served_ids`); ``tables`` the build's tables by id, which name each reverse;
    ``adopted`` the materialized views domains adopted the entities' golden records as, each
    related as the served golden record is (:func:`golden_relationships`). The source tables of
    two domains are related to each other (:func:`cross_domain_relationships`)."""
    from provisa.entities.relationships import (
        generated_relationships,
        source_relationship_id,
        table_part,
    )

    columns = list(sources)
    held = list(registered)
    listed = list(entities)
    names = [e["name"] for e in listed]
    goldens = [
        *(
            GoldenView(n, ids[(GOLDEN, n)], v.domain_id, v.table_name, v.alias)
            for n in names
            if (GOLDEN, n) in ids
            for v in (golden_table(n),)
        ),
        *adopted,
    ]
    rels: list[dict] = []
    for entity in listed:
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
            if c["entity"] == name and c["role"] in RELATED_ROLES and (LINKS, c["domain_id"]) in ids
        }
        forward = generated_relationships(
            name,
            [grounded[k] for k in sorted(grounded)],
            hub_table_id=hub_id,
            link_table_id=lambda d: ids[(LINKS, d)],
            registered=held,
            owned={
                (c["table_id"], c["column_name"])
                for c in columns
                if c["entity"] == name and c["owned"]
            },
        )
        for rel in forward:
            rels.append(
                rel.as_row(
                    target_table_name=name,
                    via_table_name=LINK_TABLE,
                    naming_rules=naming_rules,
                )
            )
        # THE HUB REACHES ITS SOURCES (amended 2026-12-20): each forward relationship's reverse,
        # for a source table the build serves; one it does not serve (withdrawn, or outside the
        # build's schema filter) is reached by no field, as its forward relationship reaches none.
        reached = [rel for rel in forward if rel.source_table_id in tables]
        domain_of = {k[0]: g.domain_id for k, g in grounded.items()}
        fields = source_field_names(
            [(domain_of[r.source_table_id], tables[r.source_table_id]) for r in reached],
            naming_rules,
        )
        for rel, field in zip(reached, fields, strict=True):
            table_name = tables[rel.source_table_id]["table_name"]
            rels.append(
                rel.reverse(
                    id=source_relationship_id(
                        name,
                        table_part(domain_of[rel.source_table_id], table_name, rel.source_table_id),
                    ),
                    alias=source_relationship_type(table_name),
                    graphql_alias=field,
                ).as_row(
                    target_table_name=table_name,
                    via_table_name=LINK_TABLE,
                    naming_rules=naming_rules,
                )
            )
        for view in goldens:
            if view.entity == name:
                rels += golden_relationships(
                    view,
                    forward,
                    words=golden_words(view, names),
                    hub_id=hub_id,
                    domain_of=domain_of,
                    registered=held,
                    naming_rules=naming_rules,
                    tables=tables,
                )
        rels += cross_domain_relationships(
            name,
            reached,
            domain_of=domain_of,
            registered=held,
            naming_rules=naming_rules,
            ids=ids,
            tables=tables,
        )
    rels += link_relationships(columns, registered=held, naming_rules=naming_rules, ids=ids)
    return rels


# -- the mentions each org environment serves, as the last schema build published them ----------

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


def text_mention_keys(mentions: Iterable[Mapping[str, Any]]) -> frozenset[tuple]:
    """What ``mentions`` (``mention_edges.text_mentions`` rows) are served by: each scanned text
    and an entity it names."""
    return frozenset((m["table_id"], m["column_name"], m["entity"]) for m in mentions)


def publish(
    org_id: str,
    env: str,
    declarations: Iterable[dict],
    mentions: Iterable[Mapping[str, Any]],
) -> None:
    """Record the mentions ``org_id``'s environment ``env`` serves: those among ``declarations``,
    which its edges are served by, and each scanned text's ``mentions``."""
    _SERVED_MENTIONS[(org_id, env)] = mention_keys(declarations) | text_mention_keys(mentions)


def served_mentions(org_id: str, env: str) -> frozenset[tuple]:
    """The mentions ``org_id``'s environment ``env`` serves (none before its first build)."""
    return _SERVED_MENTIONS.get((org_id, env), frozenset())
