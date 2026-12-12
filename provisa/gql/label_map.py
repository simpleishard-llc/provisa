# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3f5a2c-7b1e-4c8d-a2f6-3e5b7d9f1c4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CypherLabelMap — derive graph schema from CompilationContext.

No separate config. TableMeta.type_name → node label; JoinMeta → relationship type.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.naming import (
    apply_cql_label as _apply_cql_label,
    apply_cql_property as _apply_cql_property,
)
from provisa.compiler import names_table as _names_table
from provisa.compiler.sql_types import json_key_side, key_list, reads_alias
from provisa.core import domain_policy
from provisa.compiler.complexity import api_source_types

if TYPE_CHECKING:
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.sql_types import JunctionMeta

# Requirements: REQ-351, REQ-392, REQ-394, REQ-467, REQ-471, REQ-574, REQ-2376

# REQ-1320: star-schema modeling role → the additional node label Neo4j clients see.
_ROLE_LABELS = {"fact": "Fact", "dimension": "Dimension"}


@dataclass
class NodeMapping:
    label: str  # Cypher label string, e.g. "SalesAnalytics:Orders" or "Orders"
    type_name: str  # internal lookup key, e.g. "SalesAnalytics_Orders"
    domain_label: str | None  # PascalCase domain part, e.g. "SalesAnalytics"; None if no domain
    table_label: str  # PascalCase table part, e.g. "Orders"
    table_id: int
    source_id: str
    id_column: str  # primary key column (first column if no explicit pk)
    pk_columns: list[str]  # user-designated PK columns (informational; empty = heuristic only)
    catalog_name: str
    schema_name: str
    table_name: str  # logical name — domain initials prefix stripped (e.g. "orders")
    properties: dict[
        str, str
    ]  # cypher prop name → SQL alias name; used everywhere in generated SQL (WHERE/ON/SELECT)
    physical_properties: dict[str, str] = field(
        default_factory=dict
    )  # cypher prop name → physical DB column name; used ONLY in _node_table_expr to build
    # the SELECT *, phys AS sql_alias subquery wrapper — never in WHERE/ON conditions
    native_filter_columns: dict[str, str] = field(
        default_factory=dict
    )  # SQL column name → data_type for native API params
    # The table's parameters as its metadata states them (core.parameters.ParameterFact,
    # REQ-1986): name, type, kind, opaque or a real column, required.
    parameters: tuple[Any, ...] = ()
    # Every name its parameters are bound under, lowercased, to the parameter column (REQ-1986:
    # CompilationContext.parameter_names): its column, its own name, its alias. (name, column)
    # pairs, a tuple as property_types is.
    parameter_names: tuple[tuple[str, str], ...] = ()
    physical_table_name: str = ""  # physical DB table name; "" means same as table_name
    traversal_only: bool = False  # True = cross-domain node; may not be a MATCH starting node
    domain_id: str | None = None  # raw domain id, e.g. "pet-store"; None if no domain
    modeling_role: str | None = None  # REQ-1320: "fact" | "dimension" | None (star-schema role)
    # REQ-1991: the cypher prop names whose columns are declared objects: map properties
    map_properties: frozenset[str] = frozenset()
    # REQ-778: each cypher prop name's registered data type, (name, type) pairs, so a comparison of
    # it to a literal of another kind is refused in the user's terms before an engine is asked.
    # A tuple, so a mapping pickled before the field existed reads the empty default.
    property_types: tuple[tuple[str, str], ...] = ()
    # The table's name as a statement queries it -- its _name_ (compiler.context); "" for a
    # traversal-only node built without its table's compilation.
    query_name: str = ""
    #: A compound key's columns as statements name them, in key order (REQ-2136): its identity
    #: and its _id hold every one. Empty for a key of one column (``id_column``).
    key_columns: tuple[str, ...] = ()
    #: Whether the role is served the whole of the table's key as registered (``key_is_served``).
    #: A subject's IRI is its key's values, so where it is not, none of the role's subjects of this
    #: table can be named: SPARQL leaves the table out of an open pattern and refuses it by name.
    key_readable: bool = True
    #: A graph session's date time properties, each with the zone its values were written in
    #: (REQ-2176): the column holds the instant, and a read gives it back in that zone.
    property_zones: tuple[tuple[str, str], ...] = ()
    #: REQ-1385: the table's alias, "" when it has none. With ``table_name`` it gives the table's
    #: model name (:attr:`model_name`), the name SPARQL's IRIs are built from.
    alias: str = ""
    #: REQ-1385: the name the table is registered under where the model reads it through another
    #: relation (meta's domains through domains_meta: TableMeta.original_table_name); "" where
    #: ``table_name`` is the registered name. A model name is never the relation read.
    registered_table_name: str = ""
    #: REQ-1385: each aliased column's alias, as (cypher prop name, alias) pairs: the column's
    #: model name, which its prop name need not spell (a GraphQL convention applied to the
    #: physical name when the alias is that name's SQL spelling). A tuple, as property_types is.
    property_aliases: tuple[tuple[str, str], ...] = ()

    @property
    def model_name(self) -> str:
        """The table's model name (REQ-1385): its alias when it has one, else the name it is
        registered under, the rule metadata export's table_uri follows."""
        return self.alias or self.registered_table_name or self.table_name

    def property_model_name(self, prop: str) -> str:
        """The model name of the column ``prop`` reads (REQ-1385): its alias when it has one,
        else the property's own name."""
        return dict(self.property_aliases).get(prop, prop)

    def property_of(self, column: str) -> str:
        """The property a column of this node is read and written by, the column named by its
        physical name or by the SQL name it is published under."""
        for prop, phys in self.physical_properties.items():
            if phys == column:
                return prop
        for prop, sql_name in self.properties.items():
            if sql_name == column:
                return prop
        raise KeyError(f"{column!r} is no column of node {self.type_name!r}")

    @property
    def sql_table_name(self) -> str:
        return self.physical_table_name or self.table_name

    @property
    def parameterized(self) -> bool:
        """Whether its table is read by arguments (REQ-1986): a function of them, with no rows of
        its own for a path to walk (REQ-2135)."""
        return bool(self.native_filter_columns)

    def parameter_column(self, name: str) -> str | None:
        """The parameter column a property ``name`` binds (REQ-1986), or None for no parameter:
        a parameter is bound under its column (``_nf_petId``), its own name (``petId``, published
        so by graph-schema) and its alias, in any spelling of those (``pet_id``, ``_petId``) --
        the names every front binds it under (core.parameters.parameter_names)."""
        from provisa.core.parameters import parameter_column

        return parameter_column(dict(self.parameter_names), name)

    @property
    def required_parameters(self) -> list[str]:
        """The parameters its table's metadata states as required (REQ-1986), by the name a caller
        gives each. With any, the label gives no count without them."""
        from provisa.core.parameters import required_of

        return required_of(self.parameters)

    @property
    def role_label(self) -> str | None:  # REQ-1320
        """Additional node label for the table's star-schema role: Fact / Dimension."""
        return _ROLE_LABELS.get(self.modeling_role or "")


@dataclass
class JunctionMapping:  # REQ-1586
    """The associative table a junction-backed relationship traverses through.

    ``source_columns``/``target_columns`` are the junction's own two foreign keys, each an ordered
    list of one or more columns, paired positionally against the relationship's own source and
    target key lists. ``type_column``/``type_value`` add the
    discriminator predicate for a junction carrying several relationship types. ``attributes``
    maps Cypher property name to physical column for every other junction column — those are the
    relationship's attributes, readable as ``r.attr`` and filterable in WHERE.
    """

    catalog_name: str
    schema_name: str
    table_name: str
    # REQ-1586: the node type name the junction table WOULD have occupied — the key
    # _drop_junction_nodes removes from `nodes`, and with it every FK edge that named it.
    type_name: str
    source_columns: tuple[str, ...]
    target_columns: tuple[str, ...]
    #: Each source pair's two data types, positionally with ``source_columns``: (the junction
    #: column's, the source node's key column's). A pair whose types are not implicitly coercible
    #: is joined with a CAST, as a foreign-key join is (sql_rewrite.join_equality).
    source_types: tuple[tuple[str, str], ...]
    #: Each target pair's two data types, positionally with ``target_columns``.
    target_types: tuple[tuple[str, str], ...]
    type_column: str | None = None
    type_value: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)
    #: Each attribute's registered data type, (property, type), where it is known: what a read of
    #: every relationship (translator_union) reads it as, not its text.
    attribute_types: tuple[tuple[str, str], ...] = ()
    #: The attributes whose registered column is declared a number (money, an unsized numeric:
    #: ``ctx.number_columns``, REQ-2171), written as its number in an answer.
    number_attributes: frozenset[str] = frozenset()
    #: The junction column a row's own identity is, where one row is one edge of its own: a
    #: session relationship's rel_id (REQ-2176), so two between the same ends are two edges.
    #: None for a model junction, whose edge is named by its two ends.
    identity_column: str | None = None
    #: The type column's property name: a row's own type, read where a hop reads every row of the
    #: junction (an untyped hop), whatever its type.
    type_attribute: str | None = None
    # REQ-1586: which nomination names the exposed type — see junction_rel_type.
    label_source: str = ""
    label_fixed: str = ""
    #: A single-hop type alternation over this junction (``[r:A|B]``): the discriminator values
    #: its rows may hold, one per type. Empty for a relationship's own mapping (``type_value``).
    type_values: tuple[str, ...] = ()
    #: A walk's hop over this junction, filtered by the walk's inline property map
    #: (``-[:T* {k: v}]->``, RelPattern.every_hop): each (junction column, SQL value) a row it
    #: takes holds. Empty for a relationship's own mapping (REQ-348).
    hop_conditions: tuple[tuple[str, Any], ...] = ()
    #: REQ-1586: the name the junction is registered under where the model reads it through
    #: another relation (the ontology's _term_edges through _term_edges_ontology:
    #: TableMeta.original_table_name); "" where ``table_name`` is the registered name.
    registered_table_name: str = ""

    @property
    def registered_name(self) -> str:
        """The junction's registered table name (REQ-1586): what a client knows it by, never the
        relation the model reads it through."""
        return self.registered_table_name or self.table_name


@dataclass
class RelationshipMapping:
    rel_type: str  # Cypher relationship type (UPPER_SNAKE)
    source_label: str
    target_label: str
    join_source_column: str
    join_target_column: str
    field_name: str  # GraphQL field name that defines this join
    alias: str | None = None  # relationship alias from config (e.g. WORKS_FOR)
    source_constant: int | str | None = (
        None  # when set, use as literal join value instead of source column
    )
    #: REQ-913: when set, the source side as a tree with an alias hole (JoinMeta.source_expr),
    #: filled per use by ``sql_types.fill_alias``.
    source_expr: exp.Expr | None = None
    #: REQ-913: the target side likewise.
    target_expr: exp.Expr | None = None
    many: bool = False  # True when cardinality is one-to-many (source is parent, target is array)
    via: JunctionMapping | None = None  # REQ-1586: set on a junction-backed edge, None on FK/PK
    #: A stored edge with one direction (a session relationship, REQ-2176): a directed pattern
    #: traverses it only from its source to its target. A model relationship is a join, which a
    #: directed pattern may read from either end (False).
    directed: bool = False
    #: REQ-1586: a registered relationship row declares this edge (JoinMeta.registered); a
    #: synthetic edge (HAS_TABLE) does not. Only a registered edge keeps a junction's node.
    registered: bool = False
    #: REQ-2371: the declaring relationship's kind (JoinMeta.relation_kind), None when none.
    relation_kind: str | None = None

    @property
    def properties(self) -> dict[str, str]:
        """REQ-1586: the relationship's attributes. Empty unless it is junction-backed."""
        return self.via.attributes if self.via else {}

    @property
    def join(self) -> str:
        """What this relationship joins, the same from either end (REQ-2135): two relationships
        with one join (SUBMITTED and SUBMITTED_BY) are one edge declared twice, so a path that
        walks either way takes one of them. A junction's types are a join each."""
        via = self.via
        source = [
            self.source_label,
            self.join_source_column,
            self.source_expr,
            self.source_constant,
            via.source_columns if via else None,
        ]
        target = [
            self.target_label,
            self.join_target_column,
            self.target_expr,
            None,
            via.target_columns if via else None,
        ]
        table = [via.catalog_name, via.schema_name, via.table_name] if via else None
        type_of = [via.type_column, via.type_value] if via else None
        ends = sorted(json.dumps(end, default=str) for end in (source, target))
        return json.dumps([ends, table, type_of])

    @property
    def constant_source(self) -> bool:
        """The source side is a constant, not a column of the source row: a literal
        (``source_constant``) or an expression reading none of its columns -- HAS_TABLE's
        (domain, name) pair. Such a link anchors every row of the source to one row of the
        target, so only a pattern naming it traverses it."""
        return self.source_constant is not None or (
            self.source_expr is not None and not reads_alias(self.source_expr)
        )


#: REQ-348: the column a graph session's node relation names a node's graph identity by (``Label|key``
#: for a model node, an ephemeral node's id), which the session's relationships name their ends by.
GRAPH_ID = "__graph_id"
#: REQ-2176: the column a graph session's node relation names every label of its node by, which
#: labels() of a session node reads.
LABELS_COLUMN = "__labels"
#: While a read after a write runs (provisa.ephemeral.then), a session relationship's id is read
#: as this property, which the read finds it again by; it is none of the relationship's keys.
SESSION_REL_ID = "__rel_id"


#: The catalog a graph session's relations are named in (provisa.ephemeral.read, REQ-2176).
SESSION_CATALOG = "__session__"
#: The column of a graph session's node relation holding each node's identity in an answer, the
#: same under whichever label it is read: a model node's ``Label|key``, a node the session created
#: ``Label|id`` after the first of its labels in name order (``|id`` with none) (REQ-2176).
IDENTITY_COLUMN = "__identity"


def is_session_node(nm: "NodeMapping") -> bool:
    """Whether ``nm`` is a graph session's node relation (provisa.ephemeral.read), whose rows
    carry each node's identity (IDENTITY_COLUMN)."""
    return nm.catalog_name == SESSION_CATALOG


@dataclass(frozen=True)
class SessionWalk:
    """REQ-348: a graph session's relationships, every one a row of one relation of
    ``(rel_id, type, from_id, to_id)``, its ends graph identities (GRAPH_ID): what a path
    function with an unlabelled end walks."""

    catalog_name: str
    schema_name: str
    table_name: str


def _used_key(rel: "RelationshipMapping", direction: str) -> tuple:
    """What find_paths records of a relationship it has walked: the mapping itself (its labels,
    type and join) and the direction taken, so two mappings of one type name are two edges."""
    return (
        rel.source_label,
        rel.target_label,
        rel.rel_type,
        rel.join_source_column,
        rel.join_target_column,
        rel.source_expr,
        rel.target_expr,
        direction,
    )


@dataclass(frozen=True)
class Selectivity:
    """How many nodes a label map's session labels hold (REQ-2176): the nodes of each label the
    session alone holds. A read starts a path from the end fewer nodes hold
    (gql.traversal_order)."""

    node_counts: dict[str, int]


class CypherLabelMap:  # REQ-351, REQ-392, REQ-574
    """Graph schema derived from registered Provisa tables and relationships."""

    #: REQ-348: set on a graph session's label map (provisa.ephemeral.read.overlay); None on the
    #: model graph, where a path function's ends are labelled.
    session_walk: SessionWalk | None = None
    #: A graph session's node relations of several labels (node_of_all): each one's table name ->
    #: the labels its nodes all have, and its type name -> the same (REQ-2176).
    label_sets: dict[str, tuple[str, ...]] = {}
    #: The session's counts, on a map the read overlay made (REQ-2176); a model's map has none.
    selectivity: Selectivity | None = None

    def __init__(
        self,
        nodes: dict[str, NodeMapping],
        relationships: dict[str, RelationshipMapping],
        domains: dict[str, list[str]] | None = None,
        nodes_by_table: dict[str, list[str]] | None = None,
        aliases: dict[str, list[RelationshipMapping]] | None = None,
        sql_only_nodes: dict[str, NodeMapping] | None = None,
        sql_only_tables: dict[tuple[str, str], str] | None = None,
        sql_only_relationships: dict[str, RelationshipMapping] | None = None,
        sql_only_aliases: dict[str, list[RelationshipMapping]] | None = None,
    ) -> None:
        self.nodes = nodes
        # REQ-2163: the relationships touching a SQL-only node, which no graph surface has either:
        # kept for with_sql_only, as the nodes are.
        self.sql_only_relationships: dict[str, RelationshipMapping] = sql_only_relationships or {}
        self.sql_only_aliases: dict[str, list[RelationshipMapping]] = sql_only_aliases or {}
        # REQ-2163: the nodes of tables SQL alone serves (security.rights.SQL_ONLY_TABLES): no
        # Cypher label, kept for a language that lowers to them (with_sql_only), each found by
        # its (domain id, registered table name).
        self.sql_only_nodes: dict[str, NodeMapping] = sql_only_nodes or {}
        self.sql_only_tables: dict[tuple[str, str], str] = sql_only_tables or {}
        # keyed by rel_type (can map multiple if different source/target pairs)
        self.relationships = relationships
        # domain_label (PascalCase) → [type_name, ...]
        self.domains: dict[str, list[str]] = domains or {}
        # table_label (PascalCase) → [type_name, ...]
        self.nodes_by_table: dict[str, list[str]] = nodes_by_table or {}
        # rel_type → all RelationshipMappings with that type (supports UNION fan-out)
        self.aliases: dict[str, list[RelationshipMapping]] = aliases or {}

    def with_sql_only(self) -> "CypherLabelMap":
        """This map with the SQL-only tables' nodes in it, for SPARQL's lowering of its
        RDFS/OWL/SKOS patterns to ontology._axioms (REQ-2163); the Cypher surface never has them."""
        nodes_by_table = {k: list(v) for k, v in self.nodes_by_table.items()}
        domains = {k: list(v) for k, v in self.domains.items()}
        for type_name, nm in self.sql_only_nodes.items():
            nodes_by_table.setdefault(nm.table_label, []).append(type_name)
            if nm.domain_label:
                domains.setdefault(nm.domain_label, []).append(type_name)
        aliases = {k: list(v) for k, v in self.aliases.items()}
        for rel_type, held in self.sql_only_aliases.items():
            aliases.setdefault(rel_type, []).extend(held)
        return CypherLabelMap(
            nodes={**self.nodes, **self.sql_only_nodes},
            relationships={**self.relationships, **self.sql_only_relationships},
            domains=domains,
            nodes_by_table=nodes_by_table,
            aliases=aliases,
            sql_only_tables=self.sql_only_tables,
        )

    def display_label(self, nm: "NodeMapping") -> str:  # REQ-572
        """Return the shortest unambiguous label for a node.

        Uses just the table label unless multiple nodes share that table label
        across different domains, in which case the full compound label is needed.
        """
        if len(self.nodes_by_table.get(nm.table_label, [])) > 1:
            return nm.label
        return nm.table_label

    def node_of_all(self, keys: list[str]) -> str:
        """The type name of the nodes of a graph session having every label of ``keys`` (each a
        session label's type name, REQ-2176): one relation, of the first label's nodes that have
        the rest too, with every property any of them publishes. Made once per label map."""
        import dataclasses

        held = sorted(set(keys))
        name = "&".join(held)
        if name in self.nodes:
            return name
        first = self.nodes[held[0]]
        properties: dict[str, str] = {}
        types: dict[str, str] = {}
        for key in held:
            nm = self.nodes[key]
            properties.update(nm.properties)
            types.update(dict(nm.property_types))
        table = f"nodes_all__{name}"
        combined = dataclasses.replace(
            first,
            type_name=name,
            table_name=table,
            properties=properties,
            physical_properties=dict(properties),
            property_types=tuple((p, types[p]) for p in properties if p in types),
        )
        self.nodes = {**self.nodes, name: combined}
        self.label_sets = {**self.label_sets, table: tuple(held), name: tuple(held)}
        return name

    def canonical_label(self, label: str) -> str:  # REQ-572
        """The label as written: labels are case-sensitive (openCypher), so ``A`` and ``a`` are
        two labels, each found by its exact name."""
        return label

    def schema_procedure(self, name: str) -> tuple[str, list[str]] | None:  # REQ-572
        """The column ``CALL <name>()`` yields and its values, this map's own, when ``name`` is a
        procedure answered from the map; else None. Names the system keeps to itself (``__``)
        are no label or type of the graph."""
        procedure = name.lower()
        values: set[str]
        # REQ-2376: a schema listing is a wildcard -- it lists what the domain filter's
        # selection reaches.
        listed = [nm for t, nm in self.nodes.items() if self.wildcard_reaches(t)]
        if procedure == "db.labels":
            column = "label"
            values = {nm.table_label for nm in listed}
            values |= {nm.domain_label for nm in listed if nm.domain_label}
        elif procedure == "db.relationshiptypes":
            column = "relationshipType"
            values = {r.rel_type for r in self.relationships.values() if self.wildcard_rel(r)}
        elif procedure == "db.propertykeys":
            column = "propertyKey"
            values = {key for nm in listed for key in nm.properties}
        else:
            return None
        return column, sorted(v for v in values if not v.startswith("__"))

    def domain_table_types(self, domain: str, table: str) -> set[str]:  # REQ-572, REQ-2163
        """The node types ``Domain:Table`` names: the domain's types of the table label, a
        Class's among them, which keeps no bare label where a model table has it."""
        table_set = set(self.nodes_by_table.get(table, ())) | {
            t for t, nm in self.nodes.items() if nm.table_label == table
        }
        return set(self.domains.get(domain, ())) & table_set

    def type_name_label(self, label: str) -> NodeMapping | None:  # REQ-572
        """The node whose internal type name ``label`` is, where ``label`` is no served label (a
        table's or a domain's): a type name depends on the deployment's naming (naming.domain_prefix
        makes S__Products of Store:Products), so a statement written with one is refused by name,
        offering the served label (``NodeMapping.label``), never read. None for a served label and
        for the names the system keeps to itself (``__``)."""
        if label in self.nodes_by_table or label in self.domains or label.startswith("__"):
            return None
        nm = self.nodes.get(label)
        if nm is not None and label in (nm.label, nm.table_label):
            return None  # the key is itself a served label (a map built without nodes_by_table)
        return nm

    def node(self, label: str) -> NodeMapping:  # REQ-572
        try:
            return self.nodes[label]
        except KeyError:
            raise KeyError(f"Unknown Cypher node label: {label!r}")

    def find_paths(  # REQ-572
        self,
        start_label: str,
        end_label: str,
        rel_types: list[str] | None = None,
        max_hops: int = 10,
        bidirectional: bool = False,
    ) -> list[list[RelationshipMapping]]:
        """BFS over relationship schema graph.

        Returns all paths from start_label to end_label within max_hops.
        Each path is a list of RelationshipMapping (one per hop).
        Cycle-free within each path; bounded by max_hops.
        When bidirectional=True, edges may also be traversed in reverse
        (undirected pattern semantics); reversed edges have source/target
        and join columns swapped so downstream JOIN generation is unchanged.
        """
        results: list[list[RelationshipMapping]] = []
        # queue: (current_label, path_so_far, used_rel_keys)
        # Cypher path semantics: no repeated relationships within a path.
        # key = the mapping (source label, target label, type, join) and the direction taken:
        # one type name may map several relationships (A-[:T]->B-[:T]->C), which are not one
        # edge, so the type name alone does not tell two of them apart (REQ-348).
        queue: list[tuple[str, list[RelationshipMapping], frozenset[tuple]]] = [
            (start_label, [], frozenset())
        ]
        while queue:
            cur_label, path, used_rel_keys = queue.pop(0)
            if cur_label == end_label and path:
                results.append(list(path))
                continue  # don't expand further from end_label
            if len(path) >= max_hops:
                continue
            for rel in self.relationships.values():
                if rel_types is not None and rel.rel_type not in rel_types:
                    continue
                # Exclude synthetic constant-join rels (e.g. HAS_TABLE) from
                # implicit traversal — they anchor every data row to a single
                # meta row via a constant, not a real FK, so they cannot serve
                # as intermediate hops without contradictory join conditions.
                if rel_types is None and rel.constant_source:
                    continue
                # REQ-2376: a walk of no type is a wildcard -- each hop lands only where the
                # domain filter's selection reaches, or on the end the caller names.
                if rel_types is None and not self.wildcard_rel(
                    rel, frozenset((start_label, end_label))
                ):
                    continue
                # Forward edge
                if rel.source_label == cur_label:
                    key = _used_key(rel, "fwd")
                    if key not in used_rel_keys:
                        if not self.end_reads(rel.target_label):
                            continue
                        queue.append((rel.target_label, path + [rel], used_rel_keys | {key}))
                # Reverse edge (only when bidirectional)
                if bidirectional and rel.target_label == cur_label:
                    key = _used_key(rel, "rev")
                    if key not in used_rel_keys:
                        if not self.end_reads(rel.source_label):
                            continue
                        # When forward uses source_constant + target_expr, the reverse
                        # must express: target_expr(source) = source_constant, not
                        # join_target_column = join_source_column (which is synthetic).
                        if rel.source_constant is not None and rel.target_expr is not None:
                            rev = RelationshipMapping(
                                rel_type=rel.rel_type,
                                source_label=rel.target_label,
                                target_label=rel.source_label,
                                join_source_column=rel.join_target_column,
                                join_target_column=rel.join_source_column,
                                field_name=rel.field_name,
                                alias=rel.alias,
                                source_expr=rel.target_expr,
                                target_expr=exp.Literal.string(str(rel.source_constant)),
                            )
                        else:
                            # The relationship read from its target: its join expressions and
                            # a junction's foreign keys trade places too (REQ-1586).
                            via = rel.via
                            rev = replace(
                                rel,
                                source_label=rel.target_label,
                                target_label=rel.source_label,
                                join_source_column=rel.join_target_column,
                                join_target_column=rel.join_source_column,
                                source_expr=rel.target_expr,
                                target_expr=rel.source_expr,
                                via=None
                                if via is None
                                else replace(
                                    via,
                                    source_columns=via.target_columns,
                                    target_columns=via.source_columns,
                                    source_types=via.target_types,
                                    target_types=via.source_types,
                                ),
                            )
                        queue.append((rel.source_label, path + [rev], used_rel_keys | {key}))
        return results

    def end_reads(self, type_name: str, named: str | None = None) -> bool:
        """Whether a pattern's end may read ``type_name``'s table (REQ-2135): the one rule every
        expansion of a free node goes through. A parameterized table is a function of its
        arguments, with no rows of its own an open pattern could find, so it is read only where a
        label names it (``named``, the table the end's label or binding names; None for a free
        end, a domain label among them) -- and then its parameters are required as for any read."""
        nm = self.nodes.get(type_name)
        return nm is None or not nm.parameterized or type_name == named

    def wildcard_reaches(self, type_name: str) -> bool:
        """Whether a wildcard -- a node no label names, a hop no type names -- may land on
        ``type_name`` (REQ-2376): its domain is in the domain filter's selection bound for the
        request, or a system domain, or no selection is bound. A graph session's own nodes are
        the principal's, of no model domain, and always reached."""
        from provisa.security.selected_domains import wildcard_admits

        nm = self.nodes.get(type_name)
        return nm is None or is_session_node(nm) or wildcard_admits(nm.domain_id)

    def free_end_reads(self, type_name: str, named: str | None = None) -> bool:
        """``end_reads`` for a pattern's end, which also keeps a free end (``named`` is not
        ``type_name``) within the domains a wildcard reaches (REQ-2376). An end its label names
        is governed by the role alone."""
        return self.end_reads(type_name, named) and (
            type_name == named or self.wildcard_reaches(type_name)
        )

    def wildcard_rel(self, rel: RelationshipMapping, named: frozenset[str] = frozenset()) -> bool:
        """Whether a hop no type names may be ``rel`` (REQ-2376): each end is one a wildcard
        reaches, or a table the pattern names (``named``)."""
        return all(
            end in named or self.wildcard_reaches(end)
            for end in (rel.source_label, rel.target_label)
        )

    def touches_parameterized(self, rel: RelationshipMapping) -> bool:
        """Whether either end of ``rel`` is a parameterized table, which no path includes, named
        or not (REQ-2135)."""
        return not (self.end_reads(rel.source_label) and self.end_reads(rel.target_label))

    def relationships_for(  # REQ-572
        self, source_label: str, target_label: str | None = None
    ) -> list[RelationshipMapping]:
        result = []
        for rel in self.relationships.values():
            if rel.source_label == source_label:
                if target_label is None or rel.target_label == target_label:
                    result.append(rel)
        return result

    @classmethod
    def from_schema(  # REQ-351, REQ-471
        cls,
        ctx: object,  # object-ok: circular import boundary — CompilationContext imported inside method body
        domain_access: list[str] | None,
        all_tables: list[dict] | None = None,
        all_relationships: list[dict] | None = None,
        all_column_types: dict | None = None,
        source_catalogs: dict[str, str] | None = None,
    ) -> "CypherLabelMap":
        """Build CypherLabelMap from an existing CompilationContext.

        When domain_access/all_tables/all_relationships/all_column_types are supplied,
        cross-domain nodes reachable via registered relationships are included and
        marked traversal_only=True — they cannot be used as MATCH starting nodes.

        ``domain_access`` is the ACTING ROLE's own list and is required: it decides whether the
        system domains may be a MATCH root, and there is no list to read off a missing role, so
        ``None`` raises rather than leaving the catalog open.
        """
        from provisa.security.rights import SYSTEM_DOMAINS, reaches_all_domains, reaches_domain

        if domain_access is None:
            raise ValueError(
                "CypherLabelMap.from_schema needs the acting role's domain_access: a graph is "
                "scoped to the role it is built for, and a missing role has no scope to read"
            )

        nodes: dict[str, NodeMapping] = {}
        relationships: dict[str, RelationshipMapping] = {}
        domains: dict[str, list[str]] = {}
        nodes_by_table: dict[str, list[str]] = {}

        ctx_typed: CompilationContext = ctx  # type: ignore[assignment]

        target_pk = _build_target_pk(ctx_typed)
        _build_node_mappings(ctx_typed, target_pk, nodes, domains, nodes_by_table, all_tables)
        aliases = _build_relationship_mappings(ctx_typed, relationships)

        _all_access = reaches_all_domains(domain_access)
        if (
            not _all_access
            and all_tables is not None
            and all_relationships is not None
            and all_column_types is not None
        ):
            _add_cross_domain_nodes(
                # A system domain the role holds no capability for is no node of its graph.
                [
                    t
                    for t in all_tables
                    if t["domain_id"] not in SYSTEM_DOMAINS
                    or reaches_domain(domain_access, t["domain_id"])
                ],
                all_relationships,
                all_column_types,
                source_catalogs,
                nodes,
                relationships,
                domains,
                nodes_by_table,
                aliases,
                ctx_typed.aggregate_columns,
            )

        # REQ-1586: after cross-domain expansion, so a junction reached from another domain is
        # dropped too rather than re-entering as a traversal node.
        _drop_junction_nodes(nodes, relationships, domains, nodes_by_table, aliases)

        # REQ-1320: tag every node with its table's star-schema modeling role so role-tagged
        # tables additionally expose the Fact/Dimension labels to Neo4j clients. all_tables is
        # the raw table registry (schema_build_cache) — the only place modeling_role lives.
        if all_tables is not None:
            _roles_by_id = {t["id"]: t.get("modeling_role") for t in all_tables}
            for nm in nodes.values():
                nm.modeling_role = _roles_by_id.get(nm.table_id) or nm.modeling_role

        # REQ-1132, REQ-2163: a system domain is a MATCH root for a role holding its capability, by
        # the rule SQL enforces (rights.reaches_domain); any other role is left with traversal,
        # as a direct FROM would be V001-blocked -- but a Class table, which no relationship
        # reaches, is read as a root, as SQL reads it, under the read rights of the tables it is
        # the union of.
        from provisa.compiler.ontology_classes import is_class_table_id

        for nm in nodes.values():
            if (
                nm.domain_id in SYSTEM_DOMAINS
                and not reaches_domain(domain_access, nm.domain_id)
                and not is_class_table_id(nm.table_id)
            ):
                nm.traversal_only = True

        # REQ-2163: an ontology Class never takes a model table's bare label: where a table and a
        # Class share one, it is the table's, and the Class is reached by its qualified label
        # (Ontology:Person) on every graph surface.
        for listed in nodes_by_table.values():
            tables_of = [t for t in listed if not is_class_table_id(nodes[t].table_id)]
            if tables_of:
                listed[:] = tables_of

        # REQ-2163: a table SQL alone serves is no label of the graph (security.rights).
        from provisa.security.rights import META_DOMAIN_ID, SQL_ONLY_TABLES, reaches_domain

        # REQ-1132: and so is meta's default tier, which a role with no meta grant reads on SQL.
        no_meta = domain_access is not None and not reaches_domain(domain_access, META_DOMAIN_ID)
        sql_only_domains = {domain for domain, _table in SQL_ONLY_TABLES}
        sql_only_tables = {
            (tm.domain_id, tm.original_table_name or tm.table_name): tm.type_name
            for tm in ctx_typed.tables.values()
            if (no_meta and tm.domain_id == META_DOMAIN_ID)
            or (
                tm.domain_id in sql_only_domains
                and (tm.domain_id, tm.original_table_name or tm.table_name) in SQL_ONLY_TABLES
            )
        }
        sql_only_types = set(sql_only_tables.values())
        sql_only = {t: nodes.pop(t) for t in list(nodes) if t in sql_only_types}
        for listed in (*domains.values(), *nodes_by_table.values()):
            listed[:] = [t for t in listed if t not in sql_only]
        for key in [k for k, v in nodes_by_table.items() if not v]:
            del nodes_by_table[key]

        # A relationship touching one is no relationship of the graph either: the graph schema
        # names each relationship's ends by their labels.
        def _touches(rm: RelationshipMapping) -> bool:
            return rm.source_label in sql_only or rm.target_label in sql_only

        sql_only_rels = {k: rm for k, rm in relationships.items() if _touches(rm)}
        for key in sql_only_rels:
            del relationships[key]
        sql_only_aliases: dict[str, list[RelationshipMapping]] = {}
        for rel_type, held in list(aliases.items()):
            touching = [rm for rm in held if _touches(rm)]
            if touching:
                sql_only_aliases[rel_type] = touching
                held[:] = [rm for rm in held if not _touches(rm)]
                if not held:
                    del aliases[rel_type]

        return cls(
            nodes=nodes,
            relationships=relationships,
            domains=domains,
            nodes_by_table=nodes_by_table,
            aliases=aliases,
            sql_only_nodes=sql_only,
            sql_only_tables={k: t for k, t in sql_only_tables.items() if t in sql_only},
            sql_only_relationships=sql_only_rels,
            sql_only_aliases=sql_only_aliases,
        )


def _drop_junction_nodes(  # REQ-1586
    nodes: dict[str, NodeMapping],
    relationships: dict[str, RelationshipMapping],
    domains: dict[str, list[str]],
    nodes_by_table: dict[str, list[str]],
    aliases: dict[str, list[RelationshipMapping]],
) -> None:
    """Remove every declared junction table no registered relationship of its own joins from the
    node side of the Cypher schema.

    A declared junction is an edge, not an entity: it must not appear as a label a pattern can
    match, as a pill a client can drag onto a canvas, or under a domain's label list. It stays a
    registered table and is still queryable in SQL and GraphQL — this drops it from the graph
    schema only.

    Edges into and out of a dropped junction name a label that no longer exists, so they go with
    the node — otherwise any consumer resolving an endpoint label (the graph-schema endpoint, a
    label count) reads a key that was just removed.

    (Amended 2026-11-18) A junction that registered relationships of its own join (as after Join
    through, which keeps its two hops beside the joined relationship) keeps its node and every
    edge, so all three relationships are offered in Cypher as in SQL and GraphQL. A synthetic edge
    (HAS_TABLE) is no relationship of its own. Mutates every dict passed in.
    """
    declared = {rm.via.type_name for rm in relationships.values() if rm.via is not None}
    joined = {
        label
        for rm in relationships.values()
        if rm.via is None and rm.registered
        for label in (rm.source_label, rm.target_label)
    }
    junction_types = declared - joined
    if not junction_types:
        return
    for rel_key, rm in list(relationships.items()):
        if rm.via is not None:
            continue
        if rm.source_label in junction_types or rm.target_label in junction_types:
            del relationships[rel_key]
            surviving = [r for r in aliases.get(rm.rel_type, []) if r is not rm]
            if surviving:
                aliases[rm.rel_type] = surviving
            else:
                aliases.pop(rm.rel_type, None)
    for type_name in junction_types:
        nm = nodes.pop(type_name, None)
        if nm is None:
            continue
        if nm.domain_label and nm.domain_label in domains:
            domains[nm.domain_label] = [t for t in domains[nm.domain_label] if t != type_name]
            if not domains[nm.domain_label]:
                del domains[nm.domain_label]
        if nm.table_label in nodes_by_table:
            nodes_by_table[nm.table_label] = [
                t for t in nodes_by_table[nm.table_label] if t != type_name
            ]
            if not nodes_by_table[nm.table_label]:
                del nodes_by_table[nm.table_label]


def _build_target_pk(ctx_typed: "CompilationContext") -> dict[str, str]:
    """Return type_name → target_column for many-to-one/one-to-one joins only.

    Both cardinalities resolve to a single target row keyed by target_column, which is
    therefore the target table's actual PK (unlike one-to-many, where target_column is a FK).

    A join onto a parameter of its target binds the parameter (REQ-1986): an argument, never an
    attribute of the rows returned, so no key of them.
    """
    target_pk: dict[str, str] = {}
    for join_meta in ctx_typed.joins.values():
        tname = join_meta.target.type_name
        parameters = ctx_typed.native_filter_columns.get(join_meta.target.table_id, {})
        if any(c in parameters for c in key_list(join_meta.target_column)):
            continue
        if tname not in target_pk and getattr(join_meta, "cardinality", None) in (
            "many-to-one",
            "one-to-one",
        ):
            target_pk[tname] = join_meta.target_column
    return target_pk


def _published_property(ctx_typed: "CompilationContext", table_id: int, column: str) -> str:
    """The property a column is read and written by: its alias when it has one -- the name it is
    published under in GraphQL and SQL alike -- else the convention's name for it."""
    from provisa.compiler.naming import apply_sql_name

    published = ctx_typed.physical_to_sql.get((table_id, column))
    if published is not None and published != apply_sql_name(column):
        return published
    return _apply_cql_property(column)


def _build_node_mappings(
    ctx_typed: "CompilationContext",
    target_pk: dict[str, str],
    nodes: dict[str, NodeMapping],
    domains: dict[str, list[str]],
    nodes_by_table: dict[str, list[str]],
    all_tables: list[dict] | None = None,
) -> None:
    """Populate nodes/domains/nodes_by_table from ctx tables. Mutates all three dicts.
    ``all_tables`` is the registry (every column, whoever may read it), what a table's key is read
    from: the role's own columns can only say what its key would be were the rest not there."""
    registered = {t["id"]: t for t in all_tables or []}
    # REQ-1991: the declared object columns, by physical name (gql_json_columns names a column as
    # the schema spells it).
    object_columns = {
        (tid, ctx_typed.exposed_to_physical.get((tid, name), name))
        for tid, name in ctx_typed.gql_json_columns
    }
    names = _names_table.context_names(ctx_typed)
    for field_name, table_meta in ctx_typed.tables.items():
        if (
            field_name.endswith("_connection")
            or field_name.endswith("_aggregate")
            or field_name.endswith("_group_by")
            or field_name.endswith("GroupBy")
            or field_name.endswith("Aggregate")
        ):
            continue
        col_list = ctx_typed.aggregate_columns.get(table_meta.table_id, [])
        col_names = [c for c, _ in col_list]
        user_pks = ctx_typed.pk_columns.get(table_meta.table_id, [])
        _phys_id = _resolve_id_column(table_meta.type_name, col_names, target_pk, user_pks)
        _table = registered.get(table_meta.table_id)
        _key = (
            registered_key(table_meta.type_name, _table, target_pk)
            if _table is not None and _table.get("columns")
            else None
        )
        key_readable = _key is None or set(_key) <= set(col_names)
        if _key is not None and key_readable:
            _phys_id = _key[0]
        id_col = ctx_typed.physical_to_sql.get((table_meta.table_id, _phys_id), _phys_id)
        _gov_obj = ctx_typed.gql_governed_object_cols
        props: dict[str, str] = {
            _published_property(ctx_typed, table_meta.table_id, c): ctx_typed.physical_to_sql.get(
                (table_meta.table_id, c), c
            )
            for c in col_names
            if (table_meta.table_id, c) not in _gov_obj
        }
        # REQ-301: an API-backed table is read from what it was materialized as (a hot VALUES CTE,
        # an engine-cache table), whose columns are the SQL names -- a field's own spelling
        # (photoUrls) is no column of it.
        _materialized = table_meta.source_type in api_source_types()
        phys_props: dict[str, str] = {
            (prop := _published_property(ctx_typed, table_meta.table_id, c)): props[prop]
            if _materialized
            else c
            for c in col_names
            if (table_meta.table_id, c) not in _gov_obj
        }
        map_props = frozenset(
            prop for prop, c in phys_props.items() if (table_meta.table_id, c) in object_columns
        )

        domain_id = getattr(table_meta, "domain_id", None) or None
        if domain_policy.single_domain():
            # Single-domain mode: the default domain is implicit — never label with it.
            domain_id = None
        domain_label = _apply_cql_label(domain_id) if domain_id else None
        # REQ-467: the table's label is the names table's (REQ-194), never derived here.
        table_label = names.table_row(table_meta.table_id, "cypher_label").name
        cypher_label = f"{domain_label}:{table_label}" if domain_label else table_label
        logical_table = _strip_domain_prefix(table_meta.table_name, domain_id)
        physical_table = table_meta.table_name
        physical_table_name = physical_table if physical_table != logical_table else ""

        nf_cols = ctx_typed.native_filter_columns.get(table_meta.table_id, {})
        nodes[table_meta.type_name] = NodeMapping(
            label=cypher_label,
            type_name=table_meta.type_name,
            domain_label=domain_label,
            domain_id=domain_id,
            table_label=table_label,
            table_id=table_meta.table_id,
            source_id=table_meta.source_id,
            id_column=id_col,
            pk_columns=user_pks,
            catalog_name=table_meta.catalog_name,
            schema_name=table_meta.schema_name,
            table_name=logical_table,
            query_name=names.table_row(table_meta.table_id, "sql").name,
            properties=props,
            physical_properties=phys_props,
            native_filter_columns=nf_cols,
            parameters=ctx_typed.parameters.get(table_meta.table_id, ()),
            parameter_names=tuple(ctx_typed.parameter_names.get(table_meta.table_id, {}).items()),
            physical_table_name=physical_table_name,
            map_properties=map_props,
            property_types=tuple(
                (_published_property(ctx_typed, table_meta.table_id, c), data_type)
                for c, data_type in col_list
                if (table_meta.table_id, c) not in _gov_obj
            ),
            key_columns=tuple(
                ctx_typed.physical_to_sql.get((table_meta.table_id, c), c) for c in user_pks
            )
            if len(user_pks) > 1
            else (),
            key_readable=key_readable,
            alias=table_meta.display_name,
            registered_table_name=_strip_domain_prefix(table_meta.original_table_name, domain_id),
            property_aliases=tuple(
                (_published_property(ctx_typed, table_meta.table_id, c), alias)
                for c in col_names
                if (table_meta.table_id, c) not in _gov_obj
                and (alias := ctx_typed.column_aliases.get((table_meta.table_id, c)))
            ),
        )

        if domain_label:
            domains.setdefault(domain_label, []).append(table_meta.type_name)
        nodes_by_table.setdefault(table_label, []).append(table_meta.type_name)


def _upper_snake(text: str) -> str:  # REQ-1586
    """Normalise a nominated label to the UPPER_SNAKE form every Cypher relationship type takes."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]+", "_", spaced)).strip("_").upper()


def junction_rel_type(via: JunctionMapping) -> str:  # REQ-1586
    """The Cypher type name of a junction-backed edge, from its nominated source.

    One of three nominations, upper-snake-cased: ``column`` takes the discriminator value the edge
    is pinned to, ``table`` takes the junction table's own name, ``fixed`` takes the cypher_alias
    declared on the relationship row. The registry CHECK constraints guarantee the nominated source
    is present, so an unknown or empty nomination is a declaration that never should have been
    stored, not something to name around.
    """
    if via.label_source == "column":
        if via.type_value is None:
            raise ValueError(f"Junction on {via.table_name!r} nominates a column with no value")
        return _upper_snake(via.type_value)
    if via.label_source == "table":
        return _upper_snake(via.table_name)
    if via.label_source == "fixed":
        return _upper_snake(via.label_fixed)
    raise ValueError(f"Junction on {via.table_name!r} has no label source nomination")


def _junction_mapping(
    via: "JunctionMeta | None",
    column_types: "dict[str, str]",
    number_columns: "set[tuple[int, str]]",
) -> JunctionMapping | None:  # REQ-1586
    """Convert a compiler JunctionMeta into the Cypher-side JunctionMapping (``column_types``: the
    junction table's columns' data types, by column; ``number_columns``: ``ctx.number_columns``)."""
    if via is None:
        return None
    return JunctionMapping(
        catalog_name=via.table.catalog_name,
        schema_name=via.table.schema_name,
        table_name=via.table.table_name,
        type_name=via.table.type_name,
        source_columns=via.source_columns,
        target_columns=via.target_columns,
        source_types=via.source_types,
        target_types=via.target_types,
        type_column=via.type_column,
        type_value=via.type_value,
        attributes=dict(via.attributes),
        attribute_types=tuple(
            (prop, column_types[col]) for prop, col in via.attributes if col in column_types
        ),
        number_attributes=frozenset(
            prop
            for prop, col in via.attributes
            if (via.table.table_id, col.lower()) in number_columns
        ),
        type_attribute=via.type_attribute,
        label_source=via.label_source,
        label_fixed=via.label_fixed,
        registered_table_name=via.table.original_table_name,
    )


def _build_relationship_mappings(
    ctx_typed: "CompilationContext",
    relationships: dict[str, RelationshipMapping],
) -> dict[str, list[RelationshipMapping]]:
    """Populate relationships from ctx joins; return aliases dict."""
    names = _names_table.context_names(ctx_typed)
    aliases: dict[str, list[RelationshipMapping]] = {}
    for (source_type_name, gql_field_name), join_meta in ctx_typed.joins.items():
        if getattr(join_meta, "disable_cypher", False):
            continue
        cypher_alias = getattr(join_meta, "cypher_alias", None)
        cardinality = getattr(join_meta, "cardinality", None)
        _via_meta = getattr(join_meta, "via", None)
        via = _junction_mapping(
            _via_meta,
            dict(ctx_typed.aggregate_columns.get(_via_meta.table.table_id, []))
            if _via_meta is not None
            else {},
            ctx_typed.number_columns,
        )
        # REQ-467: the edge's type is the names table's (REQ-194): a junction edge named by its
        # nomination (REQ-1586), any other by its alias or its field.
        rel_type = names.object_name(
            "relationship", f"{source_type_name}.{gql_field_name}", "cypher_rel_type"
        )
        src_json_key = getattr(join_meta, "source_json_key", None)
        _base_source_expr = getattr(join_meta, "source_expr", None)
        source_expr = (
            json_key_side(join_meta.source_column, src_json_key)
            if src_json_key and _base_source_expr is None
            else _base_source_expr
        )
        rm = RelationshipMapping(
            rel_type=rel_type,
            source_label=source_type_name,
            target_label=join_meta.target.type_name,
            join_source_column=join_meta.source_column,
            join_target_column=join_meta.target_column,
            field_name=gql_field_name,
            alias=cypher_alias,
            source_constant=getattr(join_meta, "source_constant", None),
            source_expr=source_expr,
            target_expr=getattr(join_meta, "target_expr", None),
            many=(cardinality == "one-to-many"),
            via=via,
            registered=join_meta.registered,
            relation_kind=join_meta.relation_kind,
        )
        rel_key = f"{rel_type}::{source_type_name}→{join_meta.target.type_name}"
        relationships[rel_key] = rm
        aliases.setdefault(rel_type, []).append(rm)
    return aliases


def _via_type_name(raw_table_name: str, domain_id: str | None) -> str:  # REQ-1586
    """The node type name a table occupies — the same composition _make_traversal_node uses."""
    table_label = _apply_cql_label(_strip_domain_prefix(raw_table_name, domain_id))
    domain_label = _apply_cql_label(domain_id) if domain_id else None
    return f"{domain_label}_{table_label}" if domain_label else table_label


def _registered_type(all_column_types: dict, table_id: int, column: str) -> str:  # REQ-1586
    """``column``'s registered data type in table ``table_id``; a column the registry does not
    list is a relationship declared on a column that is not registered, and is refused."""
    for meta in all_column_types.get(table_id, []):
        if meta.column_name == column:
            return meta.data_type
    raise ValueError(f"table {table_id} registers no column {column!r} a junction pairs")


def _pair_types(  # REQ-1586
    all_column_types: dict,
    via_id: int,
    junction_keys: tuple[str, ...],
    end_id: int,
    end_column: str,
) -> tuple[tuple[str, str], ...]:
    """Each (junction column type, end key column type) pair, positionally as the joins pair them;
    keys of unequal length are a malformed declaration and are refused."""
    return tuple(
        (
            _registered_type(all_column_types, via_id, v),
            _registered_type(all_column_types, end_id, e),
        )
        for v, e in zip(junction_keys, key_list(end_column), strict=True)
    )


def _junction_from_rel_dict(  # REQ-1586
    rel: dict,
    all_tables_by_id: dict[int, dict],
    all_column_types: dict,
    source_catalogs: dict[str, str] | None,
    served_columns: "dict[int, list[tuple[str, str]]]",
) -> JunctionMapping | None:
    """Build a JunctionMapping from a raw relationship row on the cross-domain traversal path.
    ``served_columns``: the columns the role is served of each table, by table id
    (``CompilationContext.aggregate_columns``): the junction's attributes are those of them that
    are no key, as they are on a relationship within the role's domains (REQ-1132)."""
    from graphql import GraphQLFloat

    from provisa.compiler.naming import source_to_catalog as _s2c
    from provisa.compiler.type_map import registered_graphql_type

    via_id = rel.get("via_table_id")
    if not via_id:
        return None
    via_table = all_tables_by_id[via_id]
    via_source_id = via_table["source_id"]
    via_domain_id = via_table.get("domain_id") or None
    src_keys = key_list(rel["via_source_column"])
    tgt_keys = key_list(rel["via_target_column"])
    keys = {*src_keys, *tgt_keys}
    type_column = rel.get("via_type_column") or None
    if type_column:
        keys.add(type_column)
    served = {c for c, _ in served_columns.get(via_id, [])}
    attributes = [
        c
        for c in all_column_types.get(via_id, [])
        if c.column_name in served and c.column_name not in keys
    ]
    return JunctionMapping(
        catalog_name=(source_catalogs or {}).get(via_source_id) or _s2c(via_source_id),
        schema_name=via_table["schema_name"],
        table_name=_strip_domain_prefix(via_table["table_name"], via_domain_id),
        type_name=_via_type_name(via_table["table_name"], via_domain_id),
        source_columns=src_keys,
        target_columns=tgt_keys,
        source_types=_pair_types(
            all_column_types, via_id, src_keys, rel["source_table_id"], rel["source_column"]
        ),
        target_types=_pair_types(
            all_column_types, via_id, tgt_keys, rel["target_table_id"], rel["target_column"]
        ),
        type_column=type_column,
        type_value=rel.get("via_type_value") or None,
        attributes={_apply_cql_property(c.column_name): c.column_name for c in attributes},
        attribute_types=tuple(
            (_apply_cql_property(c.column_name), c.data_type) for c in attributes
        ),
        number_attributes=frozenset(
            _apply_cql_property(c.column_name)
            for c in attributes
            if registered_graphql_type(c.data_type, c.subtype) is GraphQLFloat
        ),
        # A type column the role is not served is no property of the relationship.
        type_attribute=_apply_cql_property(type_column) if type_column in served else None,
        label_source=rel["via_label_source"],
        label_fixed=rel.get("alias") or "",
    )


def _make_traversal_node(
    tgt_id: int,
    tgt_table: dict,
    key: tuple[str, ...],
    registered: dict[str, str],
    source_catalogs: dict[str, str] | None,
) -> NodeMapping:
    """Build a traversal_only NodeMapping for a cross-domain target table.

    The role is served no column of it: a table it is served any of is in its compilation, and so
    already a node. The node names the columns a hop joins on (``key``), each with its type
    (``registered``: the table's column types, by name), and no other (REQ-442, REQ-1132)."""
    from provisa.compiler.naming import source_to_catalog as _s2c

    tgt_domain_id = tgt_table.get("domain_id") or None
    tgt_domain_label = _apply_cql_label(tgt_domain_id) if tgt_domain_id else None
    tgt_raw_name = tgt_table["table_name"]
    tgt_table_label = _apply_cql_label(_strip_domain_prefix(tgt_raw_name, tgt_domain_id))
    tgt_logical = _strip_domain_prefix(tgt_raw_name, tgt_domain_id)
    tgt_type_name = f"{tgt_domain_label}_{tgt_table_label}" if tgt_domain_label else tgt_table_label
    tgt_cypher_label = (
        f"{tgt_domain_label}:{tgt_table_label}" if tgt_domain_label else tgt_table_label
    )
    tgt_source_id = tgt_table.get("source_id")
    if not tgt_source_id:
        raise ValueError(f"Target table {tgt_type_name!r} missing source_id")
    tgt_schema = tgt_table.get("schema_name")
    if not tgt_schema:
        raise ValueError(f"Target table {tgt_type_name!r} missing schema_name")
    tgt_catalog = (source_catalogs or {}).get(tgt_source_id) or (
        _s2c(tgt_source_id) if tgt_source_id else ""
    )
    node = NodeMapping(
        label=tgt_cypher_label,
        type_name=tgt_type_name,
        domain_label=tgt_domain_label,
        domain_id=tgt_domain_id,
        table_label=tgt_table_label,
        table_id=tgt_id,
        source_id=tgt_source_id,
        id_column="",  # named below, once its columns are
        pk_columns=[],
        catalog_name=tgt_catalog,
        schema_name=tgt_schema,
        table_name=tgt_logical,
        properties={},
        traversal_only=True,
        # It is joined on, never read: no row of the table can be named by its key to this role.
        key_readable=False,
        alias=tgt_table.get("alias") or "",
    )
    _name_join_key(node, tgt_table, key, registered)
    sql_names = dict(zip(node.physical_properties.values(), node.properties.values(), strict=True))
    node.id_column = sql_names[_resolve_id_column(tgt_type_name, list(key), {}, [])]
    return node


def _name_join_key(
    node: NodeMapping, table: dict, key: tuple[str, ...], registered: dict[str, str]
) -> None:
    """Give a traversal-only node the columns one more hop joins on, each by its alias when it
    has one, as it is published elsewhere, with the type it is registered as."""
    from provisa.compiler.naming import apply_sql_name

    aliases = {c["column_name"]: c["alias"] for c in table.get("columns", []) if c.get("alias")}
    for column in key:
        alias = aliases.get(column)
        prop = alias or _apply_cql_property(column)
        if prop in node.properties:
            continue
        node.properties[prop] = alias or apply_sql_name(column)
        node.physical_properties[prop] = column
        node.property_types = (*node.property_types, (prop, registered[column]))
        if alias:
            node.property_aliases = (*node.property_aliases, (alias, alias))


def _far_key(
    declared: str, table_id: int, all_column_types: dict
) -> tuple[tuple[str, ...], dict[str, str]]:
    """The key a relationship joins table ``table_id`` on, with the table's registered column
    types by name. The key is empty where a column of it is not registered: such a relationship
    joins nothing (REQ-2400: one is refused when it is saved; a stored one whose column was
    dropped since is flagged for review), so no node is reached by it."""
    registered = {c.column_name: c.data_type for c in all_column_types.get(table_id, [])}
    key = key_list(declared)
    return (key if set(key) <= set(registered) else ()), registered


def _add_cross_domain_nodes(
    all_tables: list[dict],
    all_relationships: list[dict],
    all_column_types: dict,
    source_catalogs: dict[str, str] | None,
    nodes: dict[str, NodeMapping],
    relationships: dict[str, RelationshipMapping],
    domains: dict[str, list[str]],
    nodes_by_table: dict[str, list[str]],
    aliases: dict[str, list[RelationshipMapping]],
    served_columns: "dict[int, list[tuple[str, str]]]",
) -> None:
    """Add cross-domain traversal-only nodes reachable via all_relationships, each naming the
    columns its relationships join on (:func:`_make_traversal_node`). Mutates all dicts.
    ``served_columns``: see :func:`_junction_from_rel_dict`."""
    table_id_to_type: dict[int, str] = {nm.table_id: tn for tn, nm in nodes.items()}
    all_tables_by_id: dict[int, dict] = {t["id"]: t for t in all_tables}
    owned_ids: set[int] = set(table_id_to_type)

    for rel in all_relationships:
        if rel.get("disable_cypher"):
            continue
        src_id: int = rel["source_table_id"]
        tgt_id: int = rel["target_table_id"]
        src_type = table_id_to_type.get(src_id)
        if src_type is None or tgt_id in owned_ids:
            continue
        tgt_table = all_tables_by_id.get(tgt_id)
        if tgt_table is None:
            continue
        # REQ-1586: a junction-backed edge is untraversable without its junction table.
        if rel.get("via_table_id") and rel["via_table_id"] not in all_tables_by_id:
            continue
        tgt_key, tgt_registered = _far_key(rel["target_column"], tgt_id, all_column_types)
        if not tgt_key:
            continue
        src_node = nodes[src_type]
        if src_node.traversal_only:
            # A hop leaving a traversal-only node joins on that node's own side of the key.
            src_key, src_registered = _far_key(rel["source_column"], src_id, all_column_types)
            if not src_key:
                continue
            _name_join_key(src_node, all_tables_by_id[src_id], src_key, src_registered)

        tgt_domain_id = tgt_table.get("domain_id") or None
        tgt_domain_label = _apply_cql_label(tgt_domain_id) if tgt_domain_id else None
        tgt_raw_name = tgt_table["table_name"]
        tgt_table_label = _apply_cql_label(_strip_domain_prefix(tgt_raw_name, tgt_domain_id))
        tgt_type_name = (
            f"{tgt_domain_label}_{tgt_table_label}" if tgt_domain_label else tgt_table_label
        )

        if tgt_type_name not in nodes:
            node = _make_traversal_node(tgt_id, tgt_table, tgt_key, tgt_registered, source_catalogs)
            nodes[tgt_type_name] = node
            if tgt_domain_label:
                domains.setdefault(tgt_domain_label, []).append(tgt_type_name)
            nodes_by_table.setdefault(tgt_table_label, []).append(tgt_type_name)
            owned_ids.add(tgt_id)
            table_id_to_type[tgt_id] = tgt_type_name

        cypher_alias = rel.get("alias") or rel.get("computed_cypher_alias")
        rel_cardinality = rel.get("cardinality")
        xvia = _junction_from_rel_dict(
            rel, all_tables_by_id, all_column_types, source_catalogs, served_columns
        )
        rel_type = (  # REQ-1586: the nomination names a junction edge
            junction_rel_type(xvia)
            if xvia is not None
            else (
                cypher_alias
                if cypher_alias
                else _to_rel_type(rel.get("graphql_alias") or tgt_raw_name, rel_cardinality)
            )
        )
        rel_key = f"{rel_type}::{src_type}→{tgt_type_name}"
        if rel_key not in relationships:
            _src_json_key = rel.get("source_json_key")
            _xsource_expr = (
                json_key_side(rel["source_column"], _src_json_key) if _src_json_key else None
            )
            xrel = RelationshipMapping(
                rel_type=rel_type,
                source_label=src_type,
                target_label=tgt_type_name,
                join_source_column=rel["source_column"],
                join_target_column=rel["target_column"],
                field_name=rel.get("graphql_alias") or "",
                alias=cypher_alias,
                source_expr=_xsource_expr,
                many=(rel_cardinality == "one-to-many"),
                via=xvia,
                registered=True,  # every row of all_relationships is a registered relationship
            )
            relationships[rel_key] = xrel
            aliases.setdefault(rel_type, []).append(xrel)


_ID_EXACT = {"id", "_id", "pk", "oid"}
_ID_SUFFIX = ("_id", "_pk", "_oid")
_ID_PREFIX = ("id_",)


def registered_key(type_name: str, table: dict, target_pk: dict[str, str]) -> list[str]:
    """The key of a registered table, by the registry's columns, whoever may read them: its primary
    key's columns, else the one column ``_resolve_id_column`` resolves. A parameter column is an
    argument and no key. A role's columns alone would resolve another key where it may not read
    this one, naming a subject by a column that tells no row from another."""
    columns = [c for c in table["columns"] if not c.get("native_filter_type")]
    primary = [c["column_name"] for c in columns if c.get("is_primary_key")]
    return primary or [
        _resolve_id_column(type_name, [c["column_name"] for c in columns], target_pk, [])
    ]


def _resolve_id_column(  # REQ-392, REQ-394
    type_name: str,
    col_names: list[str],
    target_pk: dict[str, str],
    user_pks: list[str] | None = None,
) -> str:
    """Return the primary-key column name for a node type.

    Resolution order (first match wins):
    0. User-designated PK columns (first entry if multiple).
    1. The column named in a JoinMeta.target_column — only set for many-to-one/one-to-one
       joins, where the target column is the actual PK of the target table.
    2. Exact match against known id names: id, _id, pk, oid.
    3. Single column ending in _id / _pk / _oid (unambiguous).
    4. Single column starting with id_.
    5. First column in the column list.

    A table with no column to resolve one from is refused, naming it: its node has no identity,
    and none is invented for it.
    """
    # 0. User-designated PK
    if user_pks:
        return user_pks[0]

    # 1. Explicit join target — only populated for many-to-one/one-to-one cardinality, so
    # target_column is the actual PK (not a FK from a one-to-many join).
    if type_name in target_pk:
        return target_pk[type_name]

    # 2. Exact known names
    for col in col_names:
        if col.lower() in _ID_EXACT:
            return col

    # 3. Unambiguous suffix match
    suffix_matches = [c for c in col_names if c.lower().endswith(_ID_SUFFIX)]
    if len(suffix_matches) == 1:
        return suffix_matches[0]

    # 4. Unambiguous prefix match
    prefix_matches = [c for c in col_names if c.lower().startswith(_ID_PREFIX)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]

    # 5. First column
    if col_names:
        return col_names[0]

    raise ValueError(f"{type_name!r} has no column to identify its rows by: it is no graph node")


def _to_rel_type(field_name: str, cardinality: str | None = None) -> str:
    """Convert a camelCase or snake_case GraphQL field name to a verb-prefixed UPPER_SNAKE relationship type.

    many-to-one → IS_ prefix (e.g. animalBreed → IS_ANIMAL_BREED)
    one-to-many / unknown → HAS_ prefix (e.g. tableColumns → HAS_TABLE_COLUMNS, _queries → HAS_QUERIES)
    """
    s = re.sub(r"([a-z])([A-Z])", r"\1_\2", field_name).upper().lstrip("_")
    prefix = "IS_" if cardinality in ("many-to-one", "one-to-one") else "HAS_"
    return f"{prefix}{s}"


def _domain_initials(domain_id: str) -> str:
    """Return lowercase initials of a domain_id (first letter of each word segment).

    "sales_analytics" → "sa", "human-resources" → "hr"
    """
    parts = re.split(r"[^a-zA-Z0-9]+", domain_id)
    return "".join(p[0] for p in parts if p and p[0].isalpha()).lower()


def _strip_domain_prefix(table_name: str, domain_id: str | None) -> str:
    """Strip domain initials prefix from table_name, returning the raw (lowercase) logical name.

    "sa_orders"  (domain "sales_analytics", initials "sa") → "orders"
    "orders"     (no domain or no matching prefix)          → "orders"
    """
    if domain_id:
        prefix = _domain_initials(domain_id) + "_"
        if table_name.lower().startswith(prefix):
            return table_name[len(prefix) :]
    return table_name


def _table_label_from_table_name(table_name: str, domain_id: str | None) -> str:  # pyright: ignore[reportUnusedFunction]
    """Derive PascalCase table label by stripping domain initials prefix.

    "sa_orders"  (domain "sales_analytics", initials "sa") → "Orders"
    "orders"     (no domain or no matching prefix)          → "Orders"
    """
    if domain_id:
        prefix = _domain_initials(domain_id) + "_"
        if table_name.lower().startswith(prefix):
            table_name = table_name[len(prefix) :]
    return _apply_cql_label(table_name)


# ---------------------------------------------------------------------------
# Backward-compat aliases (REQ-398)
# ---------------------------------------------------------------------------

#: Alias for NodeMapping — the public name used in /data/graph-schema context.
NodeLabel = NodeMapping


def build_label_map(node_labels: list[NodeMapping]) -> dict[str, NodeMapping]:
    """Build a label → NodeMapping index from a list of node labels (REQ-398)."""
    return {n.label: n for n in node_labels}
