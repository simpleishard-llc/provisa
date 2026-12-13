# Copyright (c) 2026 Kenneth Stott
# Canary: 58032d33-1cc1-4fb5-be01-83df6c011466
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Map DDN intermediate models to Provisa config objects."""

# Requirements: REQ-183, REQ-184, REQ-185, REQ-187, REQ-188, REQ-189, REQ-196

from __future__ import annotations

from typing import TypedDict, cast

from provisa.core import domain_policy
from provisa.security.rights import ORG_ADMIN_ROLE
from provisa.core.models import (
    Cardinality,
    Column,
    Domain,
    Function,
    FunctionArgument,
    NamingConfig,
    ProvisaConfig,
    Relationship,
    RLSRule,
    Role,
    Source,
    SourceType,
    Table,
)
from provisa.ddn.models import (
    DDNAggregateExpression,
    DDNCommand,
    DDNConnector,
    DDNMetadata,
    DDNModel,
    DDNModelPermission,
    DDNObjectType,
    DDNRelationship,
    DDNTypePermission,
)
from provisa.import_shared.filters import (
    session_setting,
    sql_identifier,
    sql_literal,
)
from provisa.import_shared.refused import FilterOperatorRefused
from provisa.import_shared.warnings import WarningCollector

# DDN permission filters are recursive JSON: field->predicate or logical combinator.
# Values are isinstance-narrowed at every access site in _ddn_filter_to_sql.
DdnFilterNode = dict[
    str, object
]  # object-ok: recursive parsed JSON; all access sites narrow with isinstance

# Leaf operand from a DDN filter predicate: scalar, list, session-var dict, or None.
DdnOperand = str | int | float | bool | list[str | int | float | bool] | dict[str, str] | None

# Source-override YAML: outer key = source id, inner = Source constructor kwargs.
SourceFieldValue = str | int | bool | list[str]
SourceOverrides = dict[str, dict[str, SourceFieldValue]]


class AggConfig(TypedDict, total=False):  # REQ-653
    """Aggregate expression config produced by _map_aggregate_expressions."""

    count: bool
    count_distinct: bool
    fields: dict[str, list[str]]


def _source_type_from_url(url: str) -> SourceType:
    """Infer source type from connector URL."""
    lower = url.lower()
    if "postgres" in lower or "pg" in lower:
        return SourceType.postgresql
    if "mysql" in lower:
        return SourceType.mysql
    if "mssql" in lower or "sqlserver" in lower:
        return SourceType.sqlserver
    if "mongo" in lower:
        return SourceType.mongodb
    if "clickhouse" in lower:
        return SourceType.clickhouse
    if "snowflake" in lower:
        return SourceType.snowflake
    if "bigquery" in lower:
        return SourceType.bigquery
    return SourceType.postgresql


def _safe_id(name: str) -> str:
    """Sanitize a name into a valid Provisa ID."""
    return name.replace(" ", "_").replace(".", "_").replace("/", "_")


def _map_connectors(  # REQ-183
    connectors: list[DDNConnector],
    source_overrides: SourceOverrides | None,
) -> list[Source]:
    """Map DDN connectors to Provisa sources."""
    sources: list[Source] = []
    overrides = source_overrides or {}
    for conn in connectors:
        sid = _safe_id(conn.name)
        stype = _source_type_from_url(conn.url)

        # REQ-920: DDN is a config-GENERATION tool — an HML subgraph carries no
        # host/port/db. When no source-override is supplied, emit an editable
        # placeholder connection (localhost/${env:DB_PASSWORD}) for the operator
        # to fill in. This documented default is intentional, not a runtime
        # fallback: the generated config is reviewed before deployment.
        defaults: dict[str, SourceFieldValue] = {
            "id": sid,
            "type": stype,
            "host": "localhost",
            "port": 5432,
            "database": "default",
            "username": "postgres",
            # reference-convention: REQ-920 -- a placeholder in generated, reviewed config
            "password": "${env:DB_PASSWORD}",
        }
        if sid in overrides:
            defaults.update(overrides[sid])

        sources.append(Source(**defaults))  # type: ignore[arg-type]  # Pydantic coerces and validates
    return sources


def _build_field_to_column_map(  # REQ-189
    object_types: list[DDNObjectType],
) -> dict[str, dict[str, str]]:
    """Build mapping: object_type_name -> {graphql_field -> physical_column}.

    Uses dataConnectorTypeMapping[].fieldMapping from ObjectType.
    """
    result: dict[str, dict[str, str]] = {}
    for ot in object_types:
        field_map: dict[str, str] = {}
        for tm in ot.type_mappings:
            for fm in tm.field_mappings:
                field_map[fm.graphql_field] = fm.column
        # For fields not in mapping, field name = column name
        for fname in ot.fields:
            if fname not in field_map:
                field_map[fname] = fname
        result[ot.name] = field_map
    return result


def _resolve_column(
    graphql_field: str,
    field_col_map: dict[str, str],
) -> str:
    """Resolve a GraphQL field name to its physical column name."""
    return field_col_map.get(graphql_field, graphql_field)


def _build_type_perms_index(
    type_perms: list[DDNTypePermission],
) -> dict[str, list[DDNTypePermission]]:
    """Index type permissions by type name."""
    idx: dict[str, list[DDNTypePermission]] = {}
    for tp in type_perms:
        idx.setdefault(tp.type_name, []).append(tp)
    return idx


def _build_model_perms_index(
    model_perms: list[DDNModelPermission],
) -> dict[str, list[DDNModelPermission]]:
    """Index model permissions by model name."""
    idx: dict[str, list[DDNModelPermission]] = {}
    for mp in model_perms:
        idx.setdefault(mp.model_name, []).append(mp)
    return idx


def _build_object_type_index(
    object_types: list[DDNObjectType],
) -> dict[str, DDNObjectType]:
    return {ot.name: ot for ot in object_types}


def _build_model_index(models: list[DDNModel]) -> dict[str, DDNModel]:
    return {m.name: m for m in models}


def _model_table_id(model: DDNModel, connector_name: str) -> str:
    """Build a table_id for a model."""
    source_id = _safe_id(connector_name or model.connector_name)
    collection = model.collection or model.name
    return f"{source_id}.public.{collection}"


# DDN scalar type name → SQL type, the spelling Column.data_type carries. A type outside this map
# is an object, enum, or custom scalar, which V1 surfaces as JSON (same rule as the GraphQL remote).
_DDN_SCALAR_TO_SQL: dict[str, str] = {
    "String": "varchar",
    "ID": "varchar",
    "Uuid": "varchar",
    "Int": "integer",
    "Int32": "integer",
    "Int64": "bigint",
    "BigInt": "bigint",
    "Float": "double precision",
    "Float64": "double precision",
    "Double": "double precision",
    "Decimal": "numeric",
    "Boolean": "boolean",
    "Bool": "boolean",
    "Date": "date",
    "Timestamp": "timestamp",
    "Timestamptz": "timestamp with time zone",
    "Json": "jsonb",
    "Jsonb": "jsonb",
}


def _ddn_field_to_sql_type(ddn_type: str) -> str:  # REQ-1426
    """Map a DDN field type (e.g. ``String!``, ``[Int!]!``) to the SQL type of its column."""
    name = ddn_type.strip().rstrip("!")
    if name.startswith("["):
        return "jsonb"
    return _DDN_SCALAR_TO_SQL.get(name, "jsonb")


def _domain_of(subgraph: str, domain_map: dict[str, str]) -> str:  # REQ-1919
    """The domain a subgraph's models and commands go to: the one it is mapped to, else its own
    name; outside any subgraph, the org's default."""
    return domain_map.get(subgraph, subgraph or domain_policy.import_default())


def _map_model_to_table(  # REQ-183, REQ-185, REQ-189
    model: DDNModel,
    ot: DDNObjectType,
    field_col_maps: dict[str, dict[str, str]],
    type_perms_idx: dict[str, list[DDNTypePermission]],
    domain_map: dict[str, str],
) -> Table:
    """Map a DDN Model + ObjectType to a Provisa Table."""
    field_col_map = field_col_maps.get(ot.name, {})
    source_id = _safe_id(model.connector_name)
    collection = model.collection or model.name

    # Determine domain from subgraph
    domain_id = _domain_of(model.subgraph, domain_map)

    # Build columns from ObjectType fields
    type_perms = type_perms_idx.get(ot.name, [])
    role_fields: dict[str, set[str]] = {}
    for tp in type_perms:
        role_fields.setdefault(tp.role, set()).update(tp.allowed_fields)

    columns: list[Column] = []
    for gql_field, _ in ot.fields.items():
        physical_col = _resolve_column(gql_field, field_col_map)

        # Determine which roles can see this column
        visible_to: list[str] = []
        for role, allowed in role_fields.items():
            if gql_field in allowed:
                visible_to.append(role)

        col = Column(
            name=physical_col,
            # REQ-1426: the ObjectType already carries the field's type — dropping it persisted an
            # untyped column the catalog rendered as "unknown".
            data_type=_ddn_field_to_sql_type(ot.fields[gql_field]),
            visible_to=sorted(visible_to),
        )
        if gql_field != physical_col:
            col.alias = gql_field
        columns.append(col)

    alias = model.graphql_type_name or None

    return Table(
        source_id=source_id,
        domain_id=domain_id,
        schema_name="public",
        table_name=collection,
        columns=columns,
        alias=alias,
    )


def _map_rls_rules(  # REQ-184, REQ-187
    model_perms_idx: dict[str, list[DDNModelPermission]],
    model_index: dict[str, DDNModel],
    field_col_maps: dict[str, dict[str, str]],
) -> list[RLSRule]:
    """Map DDN ModelPermissions to Provisa RLS rules."""
    rules: list[RLSRule] = []
    for model_name, perms in model_perms_idx.items():
        model = model_index.get(model_name)
        if not model:
            continue
        table_id = _model_table_id(model, model.connector_name)
        field_col_map = field_col_maps.get(model.object_type, {})

        for mp in perms:
            if not mp.filter:
                continue
            sql_filter = _ddn_filter_to_sql(mp.filter, field_col_map)
            if sql_filter and sql_filter != "TRUE":
                rules.append(
                    RLSRule(
                        table_id=table_id,
                        role_id=mp.role,
                        filter=sql_filter,
                        description=f"The rows of {table_id} the DDN model permission of "
                        f"{mp.role} allowed.",
                    )
                )
    return rules


def _ddn_filter_to_sql(  # REQ-184, REQ-187
    flt: DdnFilterNode,
    field_col_map: dict[str, str],
) -> str:
    """Convert a DDN permission filter to a SQL WHERE clause.

    DDN filters use field-level predicates like:
    {"fieldName": {"_eq": "value"}} or with session vars.
    """
    if not flt:
        return "TRUE"
    parts: list[str] = []
    for key, value in flt.items():
        if key == "_and" and isinstance(value, list):
            sub = [_ddn_filter_to_sql(cast(DdnFilterNode, v), field_col_map) for v in value]
            parts.append("(" + " AND ".join(sub) + ")")
        elif key == "_or" and isinstance(value, list):
            sub = [_ddn_filter_to_sql(cast(DdnFilterNode, v), field_col_map) for v in value]
            parts.append("(" + " OR ".join(sub) + ")")
        elif key == "_not" and isinstance(value, dict):
            inner = _ddn_filter_to_sql(cast(DdnFilterNode, value), field_col_map)
            parts.append(f"NOT ({inner})")
        elif isinstance(value, dict):
            col = _resolve_column(key, field_col_map)
            for op, operand in value.items():
                sql_part = _ddn_op_to_sql(col, op, cast(DdnOperand, operand))
                if sql_part:
                    parts.append(sql_part)
    if not parts:
        return "TRUE"
    return " AND ".join(parts) if len(parts) > 1 else parts[0]


_DDN_OPS: dict[str, str] = {
    "_eq": "=",
    "_neq": "!=",
    "_gt": ">",
    "_lt": "<",
    "_gte": ">=",
    "_lte": "<=",
    "_in": "IN",
    "_nin": "NOT IN",
    "_like": "LIKE",
    "_is_null": "IS NULL",
}


def _ddn_op_to_sql(col: str, op: str, operand: DdnOperand) -> str:
    """Convert a single DDN filter operation to SQL: the column and every literal rendered by
    sqlglot (import_shared.filters), an operator from ``_DDN_OPS`` or refused by name."""
    column = sql_identifier(col)
    if op == "_is_null":
        return f"{column} IS NULL" if operand else f"{column} IS NOT NULL"
    sql_op = _DDN_OPS.get(op)
    if not sql_op:
        raise FilterOperatorRefused(op)
    # Session variable reference
    if isinstance(operand, dict) and len(operand) == 1:
        key = next(iter(operand))
        if key.startswith("x-hasura-") or key.startswith("X-Hasura-"):
            return f"{column} {sql_op} {session_setting(key)}"
    if isinstance(operand, list):
        items = ", ".join(sql_literal(v) for v in operand)
        return f"{column} {sql_op} ({items})"
    return f"{column} {sql_op} {sql_literal(operand)}"


def _map_relationships(  # REQ-183, REQ-188, REQ-189
    ddn_rels: list[DDNRelationship],
    model_index: dict[str, DDNModel],
    ot_index: dict[str, DDNObjectType],
    field_col_maps: dict[str, dict[str, str]],
) -> list[Relationship]:
    """Map DDN relationships to Provisa relationships."""
    result: list[Relationship] = []
    for rel in ddn_rels:
        # Find source model from source_type (ObjectType name)
        source_model = _find_model_for_type(rel.source_type, model_index)
        target_model = model_index.get(rel.target_model)
        if not source_model or not target_model:
            continue

        source_tid = _model_table_id(source_model, source_model.connector_name)
        target_tid = _model_table_id(target_model, target_model.connector_name)

        # Resolve field names to physical columns
        src_field_map = field_col_maps.get(rel.source_type, {})
        tgt_ot = ot_index.get(target_model.object_type, None)
        tgt_field_map = field_col_maps.get(target_model.object_type, {}) if tgt_ot else {}

        if not rel.field_mapping:
            continue

        src_gql = next(iter(rel.field_mapping.keys()))
        tgt_gql = next(iter(rel.field_mapping.values()))
        src_col = _resolve_column(src_gql, src_field_map)
        tgt_col = _resolve_column(tgt_gql, tgt_field_map)

        cardinality = (
            Cardinality.many_to_one if rel.rel_type == "Object" else Cardinality.one_to_many
        )
        rel_id = f"{source_tid}.{rel.name}"

        result.append(
            Relationship(
                id=rel_id,
                source_table_id=source_tid,
                target_table_id=target_tid,
                source_column=src_col,
                target_column=tgt_col,
                cardinality=cardinality,
            )
        )
    return result


def _find_model_for_type(
    type_name: str,
    model_index: dict[str, DDNModel],
) -> DDNModel | None:
    """Find the model that uses the given ObjectType."""
    for m in model_index.values():
        if m.object_type == type_name:
            return m
    return None


def _collect_roles(
    type_perms: list[DDNTypePermission],
    model_perms: list[DDNModelPermission],
) -> list[Role]:
    """Collect all unique roles from permissions."""
    role_ids: set[str] = set()
    for tp in type_perms:
        if tp.role:
            role_ids.add(tp.role)
    for mp in model_perms:
        if mp.role:
            role_ids.add(mp.role)
    return [
        Role(
            id=rid,
            description=f"Imported from the DDN metadata's role {rid}.",  # REQ-2080
            capabilities=["read"],
            domain_access=["*"],
        )
        for rid in sorted(role_ids)
    ]


def _map_commands(
    commands: list[DDNCommand],
    domain_map: dict[str, str],
) -> list[Function]:
    """Map DDN Commands to Provisa Functions."""
    functions: list[Function] = []
    for cmd in commands:
        source_id = _safe_id(cmd.connector_name)
        args = [FunctionArgument(name=aname, type=atype) for aname, atype in cmd.arguments.items()]
        fn_name = cmd.graphql_root_field or cmd.name
        desc = f"DDN {cmd.command_type}" if cmd.command_type else None
        fn_kind = "query" if cmd.command_type == "query" else "mutation"

        functions.append(
            Function(
                name=fn_name,
                source_id=source_id,
                schema_name="public",
                function_name=cmd.source_name or cmd.name,
                returns=cmd.return_type or "void",
                arguments=args,
                # A mutation carried over is the admin's alone until roles are assigned to it; a
                # read is every role's (a command's one role list, empty, assigns it to all).
                visible_to=[] if fn_kind == "query" else [ORG_ADMIN_ROLE],
                domain_id=_domain_of(cmd.subgraph, domain_map),
                description=desc,
                kind=fn_kind,
            )
        )
    return functions


def _map_aggregate_expressions(  # REQ-196
    agg_exprs: list[DDNAggregateExpression],
) -> dict[str, AggConfig]:
    """Map DDN AggregateExpressions to aggregate config dicts.

    Returns: {object_type_name: {field: [functions], count: bool, ...}}
    """
    result: dict[str, AggConfig] = {}
    for agg in agg_exprs:
        entry: AggConfig = {
            "count": agg.count_enabled,
            "count_distinct": agg.count_distinct,
            "fields": dict(agg.aggregatable_fields),
        }
        result[agg.operand_type or agg.name] = entry
    return result


def convert_hml(  # REQ-183, REQ-184, REQ-185, REQ-187, REQ-188, REQ-189, REQ-196
    metadata: DDNMetadata,
    collector: WarningCollector | None = None,
    domain_map: dict[str, str] | None = None,
    source_overrides: SourceOverrides | None = None,
    agg_collector: dict | None = None,
) -> ProvisaConfig:
    """Convert DDN HML metadata to a ProvisaConfig.

    Args:
        metadata: Parsed DDN metadata.
        collector: Warning collector for unsupported features.
        domain_map: Optional subgraph->domain mapping.
        source_overrides: Optional per-source connection overrides.
        agg_collector: If provided, populated with {object_type: AggConfig} for
            sidecar output. Aggregates are NOT written into table.description.
    """
    if collector is None:
        collector = WarningCollector()
    domain_map = domain_map or {}
    source_overrides = source_overrides or {}

    # Build indices
    field_col_maps = _build_field_to_column_map(metadata.object_types)
    type_perms_idx = _build_type_perms_index(metadata.type_permissions)
    model_perms_idx = _build_model_perms_index(metadata.model_permissions)
    ot_index = _build_object_type_index(metadata.object_types)
    model_index = _build_model_index(metadata.models)

    # Sources from connectors
    sources = _map_connectors(metadata.connectors, source_overrides)

    # Domains from subgraphs (non-globals)
    domain_ids = set()
    for sg in metadata.subgraphs:
        did = domain_map.get(sg, sg)
        domain_ids.add(did)
    domain_ids.add("default")
    domains = [Domain(id=did) for did in sorted(domain_ids)]

    # Tables from Models + ObjectTypes
    tables: list[Table] = []
    for model in metadata.models:
        ot = ot_index.get(model.object_type)
        if not ot:
            collector.warn(
                "missing_type",
                f"Model '{model.name}' references unknown ObjectType '{model.object_type}'",
            )
            continue
        table = _map_model_to_table(
            model,
            ot,
            field_col_maps,
            type_perms_idx,
            domain_map,
        )
        tables.append(table)

    # RLS rules
    rls_rules = _map_rls_rules(
        model_perms_idx,
        model_index,
        field_col_maps,
    )

    # Relationships
    relationships = _map_relationships(
        metadata.relationships,
        model_index,
        ot_index,
        field_col_maps,
    )

    # Roles
    roles = _collect_roles(metadata.type_permissions, metadata.model_permissions)

    # Functions from commands
    functions = _map_commands(metadata.commands, domain_map)

    # Aggregate expressions — emit to sidecar only (never written into table.description)
    agg_config = _map_aggregate_expressions(metadata.aggregate_expressions)
    if agg_collector is not None:
        agg_collector.update(agg_config)

    # Emit warnings for skipped kinds
    for kind, count in metadata.skipped_kinds.items():
        if kind not in {"BooleanExpressionType", "AuthConfig"}:
            collector.warn(
                "skipped_kind",
                f"Skipped {count} {kind} document(s)",
            )

    return ProvisaConfig(
        sources=sources,
        domains=domains,
        naming=NamingConfig(),
        tables=tables,
        relationships=relationships,
        roles=roles,
        rls_rules=rls_rules,
        functions=functions,
    )


def _format_agg_description(agg: AggConfig) -> str:
    """Format aggregate config as a description annotation."""
    parts = []
    if agg.get("count"):
        parts.append("count")
    if agg.get("count_distinct"):
        parts.append("count_distinct")
    fields = agg.get("fields", {})
    for fname, fns in fields.items():
        if fns:
            parts.append(f"{fname}({','.join(fns)})")
    return f"[aggregates: {', '.join(parts)}]" if parts else ""
