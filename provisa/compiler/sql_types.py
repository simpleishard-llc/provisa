# Copyright (c) 2026 Kenneth Stott
# Canary: b33068e1-9915-4246-8b7a-99769cf3eea5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Compiler IR dataclasses for sql_gen (REQ-009, REQ-066).

Physical table/join metadata, compilation context, and compiled-query result.
Extracted from sql_gen.py; pure data structures, no compilation logic.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

import sqlglot.expressions as exp

from provisa.compiler.naming import model_table_name
from provisa.compiler.object_columns import ServedObject
from provisa.core.ir_types import to_ir

if TYPE_CHECKING:
    from provisa.compiler.drifted_columns import Drifted, DriftedColumns
    from provisa.compiler.native_nested import NestedColumns
    from provisa.compiler.native_subtype import RegisteredColumns, SubtypeColumns
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core.parameters import ParameterFact


# Protocol mirroring schema_gen._TableInfo — avoids a circular import while
# giving pyright full attribute visibility on the visible-table objects.
class _TableInfoProto(Protocol):
    table_id: int
    field_name: str
    type_name: str
    domain_id: str
    source_id: str
    schema_name: str
    table_name: str
    visible_columns: list[dict]
    column_metadata: dict[str, ColumnMetadata]
    native_filter_columns: list[dict]
    alias: str | None
    metrics: list[dict]  # REQ-1319: role-visible single-table metrics for this table
    write_ops: frozenset[str]  # REQ-209: the operations the table's source takes
    write_limit: str | None  # REQ-2272: the kind of table a refused write names (its format)
    gql_convention_override: str | None  # the table's own GraphQL convention; None: the active one
    root_fields: dict[str, str]  # REQ-194, REQ-627: Hasura custom root field -> its name


# --- Compilation context (built from SchemaInput alongside schema) ---


@dataclass(frozen=True)
class TableMeta:
    """Physical table metadata for a GraphQL root query field."""

    table_id: int
    field_name: str  # snake_case GraphQL field name
    type_name: str  # PascalCase GraphQL type name
    source_id: str
    catalog_name: str  # the engine catalog name (source_id with hyphens → underscores)
    schema_name: str
    table_name: str  # post-alias physical name (e.g. "registered_tables_meta")
    domain_id: str = ""  # semantic domain name (as JDBC clients see it)
    source_type: str = ""  # source type string (e.g. "iceberg", "postgresql") for time-travel
    original_table_name: str = ""  # pre-alias name (e.g. "registered_tables"); empty if no alias
    display_name: str = ""  # user-visible name (DB alias); empty → derived from field_name
    # REQ-194, REQ-467: the table's own GraphQL convention (its root-field variants' spelling);
    # None: the active convention (naming.active_gql_convention).
    gql_convention: str | None = None
    # REQ-194, REQ-627: the custom root fields Hasura set for the table (Table.root_fields), as
    # (kind, name) pairs, served under their names when the table is in a Hasura preset.
    root_fields: tuple[tuple[str, str], ...] = ()
    # REQ-039, REQ-1366: the table's physical ``schema.table`` names another table of the model
    # (a domain's SQL name ranks above it: stage2.relation_names) or none, so a statement compiled
    # for it names it by its catalog-physical name (sql_nodes.table_node).
    named_by_catalog: bool = False

    @property
    def path_name(self) -> str:  # REQ-256, REQ-2281
        """The name REST and JSON:API address the table by (``/<domain>/<name>``) and JSON:API types
        its resources with: its alias, else its registered name (:func:`naming.model_table_name`),
        as the role's path map names it (``schema_gen.build_table_path_map``)."""
        return model_table_name(self.original_table_name or self.table_name, self.display_name)


def extracts_paths(source_type: str, table: str) -> bool:  # REQ-151, REQ-152
    """Whether a path column of ``table``, on a source of ``source_type``, is served as the
    extraction from its JSON column (a SQL database) rather than by its name (a source whose
    connector resolves the path), as the type declares (its descriptor's ``path_columns``).
    A table whose source type is not known, or declares neither, cannot say which, and is
    refused."""
    from provisa.core.source_registry import PATHS_EXTRACTED, path_columns

    if not source_type:
        raise ValueError(
            f"table {table!r} registers a column at a path, and its source's type is not known: "
            "a path column is served by its name or extracted from its JSON column by the type"
        )
    served = path_columns(source_type)
    if served is None:
        raise ValueError(
            f"table {table!r} registers a column at a path, and its source's type "
            f"{source_type!r} serves no path column: its connector neither resolves the path nor "
            "holds the document in a JSON column it is extracted from"
        )
    return served == PATHS_EXTRACTED


def stored_path(column: str, path: str) -> tuple[str, list[str]]:  # REQ-151, REQ-152
    """The JSON column and the keys into it a path column registered as ``column`` at ``path``
    reads, on a SQL database: ``source.key...`` reads ``source``; a one-key path reads that key
    of the column itself (the column is the JSON column, exposed under its alias)."""
    first, *keys = path.split(".")
    return (column, [first]) if not keys else (first, keys)


def key_list(stored: str) -> tuple[str, ...]:
    """REQ-1586: split a stored key declaration into its ordered columns.

    A junction end and the relationship end it pairs with are each declared as a comma-separated
    ordered list, so a composite foreign key is mapped by listing its columns in order. A
    single-column end is the same declaration with one entry.
    """
    return tuple(part.strip() for part in stored.split(",") if part.strip())


@dataclass(frozen=True)
class JunctionMeta:
    """REQ-1586: the associative table a junction-backed relationship traverses through.

    ``source_columns``/``target_columns`` are the junction's own two foreign keys, each an ordered
    list of one or more columns, paired positionally against the relationship's own source and
    target key lists. ``type_column``/``type_value``
    discriminate a junction that carries several relationship types. ``attributes`` maps exposed
    property name to physical column for every junction column that is not one of those keys;
    those are the relationship's attributes.
    """

    table: TableMeta
    source_columns: tuple[str, ...]
    target_columns: tuple[str, ...]
    #: Each source pair's two data types, positionally with ``source_columns``: (the junction
    #: column's, the relationship's source key column's). A pair whose types are not implicitly
    #: coercible is joined with a CAST, as a foreign-key join is (sql_rewrite.join_equality).
    source_types: tuple[tuple[str, str], ...]
    #: Each target pair's two data types, positionally with ``target_columns``: (the junction
    #: column's, the relationship's target key column's).
    target_types: tuple[tuple[str, str], ...]
    type_column: str | None = None
    type_value: str | None = None
    attributes: tuple[tuple[str, str], ...] = ()
    #: The type column's exposed name: what a row's own type is read as (r.relType) where a hop
    #: reads every row of the junction, whatever its type.
    type_attribute: str | None = None
    # REQ-1586: which nomination names the exposed type — "column", "table" or "fixed".
    label_source: str = ""
    label_fixed: str = ""  # the cypher_alias, carried here so "fixed" can be resolved standalone


#: REQ-913: the name of the hole a computed join side (``JoinMeta.source_expr``/``target_expr``)
#: has for its table's alias: the table of each of its columns is ``Placeholder(ALIAS_HOLE)``.
ALIAS_HOLE = "alias"


def hole_column(name: str) -> exp.Column:
    """The column ``name``, double-quoted, of the table a computed join side is read under."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=True), table=exp.Placeholder(this=ALIAS_HOLE)
    )


def json_key_side(column: str, key: str) -> exp.Expr:
    """``JSON_EXTRACT_SCALAR(<hole>."column", '$.key')``: a join side reading ``key`` of the JSON
    object in ``column``, built as the postgres reader builds the call."""
    return exp.func(
        "JSON_EXTRACT_SCALAR",
        hole_column(column),
        exp.Literal.string(f"$.{key}"),
        dialect="postgres",
    )


def _is_hole(node: exp.Expr) -> bool:
    return isinstance(node, exp.Placeholder) and node.name == ALIAS_HOLE


def fill_alias(side: exp.Expr, alias: str, *, quoted: bool = True) -> exp.Expr:
    """A copy of the computed join side ``side`` with its alias hole filled by ``alias``.

    ``exp.replace_placeholders`` was considered: it puts the one node it is given in every hole,
    so a side reading two columns would share one identifier between two parents; this transform
    makes a new identifier per hole."""
    return side.transform(
        lambda node: exp.to_identifier(alias, quoted=quoted) if _is_hole(node) else node
    )


def reads_alias(side: exp.Expr) -> bool:
    """Whether the computed join side ``side`` reads a column of its table (has an alias hole);
    a side reading none is a constant (HAS_TABLE's (domain, name) pair)."""
    return any(_is_hole(node) for node in side.find_all(exp.Placeholder))


@dataclass(frozen=True)
class JoinMeta:
    """Join metadata for a relationship field on a GraphQL type."""

    source_column: str
    target_column: str
    source_column_type: str  # the engine data type (e.g. "integer", "varchar")
    target_column_type: str  # the engine data type on target side
    target: TableMeta
    cardinality: str  # "many-to-one", "one-to-many", or "one-to-one"
    cypher_alias: str | None = None  # Cypher rel type override (e.g. OPENED_BY)
    disable_cypher: bool = False  # when True, suppress this edge in the Cypher graph
    source_constant: int | str | None = (
        None  # when set, use as literal join value instead of source column
    )
    source_json_key: str | None = None  # when set, extract key from JSON object column via ->>'key'
    #: REQ-913: when set, the source side as an expression tree whose columns name their table
    #: by the alias hole (:func:`hole_column`), filled per use by :func:`fill_alias`.
    source_expr: exp.Expr | None = None
    #: REQ-913: the target side likewise, its hole filled with the join's alias.
    target_expr: exp.Expr | None = None
    default_limit: int | None = None  # when set, wrap join target in a LIMIT subquery
    via: "JunctionMeta | None" = None  # REQ-1586: set on a junction-backed edge, None on FK/PK
    #: REQ-1586: True where a registered relationship row declares this join; False on a
    #: synthetic one (HAS_TABLE, an ops link), which no relationship of a table's own declares.
    registered: bool = False
    #: REQ-2371: the declaring relationship's kind (identity, lookup, hierarchical, related);
    #: None on a join no relationship row with a kind declares (a synthetic or generated one).
    relation_kind: str | None = None


@dataclass(frozen=True)
class WhereValues:
    """How a where's value names a column's value where it is not that value itself.

    ``labels``: a column a source enum types (REQ-221), its enum's values {GraphQL value name: the
    label it stands for}. ``money``: a money column (REQ-2171), declared a Float: its value is
    the amount, read as money's input of its digits (PostgreSQL compares money with no number).
    ``native_array``: a column natively PostgreSQL's array of a non-primitive element (REQ-2398,
    type_map.native_array_type), that type: its value is a list of its elements' texts."""

    labels: dict[str, str] | None = None
    money: bool = False
    native_array: str | None = None


@dataclass(frozen=True)
class UnservedEnd:  # REQ-440, REQ-443, REQ-444
    """A registered relationship between a table the role is served and one it is served no column
    of (``table``, its registry row), so it is followed on no surface: what a refused hop along it
    is told by. Only a table the role is described, as its neighbour, is one (REQ-1132)."""

    relationship: Mapping[str, Any]
    table: Mapping[str, Any]
    #: The table's field name as it would be served, without its domain's prefix: its label's.
    field_name: str


@dataclass(frozen=True)
class LeftOut:  # REQ-2426
    """A relationship a statement names that is left out for its reader, who cannot read its
    target (REQ-2426, amended 2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE). ``said``
    is the name the statement wrote for it; ``target_table_id`` the hidden table, held server-side
    only and never told the reader."""

    relationship_id: str
    said: str
    target_table_id: int


@dataclass(frozen=True)
class RegisteredTable:  # REQ-1366
    """A registered table, served to the role or not, as a statement names it by its stored names
    (its domain and physical schema, its stored pre-alias table name) and where the engine reads
    it: its catalog, physical schema and physical relation (a view the physical table map names
    for it, compiler.schema_types.physical_table_name), and the source that holds it, which a
    statement reading it is routed by (stage2.extract_sources)."""

    table_id: int
    domain_id: str
    schema: str
    table: str
    catalog: str
    physical: str
    source_id: str


@dataclass
class CompilationContext:
    """Maps GraphQL names to physical table/join metadata."""

    # REQ-1942: why every statement compiled for this environment is refused (a Test (fake)
    # environment showing a sensitive column with no fake); None when it serves.
    refusal: str | None = None
    # REQ-2074: the role this context is built for, and per table the operations its source takes.
    # The schema offers a mutation only where both the source takes it and the role holds a grant
    # for it; these say which of the two an absent one lacks.
    role_id: str | None = None
    # REQ-2171 (JSON FORM SETTINGS): SchemaInput.exact_decimals, which the schema beside this context
    # declares. Every column a statement compiled here answers carries it (ColumnRef.exact_decimals),
    # and a relationship's JSON is built to it, so one answer is in one form throughout.
    exact_decimals: bool = False
    write_ops: dict[int, frozenset[str]] = field(default_factory=dict)
    # REQ-2272: per table whose format decides its writes, the kind of table a refusal names.
    write_limits: dict[int, str] = field(default_factory=dict)
    # REQ-1942: per table with kept mutations (a Reversible environment), its change log's
    # address and primary key columns.
    kept: dict[int, tuple[tuple[str, ...], list[str]]] = field(default_factory=dict)

    # Root query field_name → TableMeta
    tables: dict[str, TableMeta] = field(default_factory=dict)
    # REQ-1366: every registered table, the role's or not (compiler.context._registry). Governance
    # names a rule's tables among all of them (stage2.rule_table_names), so the lowering ranks a
    # name among the same tables (stage2.context_relation_names) and lowers a table outside the
    # role's surface that a rule reads to its own physical relation, never to a served table the
    # same text is the physical name of, nor as written.
    registry: tuple[RegisteredTable, ...] = ()
    # REQ-1132: each name of a system domain's table the role holds no capability for -> the domain.
    missing_capability: dict[str, str] = field(default_factory=dict)
    # REQ-1132: each name of a table the role can only list -> the table.
    listed_only: dict[str, str] = field(default_factory=dict)
    # REQ-444: the registered relationships no surface follows, the role being served one end only.
    unserved_ends: list[UnservedEnd] = field(default_factory=list)
    # REQ-2426: (source type name, GraphQL field) -> (relationship id, target table id) of each
    # relationship from a table the role is served whose target (or junction) it cannot read. A
    # statement naming one has it left out (compiler.left_out), never refused for it.
    left_out_fields: dict[tuple[str, str], tuple[str, int]] = field(default_factory=dict)
    # (source_type_name, relationship_field_name) → JoinMeta
    joins: dict[tuple[str, str], JoinMeta] = field(default_factory=dict)
    # REQ-1908: (schema, physical table) lowercased → {column lowercased: (epoch unit, data_type)}
    # for every registered temporal column its source stores as an epoch number.
    epoch_columns: dict[tuple[str, str], dict[str, tuple[str, str]]] = field(default_factory=dict)
    # REQ-1965: (schema, physical table) lowercased → {column lowercased: its hidden attributes}
    # for every registered column that is natively an array, a struct or a map at its source.
    nested_columns: "NestedColumns" = field(default_factory=dict)
    # REQ-2320: the registered columns whose type at their source is no longer the recorded one,
    # keyed alike, and each (table id, metric) that reads one: every read of either is refused.
    drifted_columns: "DriftedColumns" = field(default_factory=dict)
    refused_metrics: "dict[tuple[int, str], Drifted]" = field(default_factory=dict)
    # REQ-2171: (schema, physical table) lowercased → {column lowercased: its subtype} for every
    # registered column whose subtype has semantics of its own (an inet, a range, a geometry).
    subtype_columns: "SubtypeColumns" = field(default_factory=dict)
    # REQ-2171: the stored names of every registered column of each table, keyed alike: which
    # relation an unqualified name is of. A table two sources hold with other columns has none.
    registered_columns: "RegisteredColumns" = field(default_factory=dict)
    # REQ-2171: the registered columns of a subtype held as text, read through its read form.
    read_columns: "SubtypeColumns" = field(default_factory=dict)
    # REQ-2171: the registered timestamptz columns, which to_json is told it reads.
    instant_columns: "SubtypeColumns" = field(default_factory=dict)
    # REQ-1915: the tables replicated row by row on the bound engine (flagged, and the engine
    # cannot attach their source). A to-one relationship into one compiles to a JOIN.
    row_level_tables: frozenset[int] = frozenset()
    # table_id → [(col_name, column_type)] for aggregate column metadata
    aggregate_columns: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    # REQ-2398: table_id → {col_name: its IR array type (``integer[]``)} for every typed array
    # column (REQ-1965's hidden attributes), the type a where's list compared with it is cast to.
    array_columns: dict[int, dict[str, str]] = field(default_factory=dict)
    # REQ-221, REQ-2171: table_id → {col_name: how a where's value names its value} for each
    # column whose where value is not the value itself (an enum's, a money's).
    where_values: dict[int, dict[str, WhereValues]] = field(default_factory=dict)
    # REQ-2398: the tables in the PostGraphile preset, whose filter combines by and / or / not.
    postgraphile_tables: frozenset[int] = frozenset()
    # table_id → user-designated PK column names (informational; empty = heuristic only)
    pk_columns: dict[int, list[str]] = field(default_factory=dict)
    # REQ-394: table_id → its key's columns in the graph, in key order, as the registry gives it
    # (compiler.node_key), whether the role is served them or not.
    node_keys: dict[int, tuple[str, ...]] = field(default_factory=dict)
    # REQ-2377: the tables with a PK column the role is not served, so their pk_columns is part of
    # the key and says nothing of what is unique.
    partial_keys: set[int] = field(default_factory=set)
    # REQ-1093: table_id → declared UNIQUE constraints [(name, [col, ...]), ...] (source-introspected)
    unique_constraints: dict[int, list[tuple[str, list[str]]]] = field(default_factory=dict)
    # (table_id, gql_field_name) → physical_column_name (only when they differ)
    exposed_to_physical: dict[tuple[int, str], str] = field(default_factory=dict)
    # (table_id, physical_column_name) → sql_exposed_name (alias direct, or apply_sql_name(phys))
    physical_to_sql: dict[tuple[int, str], str] = field(default_factory=dict)
    # (table_id, physical_column_name) → the name a column the role is not served is published
    # under: what a statement reads it by where it may (a relationship's join key, REQ-603).
    withheld_to_sql: dict[tuple[int, str], str] = field(default_factory=dict)
    # (table_id, physical_column_name) → the GraphQL field name the row type gives it (alias, or
    # the naming convention applied): the name an aggregate's result fields use too.
    physical_to_gql: dict[tuple[int, str], str] = field(default_factory=dict)
    # REQ-1385: (table_id, physical_column_name) → the column's alias, for a column that has one:
    # its model name, which a physical rename under the alias leaves as it was.
    column_aliases: dict[tuple[int, str], str] = field(default_factory=dict)
    # table_id → set of column names that require native API params (_nf_ prefix)
    native_filter_columns: dict[int, dict[str, str]] = field(default_factory=dict)
    # table_id → the table's parameters as its metadata states them (REQ-1986:
    # core.parameters.parameter_facts): name, type, kind, opaque or a real column, required. What
    # a reader that counts, profiles, samples or scans a table asks before reading it.
    parameters: dict[int, tuple[ParameterFact, ...]] = field(default_factory=dict)
    # table_id -> every name its parameters are bound under, lowercased, to the parameter column
    # (REQ-1986, core.parameters.parameter_names): its column, its own name, its alias. The one
    # map every front resolves a parameter name by.
    parameter_names: dict[int, dict[str, str]] = field(default_factory=dict)
    # table_id → {virtual_col_name → literal_value}
    virtual_columns: dict[int, dict[str, str]] = field(default_factory=dict)
    # table_id → {virtual_col_name → (key column, {key value → literal})}: a virtual column whose
    # value differs per row, answered by the row's key -- meta.registered_tables' table_query_name,
    # each registration's name as queried, by table id.
    row_virtual_columns: dict[int, dict[str, tuple[str, dict[int, str]]]] = field(
        default_factory=dict
    )
    # REQ-1867: (table_id, physical column name lowercased) for every registered column typed json
    # or jsonb: the only columns whose text is written as the JSON it holds.
    json_columns: set[tuple[int, str]] = field(default_factory=set)
    # REQ-1867: (table_id, physical column name lowercased) for every registered column typed an
    # integer: written as a JSON number, by its type.
    integer_columns: set[tuple[int, str]] = field(default_factory=set)
    # REQ-2171: (table_id, physical column name lowercased) for every registered column declared a
    # GraphQL Float (money, an unsized numeric): written as a JSON number, by its declared type.
    number_columns: set[tuple[int, str]] = field(default_factory=set)
    # REQ-1961: (table_id, physical column name lowercased) → the column's registered type, for
    # every registered column: what a ColumnRef carries as its data_type.
    column_types: dict[tuple[int, str], str] = field(default_factory=dict)
    # (table_id, col_name) pairs where the column is a GQL OBJECT stored as JSON
    gql_json_columns: set[tuple[int, str]] = field(default_factory=set)
    # REQ-1929: what the role is served of each of them it may read, by the same pair
    served_objects: dict[tuple[int, str], ServedObject] = field(default_factory=dict)
    # (table_id, col_name) pairs where the GQL OBJECT type is itself a governed (registered) table —
    # these columns are excluded from HOT materialization and must not appear in domain UNION branches
    gql_governed_object_cols: set[tuple[int, str]] = field(default_factory=set)
    # (table_id, col_name) pairs registered for a table but not held by the relation a statement
    # reads (graphql_remote.relation_columns): the SQL plane neither lists nor expands them
    columns_outside_relation: set[tuple[int, str]] = field(default_factory=set)
    # table_name → {gql_field_name: gql_selection_string} for undeclared graphql_remote OBJECT fields
    gql_remote_extra_selections: dict[str, dict[str, str]] = field(default_factory=dict)
    # REQ-1319: (table_id, metric_name) → inlined physical SQL aggregate expression, so the
    # aggregate compiler selects a metric exactly like a sum/avg column (same expansion the
    # raw-SQL pipeline applies via metric_expand).
    # REQ-1319, REQ-913: each metric's physical aggregate expression, copied at each use.
    metric_exprs: dict[tuple[int, str], Any] = field(default_factory=dict)
    # The lookups sql_rewrite derives from this context to lower a statement (its table names,
    # replacements, published columns), each kept with the stamp of the inputs it was derived
    # from and the SQL naming convention in force (sql_rewrite._derived). A context is built once
    # and read by every statement of its role; derived per statement, they were most of the
    # server time of a simple query.
    lowering_memo: dict[Any, tuple[Any, Any]] = field(
        default_factory=dict, repr=False, compare=False
    )
    _exact: "CompilationContext | None" = field(default=None, repr=False, compare=False)

    def with_exact_decimals(self) -> "CompilationContext":
        """This context with ``exact_decimals`` on, whatever the setting: for an answer that is not
        JSON but holds a relationship's JSON (a CSV or Parquet file, a gRPC message's text field),
        which carries a decimal's exact digits under either value. Made once and held."""
        if self.exact_decimals:
            return self
        if self._exact is None:
            self._exact = replace(self, exact_decimals=True)
        return self._exact

    def written(self, table_id: int, stored: str) -> str:  # REQ-039, REQ-040
        """The name a compiled read writes the column ``stored`` of table ``table_id`` by: the one
        it is published under, which is what its governed relation exposes it as and is never
        another column's; a virtual column, which is published under none, by its own."""
        key = (table_id, stored)
        if key in self.physical_to_sql:
            return self.physical_to_sql[key]
        return self.withheld_to_sql.get(key, stored)

    def rule_column_written(self, table_id: int, name: str) -> str:  # REQ-039, REQ-2131
        """The name a definition writes, to read the column a row rule of table ``table_id`` calls
        ``name``: a rule's name is the column stored under it, else the one published so
        (``rls.row_names``); one the table has no column by is given as it is."""
        from provisa.compiler.rls import row_names
        from provisa.compiler.sql_rewrite import published_columns

        held = [c for t, c in (*self.physical_to_sql, *self.withheld_to_sql) if t == table_id]
        names = row_names(held, published_columns(self).get(table_id, {}))
        stored = names.get(name, names.get(name.lower()))
        return name if stored is None else self.written(table_id, stored)

    def written_side(self, table_id: int, side: exp.Expr) -> exp.Expr:  # REQ-1586
        """``side``, a relationship's registered expression over table ``table_id``, with each
        column it names as :meth:`written`: ``side`` itself when each is so already, so a side
        many relationships share stays one tree (:func:`fill_alias` copies it at each use)."""
        if all(self.written(table_id, c.name) == c.name for c in side.find_all(exp.Column)):
            return side

        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and self.written(table_id, node.name) != node.name:
                named = exp.to_identifier(self.written(table_id, node.name), quoted=True)
                return exp.Column(this=named, table=node.args.get("table"))
            return node

        return side.transform(put)


# --- Compiled query result ---


# Asked for every column of every table each role's context is built from: a type is answered
# from the memo.
@functools.lru_cache(maxsize=1024)
def is_json_type(data_type: str | None) -> bool:
    """REQ-1867: a column type whose values are JSON -- PostgreSQL's json and jsonb, as a
    registration or an engine names them."""
    return data_type is not None and data_type.strip().lower() in ("json", "jsonb")


#: REQ-1867: the integer types, as a registration or an engine (PostgreSQL, DuckDB, Trino) names
#: them. A DECIMAL with no fraction is not one: it is written as a DECIMAL is.
_INTEGER_TYPES = frozenset(
    {
        "int2", "int4", "int8", "int16", "int32", "int64", "int128",
        "smallint", "integer", "int", "bigint", "tinyint", "hugeint",
        "utinyint", "usmallint", "uinteger", "ubigint", "uhugeint",
        "smallserial", "serial", "bigserial", "serial2", "serial4", "serial8",
    }
)  # fmt: skip


def registered_type(ctx: CompilationContext, table_id: int, physical: str) -> str | None:
    """REQ-1961: the registered type of ``physical`` in table ``table_id``. None for a name that
    is not a registered column of the table (a virtual column, ``__typename``): it has no
    registered type, which is what ColumnRef.data_type None states."""
    return ctx.column_types.get((table_id, physical.lower()))


@functools.lru_cache(maxsize=1024)
def is_integer_type(data_type: str | None) -> bool:
    """REQ-1867: a column type whose values are integers, written as JSON numbers by the type --
    not by how a reader represented the value (a DuckDB HUGEINT read through Arrow is a Decimal)."""
    return data_type is not None and data_type.strip().lower() in _INTEGER_TYPES


#: REQ-2282 (amended 2026-12-21): the text types -- varchar, char, text, string and clob, as a
#: registration or an engine spells them -- the only columns natural_language reaches from a term.
TEXT_TYPES = frozenset(
    {
        "varchar", "character varying", "nvarchar", "char", "character", "nchar", "bpchar",
        "text", "string", "clob",
    }
)  # fmt: skip


def _text_base(data_type: str) -> str:
    """``data_type`` without its length or precision, lower-cased: ``VARCHAR(255)`` is ``varchar``."""
    return data_type.split("(", 1)[0].strip().lower()


@functools.lru_cache(maxsize=1024)
def is_text_type(data_type: str | None) -> bool:
    """REQ-2282 (amended 2026-12-21): a column type whose values are text (:data:`TEXT_TYPES`).
    A column with no recorded type is not known to hold text."""
    return data_type is not None and _text_base(data_type) in TEXT_TYPES


# REQ-2281 (amended 2026-12-05): value-kind types -- date, time, timestamp, interval, numeric,
# decimal, float, double, real and money -- are never name or alias groundings.
_VALUE_KIND_TYPES = frozenset(
    {
        "date",
        "time",
        "timetz",
        "time with time zone",
        "time without time zone",
        "timestamp",
        "timestamptz",
        "timestamp with time zone",
        "timestamp without time zone",
        "interval",
        "numeric",
        "decimal",
        "float",
        "float4",
        "float8",
        "real",
        "double",
        "double precision",
        "money",
    }
)


@functools.lru_cache(maxsize=1024)
def is_value_kind_type(data_type: str | None) -> bool:
    """REQ-2281 (amended 2026-12-05): a column whose type is a date, time, timestamp, interval,
    numeric, decimal, float, double, real or money type -- never a name or alias grounding."""
    return data_type is not None and data_type.strip().lower() in _VALUE_KIND_TYPES


@dataclass(frozen=True)
class ColumnRef:
    """A column in the SELECT list with serialization metadata."""

    alias: str | None  # table alias ("t0") or None if no joins
    column: str  # physical column name
    field_name: str  # GraphQL field name
    nested_in: str | None  # relationship field name, or None for root
    cardinality: str | None = None  # "many-to-one", "one-to-many", "one-to-one", or None for root
    is_agg: bool = False  # True when emitted as ARRAY_AGG correlated subquery
    # REQ-1867: the value is JSON -- a column typed json or jsonb, or a relationship the statement
    # builds as one JSON value -- and is written as the object, array or scalar it holds. Any other
    # text is written as the string it is, even when it reads as JSON.
    json: bool = False
    # REQ-1867: the key paths ("items", "items.product") inside a JSON value whose strings are
    # JSON text the engine wrote: a nested relationship or declared object, which Trino's
    # json_format turns into text. Every other string inside the value is a string.
    json_text: frozenset[str] = frozenset()
    # REQ-2171: the key paths inside a JSON value whose strings are a decimal's digits an engine
    # wrote (a relationship's decimal, an array of them; "" the value itself), written as the number
    # of those digits where ``exact_decimals`` is off. A NaN or an infinity stays its string.
    json_decimals: frozenset[str] = frozenset()
    # REQ-2171 (JSON FORM SETTINGS): a decimal is written as the string of its exact digits; off, as
    # the JSON number of them. compile_query gives it to every column of a statement.
    exact_decimals: bool = False
    # REQ-2404: the value is JSON the engine builds from the statement compiled here, which an
    # answer is written of as it comes, never parsed (``json_encoders.plan_tuples``): "plain", or
    # "checked" where it holds what JSON may not carry (a stored json column's own text, a float),
    # which is looked for in it. None for any other value, a stored json column's included, and for
    # one holding an array whose strings are decimals the answer writes as numbers (REQ-2171).
    built: Literal["plain", "checked"] | None = None
    # REQ-1867: the column is typed an integer and is written as a JSON number, whatever a reader
    # represented its value as (a DuckDB HUGEINT read through Arrow is a Decimal).
    integer: bool = False
    # REQ-2171, REQ-1961: the column is declared a GraphQL Float (money, an unsized numeric) and is
    # written as a JSON number, whatever a reader represented its value as (a direct PostgreSQL
    # read of money is a Decimal). A sized numeric is declared a String and is never this.
    number: bool = False
    # REQ-1961: the registered type of the column, e.g. "numeric(18,2)". None when the column has
    # no registered type or the type is not known at compile time (an expression, a SUM). Parquet
    # writes a sized numeric as its declared decimal; a Decimal with no declared size is written at
    # the precision and scale its values carry. A Decimal is never written as a float.
    data_type: str | None = None
    # REQ-2405: the column says which row its object (the root, or the relationship ``nested_in``)
    # is built of, and is no part of the answer: "number", the row's own number, where the
    # statement's rows may repeat the object; "row" where each of its rows is another one. Null
    # where no row joined. After every answered column (``answer_columns``).
    row_id: Literal["number", "row"] | None = None


#: The IR types whose JSON every engine of ``transpiler.json_member.FORMS`` writes as JSON carries it.
#: A float may be NaN and a stored json column holds what its writer gave it.
_SETTLED_JSON = frozenset(
    {
        "smallint",
        "integer",
        "bigint",
        "text",
        "boolean",
        "numeric",
        "date",
        "timestamp",
        "timestamptz",
        "time",
        "interval",
        "uuid",
        "bytea",
    }
)


@dataclass
class BuiltJson:
    """What the JSON of one relationship's field holds, gathered as its statement is compiled."""

    #: ``ColumnRef.json_text``'s key paths.
    text: set[str] = field(default_factory=set)
    #: ``ColumnRef.json_decimals``'s key paths.
    decimals: set[str] = field(default_factory=set)
    #: Whether a member is of a type whose JSON the statement does not settle.
    checked: bool = False
    #: Whether a member is an array of decimals the answer writes as numbers: one read as its JSON
    #: form holds them as strings on every engine (``native_json``), so the value is parsed.
    parsed: bool = False

    def member(self, data_type: str | None) -> None:
        """Take in a column registered ``data_type``, a member of the JSON."""
        self.checked = self.checked or data_type is None or to_ir(data_type) not in _SETTLED_JSON

    def stated(self) -> dict[str, Any]:  # object-ok: ColumnRef's own keywords
        """The field's column's keywords (``ColumnRef``)."""
        return {
            "json": True,
            "json_text": frozenset(self.text),
            "json_decimals": frozenset(self.decimals),
            "built": None if self.parsed else "checked" if self.checked else "plain",
        }


def answer_columns(columns: list[ColumnRef]) -> list[ColumnRef]:
    """The columns a client is answered: a compiled query's without the row identities its
    statement carries after them (REQ-2405)."""
    return [c for c in columns if c.row_id is None]


def answer_names(columns: list[ColumnRef]) -> list[str]:
    """The names a client is answered the statement's first columns under, in order: each
    column's field, a relationship's as ``rel.field`` (REST's file answers, a saved result)."""
    return [
        c.field_name if c.nested_in is None else f"{c.nested_in}.{c.field_name}"
        for c in answer_columns(columns)
    ]


class StatementSources(set[str]):
    """The source ids a compiled statement reads — what routing takes — together with the
    registered tables it reads them through (REQ-826). The compiler adds a table where it emits
    one, so the statement's tables are known without a second reading of its SQL: the operator's
    floor and the replica refresh are judged by the tables a statement reads, never by its
    sources' other tables.

    A compile-time accumulator only: ``CompiledQuery`` carries a plain ``set`` of the source ids
    and a ``frozenset`` of the table ids, so a compiled query copies and pickles as plain data
    (a kept GraphQL plan is a deep copy of its compiled queries)."""

    def __init__(self, table: "TableMeta") -> None:
        super().__init__({table.source_id})
        self.table_ids: set[int] = {table.table_id}

    def add_table(self, table: "TableMeta") -> None:
        self.add(table.source_id)
        self.table_ids.add(table.table_id)

    def merge(self, other: "StatementSources") -> None:
        self.update(other)
        self.table_ids |= other.table_ids


@dataclass
class CompiledQuery:
    """Result of compiling a single GraphQL root query field."""

    sql: str
    params: list
    root_field: str  # GraphQL root field name (alias if present, else schema name)
    columns: list[ColumnRef]
    sources: set[str]  # source_ids involved (for routing)
    # REQ-826: the registered tables the statement reads (StatementSources.table_ids). Empty for
    # a statement that reads none (rewritten onto a materialized view, a Kafka window).
    table_ids: frozenset[int] = frozenset()
    canonical_field: str = ""  # original schema field name before alias substitution
    # Cursor pagination fields (connection queries only)
    is_connection: bool = False
    is_backward: bool = False
    sort_columns: list[str] = field(default_factory=list)
    page_size: int | None = None
    has_cursor: bool = False
    # An aggregate or group-by root that selects its nodes (issue #12): one statement, whose row
    # (each group's, under group-by) holds them as a column beside the aggregates
    # (aggregates._nodes_column).
    has_nodes: bool = False
    # Alias for the "aggregate" response key (e.g. "derived: aggregate" → "derived")
    agg_alias: str = "aggregate"
    # Native filter args for API-routed sources (path/query params extracted from GQL args)
    api_args: dict = field(default_factory=dict)
    # Python-level row limit applied after grouping (used when LATERAL ops joins are present)
    result_limit: int | None = None
    # REQ-196, REQ-627: an aggregate root field (aggregates._compile_aggregate_field), answered as
    # its {aggregate, nodes} object whether or not it selects its nodes, never as a list of rows.
    is_aggregate: bool = False
    # Aggregate MV routing fields (REQ-198/199)
    agg_columns: list[str] = field(default_factory=list)
    table: str = ""
    filters: list[str] = field(default_factory=list)
    # Group-by query fields (REQ-654)
    is_group_by: bool = False
    group_by_columns: list[str] = field(default_factory=list)
    # REQ-2426: the relationships this root names that were left out for its reader (server-side
    # only: a later notice is drawn from it, never their hidden names).
    left_out: tuple[LeftOut, ...] = ()
    # table_name → {gql_field_name: gql_selection_string} for undeclared graphql_remote OBJECT fields
    gql_remote_extra_selections: dict[str, dict[str, str]] = field(default_factory=dict)
    # REQ-1877: how each parameter not bound as the request gave it was read from its value
    # (ParamCollector.value_reads): the step a kept statement binds another value by.
    value_reads: tuple[tuple[int, Any], ...] = field(default=(), repr=False)
    # REQ-194: a Hasura ``_by_pk`` read, answered as its one row (or null), not a list.
    single_row: bool = False
    # REQ-913: the statement as the compiler built it -- (its rendering, its SQLGlot tree) --
    # handed to the pipeline so the statement is never parsed back from ``sql``. It is the tree
    # of that rendering only: a step that changes ``sql`` makes it another statement, whose tree
    # this is not (``tree_of``).
    built: tuple[str, Any] | None = field(default=None, repr=False, compare=False)

    def tree_of(self, sql: str) -> Any:  # noqa: ANN401 -- a sqlglot statement
        """The compiler's tree of the statement ``sql`` (REQ-913), None when ``sql`` is not the
        statement the compiler built (none was built, or a later step rewrote its text)."""
        if self.built is None or self.built[0] != sql:
            return None
        return self.built[1]

    @property
    def statement_tree(self) -> Any:  # noqa: ANN401 -- a sqlglot statement
        """The compiler's tree of this query's ``sql`` (:meth:`tree_of`)."""
        return self.tree_of(self.sql)

    def statement_copy(self) -> Any:  # noqa: ANN401 -- a sqlglot statement
        """A copy of the compiler's tree of ``sql`` (REQ-913), for a step that changes the
        statement while the compiled query's own tree stays as it was."""
        tree = self.statement_tree
        if tree is None:
            # REQ-913: every compiled statement carries its tree (sql_gen.compiled_statement); a
            # step that rewrote ``sql`` without its tree is a defect there, never read from text.
            raise RuntimeError(
                f"compiled statement for {self.root_field!r} carries no tree of its SQL"  # REQ-913
            )
        return tree.copy()

    def entry_statement(self, params: list) -> Any:  # noqa: ANN401 -- an EntryStatement
        """This query's statement as the compiled pipeline entry takes it (REQ-913,
        ``compiler.params.EntryStatement``): the compiler's own tree and the rendering written
        when it was built (``built``), with ``params`` beside them. Neither copied nor rendered:
        the pipeline never changes the tree, and copies it only to govern it, so the compiled
        query keeps its tree as it was for the next request it is kept for (REQ-1877)."""
        from provisa.compiler.params import EntryStatement

        tree = self.statement_tree
        if tree is None:
            # REQ-913: every compiled statement carries its tree (sql_gen.compiled_statement); a
            # step that rewrote ``sql`` without its tree is a defect there, never read from text.
            raise RuntimeError(
                f"compiled statement for {self.root_field!r} carries no tree of its SQL"  # REQ-913
            )
        return EntryStatement(tree, self.sql, tuple(params))

    def pipeline_statement(self) -> Any:  # noqa: ANN401 -- an EntryStatement
        """The statement the query pipeline takes (REQ-913): :meth:`entry_statement` with this
        query's bound values."""
        return self.entry_statement(list(self.params))

    def count_statement(self) -> Any:  # noqa: ANN401 -- an EntryStatement
        """``SELECT COUNT(*) AS total FROM (<this statement>) AS _counted_rows`` as the pipeline
        takes it (:meth:`pipeline_statement`): the rows the statement reads counted on its engine,
        so only the count crosses the wire (REQ-028, REQ-1197)."""
        import sqlglot.expressions as exp

        from provisa.compiler.params import entry_statement

        count = exp.select(exp.alias_(exp.Count(this=exp.Star()), "total")).from_(
            self.statement_copy().subquery("_counted_rows")
        )
        return entry_statement(count, list(self.params))

    def with_sql(self, new_sql: str) -> "CompiledQuery":
        """Return a copy of this CompiledQuery with sql replaced."""
        import dataclasses

        return dataclasses.replace(self, sql=new_sql)
