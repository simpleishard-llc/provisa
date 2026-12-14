# Copyright (c) 2026 Kenneth Stott
# Canary: 79df9a2c-b043-414e-a274-b40d681be350
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL schema-generation dataclasses (REQ-007, REQ-008).

SchemaInput (public generation input) and _TableInfo (internal resolved table).
Extracted from schema_gen.py.
"""

from dataclasses import dataclass, field

from graphql import GraphQLField

from provisa.compiler.introspect import ColumnMetadata


def physical_table_name(
    physical_map: dict[tuple[str, str], str], source_id: str, table_name: str
) -> str:
    """The relation the table ``table_name`` registered on ``source_id`` is read as: the view the
    map names for that source's table, else the table itself. Keyed by source as well as name, so
    a user-source table named like a control-plane table is never read as its view (REQ-884)."""
    return physical_map.get((source_id, table_name), table_name)


@dataclass
class SchemaInput:
    """All data needed to generate a GraphQL schema for one role."""

    tables: list[dict]  # from table_repo.list_all() — includes "columns" sub-list
    relationships: list[dict]  # from rel_repo.list_all()
    column_types: dict[int, list[ColumnMetadata]]  # table_id → the engine column metadata
    naming_rules: list[dict]  # [{pattern, replacement}]
    role: dict  # from role_repo.get()
    domains: list[dict]  # from domain_repo.list_all()
    source_types: dict[str, str] | None = None  # source_id → type (for mutation eligibility)
    # REQ-1915: the ids of the tables replicated row by row on the bound engine.
    row_level_tables: frozenset[int] = frozenset()
    # REQ-1163: table_id → how the relation travels in time ("bitemporal" or "snapshot",
    # provisa.mv.time_travel): its fields take as_of and as_recorded, or as_recorded alone.
    time_travel: dict[int, str] = field(default_factory=dict)
    source_catalogs: dict[str, str] | None = None  # source_id → the engine catalog name
    # (source_id, physical table name) → the catalog that table is read under instead of its
    # source's: a region's ops views over its own stores (api.region_ops_views, REQ-1922).
    table_catalogs: dict[tuple[str, str], str] | None = None
    domain_prefix: bool = False  # prepend domain_id__ to all names
    # (source_id, registered table name) → the relation it is read as (physical_table_name).
    physical_table_map: dict[tuple[str, str], str] | None = None
    relay_pagination: bool = False  # global opt-in for _connection fields
    functions: list[dict] = field(default_factory=list)  # tracked DB functions
    webhooks: list[dict] = field(default_factory=list)  # tracked webhooks
    enum_types: dict = field(default_factory=dict)  # pg_name → GraphQLEnumType (REQ-221)
    root_table_ids: set[int] | None = (
        None  # if set, only these tables get root query fields; others are type-defs only
    )
    # The domains a per-domain schema was asked for (/data/introspection?domain=...): if set, only
    # their commands, and meta's resolver only when meta is one of them, are root fields.
    root_domain_ids: set[str] | None = None
    gql_object_columns: dict[str, dict[str, list[str]]] = field(
        default_factory=dict
    )  # {table_name: {col_name: [sub_fields]}}
    governed_gql_types: set[str] = field(
        default_factory=set
    )  # GQL type names backed by governed tables
    gql_governed_object_cols: set[tuple[int, str]] = field(
        default_factory=set
    )  # (table_id, col_name) pairs where the GQL OBJECT type is a governed registered table
    columns_outside_relation: set[tuple[int, str]] = field(
        default_factory=set
    )  # (table_id, col_name): registered, but not held by the relation a statement reads
    # REQ-2131: (table id, column) of each column the role reads under a mask, which its schema
    # gives as nullable whatever the column declares.
    masked_columns: frozenset[tuple[int, str]] = frozenset()
    # REQ-2171 (JSON FORM SETTINGS): responses.exact_decimals when the role's schema and context are
    # built: a decimal is served as the string of its exact digits, else as the number of them.
    exact_decimals: bool = False
    metrics: list[dict] = field(
        default_factory=list
    )  # REQ-1319: config metric registry [{name, expression, datatype, description, ai_context, visible_to}]


def offers_domain(si: SchemaInput, domain_id: str) -> bool:
    """Whether ``si``'s root fields include ``domain_id``'s commands (and, for meta, its resolver):
    every domain in a role's whole schema, only the domains asked for in a per-domain one."""
    return si.root_domain_ids is None or domain_id in si.root_domain_ids


@dataclass
class _TableInfo:
    """Internal: resolved table info for schema generation."""

    table_id: int
    field_name: str  # snake_case GraphQL field name
    type_name: str  # PascalCase GraphQL type name
    domain_id: str
    source_id: str
    schema_name: str
    table_name: str  # original DB table name
    visible_columns: list[dict]  # [{column_name, visible_to, alias?, description?}]
    column_metadata: dict[str, ColumnMetadata]  # column_name → metadata
    native_filter_columns: list[dict] = field(
        default_factory=list
    )  # [{column_name, native_filter_type}]
    alias: str | None = None  # explicit GraphQL name override
    description: str | None = None  # GraphQL type/field description
    gql_convention_override: str | None = None  # None = use naming.active_gql_convention()
    relay_pagination: bool = False  # resolved relay flag for this table
    gql_fields: dict[str, GraphQLField] = field(default_factory=dict)
    enable_aggregates: bool = False  # REQ-653: table-level opt-in for _aggregate root field
    enable_group_by: bool = False  # REQ-653: table-level opt-in for _group_by root field
    read_only: bool = False  # REQ-1157: view_sql/MV-backed relation — query-only, no mutations
    # REQ-1163: "bitemporal" or "snapshot" when the relation travels in time; None otherwise.
    time_travel: str | None = None
    # The data writes the table's source can take (executor/write_capability.py): a mutation
    # field is offered for exactly these.
    write_ops: frozenset[str] = frozenset()
    # REQ-2272: the kind of table whose format decides its writes, which a refusal names; None
    # where no format decides them.
    write_limit: str | None = None
    # Whether a write to the table can return the rows it wrote (its write route's flag,
    # executor/write_capability.py). A mutation field returns them, so none is offered without it.
    write_returns_rows: bool = False
    # The statement forms a write to the table does not carry (its write route's,
    # executor/write_capability.py). An upsert is an INSERT ... ON CONFLICT.
    write_refused_forms: frozenset[str] = frozenset()
    # REQ-2074: the role's write grant on the table for each operation. A mutation field is
    # offered for an operation only when the role holds its grant, with the grant's columns.
    write_grants: dict[str, dict] = field(default_factory=dict)
    exact_decimals: bool = False  # REQ-2171: SchemaInput.exact_decimals
    modeling_role: str | None = None  # REQ-1320: "fact" | "dimension" | None
    modeling_history: str | None = None  # REQ-1320: SCD mode ("scd2" | "snapshot" | None)
    metrics: list[dict] = field(
        default_factory=list
    )  # REQ-1319: role-visible metrics whose expression references (only) this table
    # REQ-1375: 'deprecated' tag text (reason + removal date) emitted as the standard
    # @deprecated(reason:) directive on this table's root query fields.
    deprecation_reason: str | None = None
    # REQ-1415: the tag ids assigned to the table, listed in its description suffix.
    tags: list[str] = field(default_factory=list)
    # REQ-194: the Hasura convention the table is served in (hasura-default or graphql-default),
    # None for Provisa's own shapes; and, for a Hasura one, its on_conflict constraint enum.
    hasura: str | None = None
    hasura_constraint: str = ""
    # REQ-2398: whether the table is filtered in PostGraphile's connection-filter shapes.
    postgraphile: bool = False
    # REQ-194, REQ-627: the custom root fields Hasura set for the table (Table.root_fields), each
    # served under that exact name when the table is served in a Hasura preset.
    root_fields: dict[str, str] = field(default_factory=dict)
