# Copyright (c) 2026 Kenneth Stott
# Canary: f1d64e34-ce5b-45a0-83ae-bb41849412c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CompilationContext builder for sql_gen (REQ-008, REQ-009, REQ-151).

Builds the CompilationContext (table/join/column metadata) from a SchemaInput
before query compilation. Extracted from sql_gen.py; leaf module.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence  # noqa: F401
from typing import Any

from provisa.compiler.naming import (
    bare_field_name,
    relationship_field_name,
    unprefixed_field_name,
    lowered_catalog,
    postgraphile_served,
)
from provisa.compiler.drifted_columns import DriftedColumns, drifted
from provisa.compiler.native_nested import NestedColumn, NestedColumns
from provisa.compiler.native_subtype import RegisteredColumns, SubtypeColumns
from provisa.compiler.node_key import node_keys
from provisa.compiler.object_columns import served_object
from provisa.compiler.schema_types import physical_table_name
import sqlglot.expressions as exp
from graphql import GraphQLEnumType

from provisa.compiler.sql_nodes import bare_type, str_value
from provisa.compiler.sql_rewrite import semantic_table_name
from provisa.compiler.sql_where import META_QUERY_NAME
from provisa.core.ir_types import Subtype
from provisa.security.rights import (
    META_DOMAIN_ID,
    OPS_DOMAIN_ID,
    SYSTEM_DOMAINS,
    lists_table,
    reaches_domain,
    serves_table,
    writes_table,
)
from provisa.compiler.type_map import GraphQLFloat, registered_graphql_type
from provisa.compiler.stated_edges import junction_read
from provisa.compiler.sql_types import (
    is_integer_type,
    is_json_type,
    CompilationContext,
    JoinMeta,
    JunctionMeta,
    RegisteredTable,
    TableMeta,
    UnservedEnd,
    WhereValues,
    hole_column,
    key_list,
    _TableInfoProto,  # noqa: F401  (used in type annotations)
)


def _lookup_column_type(
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    table_id: int,
    column_name: str,
    catalog: str | None = None,
    schema: str | None = None,
    table: str | None = None,
) -> str:
    """Look up a column's the engine data type.

    Checks compile-time column_types first, then the table's computed columns (REQ-2378), whose
    type is their expression's; falls back to schema_service live the engine query when
    catalog/schema/table are provided.
    """
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    col_metas = si.column_types.get(table_id, [])
    for meta in col_metas:
        if meta.column_name == column_name:
            return meta.data_type
    row = next(t for t in si.tables if t["id"] == table_id)
    computed = row.get("computed_columns") or []
    if any(c["name"] == column_name for c in computed):
        from provisa.compiler.computed_expand import types_of

        # The model alone tells it: no engine's catalog holds a computed column, and a source an
        # engine reads only landed (a GraphQL API on Trino) has no catalog there to ask. An
        # expression whose inputs do not tell its type (type_of is None) is compared as text, as
        # any column of no known type is.
        stored = [{"column_name": m.column_name, "data_type": m.data_type} for m in col_metas]
        return types_of(row["table_name"], computed, stored)[column_name] or "varchar"
    if catalog and schema and table:
        from provisa.compiler import schema_service

        return schema_service.get_column_type(catalog, schema, table, column_name)
    return "varchar"


def _visible_unique_constraints(
    t, declared: dict[int, list[dict]]
) -> list[tuple[str, list[str]]]:  # REQ-1093
    """Declared UNIQUE constraints for table ``t``, filtered to columns visible in this projection.

    Sourced from the raw table config on SchemaInput (not _TableInfo) so schema_gen stays untouched:
    ``declared`` is each table's, by id, read from it once per context (a search of every table
    for each table was quadratic in the model).
    """
    visible = {col["column_name"] for col in t.visible_columns}
    raw = declared.get(t.table_id, [])
    return [
        (uc["name"], list(uc["columns"])) for uc in raw if all(c in visible for c in uc["columns"])
    ]


def _published_names(t: _TableInfoProto, raw: Mapping) -> dict[str, str]:  # REQ-040
    """The name each column of ``t`` the role is served is published under, no two alike and none
    a computed column's of the table (naming.unique_names)."""
    from provisa.compiler.naming import apply_sql_name, unique_names

    return unique_names(
        {
            c["column_name"]: c.get("alias") or apply_sql_name(c["column_name"])
            for c in t.visible_columns
        },
        [c["name"] for c in raw.get("computed_columns") or []],
    )


def _withheld_names(
    t: _TableInfoProto, raw: Mapping, published: Mapping[str, str]
) -> dict[str, str]:  # REQ-039, REQ-040
    """The name each column of ``t`` the role is not served is published under: none a served
    column, a computed column or a parameter has."""
    from provisa.compiler.naming import apply_sql_name, unique_names

    return unique_names(
        {
            c["column_name"]: c.get("alias") or apply_sql_name(c["column_name"])
            for c in raw["columns"]
            if c["column_name"] not in published and not c.get("native_filter_type")
        },
        [
            *published.values(),
            *(c["name"] for c in raw.get("computed_columns") or []),
            *(c["column_name"] for c in t.native_filter_columns),
        ],
    )


def _register_table_in_ctx(
    t: _TableInfoProto,
    ctx: CompilationContext,
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
    declared_unique: dict[int, list[dict]],
    raw: Mapping,
) -> None:
    """Register one visible table and its column metadata into ctx."""
    from provisa.compiler.naming import apply_gql_name, apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    physical_name = physical_table_name(physical_map, t.source_id, t.table_name)
    src_type = (si.source_types or {}).get(t.source_id, "")
    meta = TableMeta(
        table_id=t.table_id,
        field_name=t.field_name,
        type_name=t.type_name,
        source_id=t.source_id,
        catalog_name=_catalog_of(si, t.source_id, physical_name),
        schema_name=t.schema_name,
        table_name=physical_name,
        domain_id=t.domain_id,
        source_type=src_type,
        original_table_name=t.table_name if physical_name != t.table_name else "",
        display_name=t.alias or "",
        gql_convention=t.gql_convention_override,
        root_fields=tuple(sorted(t.root_fields.items())),  # REQ-194, REQ-627
    )
    ctx.tables[t.field_name] = meta
    _display = semantic_table_name(meta)
    # The link to the table's registration: its domain, and its name as a statement queries it
    # (meta.registered_tables matches the pair: _register_meta_synthetic_joins).
    ctx.virtual_columns[t.table_id] = {
        "_name_": _display,
        "_domain_": t.domain_id,
    }
    ctx.tables[f"{t.field_name}_aggregate"] = meta
    ctx.tables[f"{t.field_name}Aggregate"] = meta
    ctx.tables[f"{t.field_name}_connection"] = meta
    ctx.tables[f"{t.field_name}_group_by"] = meta
    ctx.tables[f"{t.field_name}GroupBy"] = meta

    # Aggregate columns — exclude GQL object columns that have no physical DB column.
    # Virtual GQL fields (e.g. FK-resolved "pet" on inquiries) are not real columns in the engine.
    _gql_obj_cols = si.gql_object_columns.get(t.table_name, {})
    _covered_blobs = {
        blob_col for blob_col in _gql_obj_cols if blob_col.lower() not in t.column_metadata
    }
    col_info = []
    for col in t.visible_columns:
        col_name = col["column_name"]
        if col_name in _covered_blobs:
            continue
        col_meta = t.column_metadata.get(col_name.lower())
        if col_meta:
            # REQ-151: a SQL database's path column is text here already (schema_gen.
            # _served_as_text), neither the JSON column it is read from nor a number.
            col_info.append((col_name, col_meta.data_type))
            ctx.column_types[(t.table_id, col_name.lower())] = col_meta.data_type
            if is_json_type(col_meta.data_type):
                ctx.json_columns.add((t.table_id, col_name.lower()))
            if is_integer_type(col_meta.data_type):
                ctx.integer_columns.add((t.table_id, col_name.lower()))
            # REQ-2171: a column declared Float (money, an unsized numeric) is written as the
            # number it is declared; a sized numeric is declared a String (REQ-1961).
            if registered_graphql_type(col_meta.data_type, col_meta.subtype) is GraphQLFloat:
                ctx.number_columns.add((t.table_id, col_name.lower()))
    ctx.aggregate_columns[t.table_id] = col_info
    ctx.array_columns[t.table_id] = _typed_array_columns(t.visible_columns)
    ctx.where_values[t.table_id] = _where_values(
        [
            (name, data_type, t.column_metadata[name.lower()].subtype)
            for name, data_type in col_info
        ],
        si.enum_types,
    ) | _native_array_values(t.visible_columns)
    if postgraphile_served(t.gql_convention_override, t.domain_id):  # REQ-2398
        ctx.postgraphile_tables = ctx.postgraphile_tables | {t.table_id}

    published = _published_names(t, raw)
    ctx.physical_to_sql.update({(t.table_id, phys): name for phys, name in published.items()})
    ctx.withheld_to_sql.update(
        {(t.table_id, phys): name for phys, name in _withheld_names(t, raw, published).items()}
    )

    # REQ-1319: precompile each role-visible single-table metric into its physical inline
    # SQL, so _compile_aggregate_field/_compile_group_by_field select a metric exactly like
    # a sum/avg column — the same expansion the raw-SQL pipeline applies (REQ-1317).
    from provisa.compiler.metric_expand import inline_metric_sql

    _drifts = {
        c["column_name"].lower(): found
        for c in t.visible_columns
        if (found := drifted(t.table_name, c)) is not None
    }
    for m in t.metrics:

        def _resolve(
            said: str,
            _t: "_TableInfoProto" = t,
            _name: str = m["name"],
            _columns: Mapping[str, str] = m["columns"],
        ) -> str:
            col_name = _columns.get(said.lower(), said)  # one the table lacks is refused below
            if col_name.lower() not in _t.column_metadata:
                raise ValueError(
                    f"metric {_name!r}: column {col_name!r} is not a column of "
                    f"table {_t.table_name!r}"
                )
            found = _drifts.get(col_name.lower())
            if found is not None:  # REQ-2320: its read is refused, never the build
                ctx.refused_metrics[(_t.table_id, _name)] = found
            return ctx.written(_t.table_id, col_name)

        ctx.metric_exprs[(t.table_id, m["name"])] = inline_metric_sql(
            m["name"], m["expression"], m["read_as"], _resolve
        )

    ctx.pk_columns[t.table_id] = [
        col["column_name"] for col in t.visible_columns if col.get("is_primary_key")
    ]
    key = {col["column_name"] for col in raw["columns"] if col.get("is_primary_key")}
    if not key <= set(ctx.pk_columns[t.table_id]):
        ctx.partial_keys.add(t.table_id)
    ctx.write_ops[t.table_id] = t.write_ops
    if t.write_limit is not None:
        ctx.write_limits[t.table_id] = t.write_limit  # REQ-2272

    # REQ-1093: carry declared UNIQUE constraints (name + ordered columns) into ctx for pgwire.
    ctx.unique_constraints[t.table_id] = _visible_unique_constraints(t, declared_unique)

    def _nfc_type(nfc: dict) -> str:
        if nfc.get("data_type"):
            return nfc["data_type"]
        if nfc.get("type"):
            return nfc["type"]
        col_key = nfc["column_name"].lower()
        bare_key = col_key[4:] if col_key.startswith("_nf_") else col_key
        meta = t.column_metadata.get(col_key) or t.column_metadata.get(bare_key)
        return meta.data_type if meta else "text"

    ctx.native_filter_columns[t.table_id] = {
        nfc["column_name"]: _nfc_type(nfc) for nfc in t.native_filter_columns
    }
    from provisa.core.parameters import parameter_facts, parameter_names

    ctx.parameters[t.table_id] = tuple(
        parameter_facts({**nfc, "data_type": _nfc_type(nfc)} for nfc in t.native_filter_columns)
    )
    # A name a result column is read by stays that column's.
    taken = [
        name
        for col in t.visible_columns
        for name in (
            col["column_name"],
            col.get("alias") or "",
            apply_sql_name(col["column_name"]),
            apply_gql_name(col["column_name"], getattr(t, "gql_convention_override", None)),
        )
        if name
    ]
    names = parameter_names(t.native_filter_columns, taken)
    if names:
        ctx.parameter_names[t.table_id] = names

    for col in t.visible_columns:
        phys = col["column_name"]
        gql = col.get("alias") or apply_gql_name(phys, getattr(t, "gql_convention_override", None))
        if gql != phys:
            ctx.exposed_to_physical[(t.table_id, gql)] = phys
        sql_name = published[phys]
        if sql_name != phys and sql_name != gql:
            ctx.exposed_to_physical[(t.table_id, sql_name)] = phys
        ctx.physical_to_gql[(t.table_id, phys)] = gql
        if col.get("alias"):
            ctx.column_aliases[(t.table_id, phys)] = col["alias"]
        object_fields = col.get("object_fields")
        if object_fields and isinstance(object_fields, list):
            ctx.gql_json_columns.add((t.table_id, gql))
            ctx.served_objects[(t.table_id, gql)] = served_object(
                col, getattr(t, "gql_convention_override", None)
            )
        elif phys in (si.gql_object_columns.get(t.table_name) or {}):
            ctx.served_objects[(t.table_id, phys)] = served_object(
                col, getattr(t, "gql_convention_override", None)
            )

    for col_name in si.gql_object_columns.get(t.table_name) or {}:
        ctx.gql_json_columns.add((t.table_id, col_name))


def _join_field_name(  # REQ-194, REQ-1586
    rel: Mapping,
    tgt_info: _TableInfoProto,
    table_lookup: Mapping[int, _TableInfoProto],
) -> str:
    """The field name this relationship registers its join under.

    An FK edge is named for the table it reaches. A junction-backed edge cannot be: one junction
    table backs several edges between the same pair of tables, and naming them all for the target
    leaves ``ctx.joins`` holding whichever one registered last. Its nominated label names it
    instead — the same nomination the Cypher type takes.
    """
    via_table_name = (
        table_lookup[rel["via_table_id"]].table_name if rel.get("via_table_id") else None
    )
    return relationship_field_name(
        rel["cardinality"],
        target_field_name=unprefixed_field_name(tgt_info.field_name, tgt_info.domain_id),
        graphql_alias=rel.get("graphql_alias"),
        via_label_source=rel.get("via_label_source"),
        via_type_value=rel.get("via_type_value"),
        via_table_name=via_table_name,
        cypher_alias=rel.get("alias"),
    )


def _build_junction_meta(  # REQ-1586
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    rel: Mapping,
    table_lookup: Mapping[int, _TableInfoProto],
    physical_map: dict[tuple[str, str], str],
    marked: frozenset[int],
) -> JunctionMeta | None:
    """Resolve a relationship row's junction declaration into a JunctionMeta. ``marked``: the
    tables named by their catalog (:func:`_mark_named_by_catalog`).

    Returns None when the row declares no junction. A declared junction whose table is not in
    ``table_lookup`` is not visible to this role, so the edge itself is not registered — the caller
    distinguishes that from "no junction" by checking ``rel["via_table_id"]``.
    """
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    via_id = rel.get("via_table_id")
    if not via_id or via_id not in table_lookup:
        return None
    via_info = table_lookup[via_id]
    via_physical = physical_table_name(physical_map, via_info.source_id, via_info.table_name)
    via_meta = TableMeta(
        table_id=via_info.table_id,
        field_name=via_info.field_name,
        type_name=via_info.type_name,
        source_id=via_info.source_id,
        catalog_name=_catalog_of(si, via_info.source_id, via_physical),
        schema_name=via_info.schema_name,
        table_name=via_physical,
        domain_id=via_info.domain_id,
        original_table_name=via_info.table_name if via_physical != via_info.table_name else "",
        named_by_catalog=via_info.table_id in marked,
    )
    from provisa.compiler.naming import apply_gql_name

    src_keys = key_list(rel["via_source_column"])
    tgt_keys = key_list(rel["via_target_column"])
    keys = {*src_keys, *tgt_keys}
    type_column = rel.get("via_type_column") or None
    if type_column:
        # The discriminator is fixed for this edge by via_type_value, so it carries no information
        # as an attribute.
        keys.add(type_column)
    convention = getattr(via_info, "gql_convention_override", None)
    attributes = tuple(
        (col.get("alias") or apply_gql_name(col["column_name"], convention), col["column_name"])
        for col in via_info.visible_columns
        if col["column_name"] not in keys
    )

    def column_type(table_id: int, column: str) -> str:
        info = table_lookup[table_id]
        return _lookup_column_type(
            si,
            table_id,
            column,
            catalog=lowered_catalog(si.source_catalogs, info.source_id),
            schema=info.schema_name,
            table=info.table_name,
        )

    def pair_types(
        junction_keys: tuple[str, ...], end_id: int, end_column: str
    ) -> tuple[tuple[str, str], ...]:
        # Positionally, as the joins pair them (sql_where.junction_hop); unequal lengths are a
        # malformed declaration and are refused.
        return tuple(
            (column_type(via_id, v), column_type(end_id, e))
            for v, e in zip(junction_keys, key_list(end_column), strict=True)
        )

    return JunctionMeta(
        table=via_meta,
        source_columns=src_keys,
        target_columns=tgt_keys,
        source_types=pair_types(src_keys, rel["source_table_id"], rel["source_column"]),
        target_types=pair_types(tgt_keys, rel["target_table_id"], rel["target_column"]),
        type_column=type_column,
        type_value=rel.get("via_type_value") or None,
        attributes=attributes,
        # A type column the table does not expose is no property of the relationship.
        type_attribute=next(
            (
                col.get("alias") or apply_gql_name(col["column_name"], convention)
                for col in via_info.visible_columns
                if col["column_name"] == type_column
            ),
            None,
        ),
        label_source=rel["via_label_source"],
        label_fixed=rel.get("alias") or "",
    )


class ModelNotServable(ValueError):
    """A model the schema build refuses to serve, naming why (``code`` and ``params``). The
    build runs as a request is authenticated, so the refusal is the answer every request is
    given until the model is corrected -- named, never the catch-all's "Internal server error"."""

    code: str
    params: dict[str, str]


class RelationshipFieldTaken(ModelNotServable):
    """Two relationships of one GraphQL type named for one field (REQ-194): refused, naming both,
    rather than one replacing the other in the schema."""

    code = "model.relationship_field_taken"

    def __init__(self, type_name: str, field: str, held_by: str, refused: str) -> None:
        self.type_name = type_name
        self.field = field
        self.held_by = held_by
        self.refused = refused
        self.params = {"type": type_name, "field": field, "held_by": held_by, "refused": refused}
        super().__init__(
            f"relationship {refused!r} would be field {field!r} of {type_name}, which "
            f"relationship {held_by!r} already is: give one of them its own GraphQL alias"
        )


class RelationshipHidesColumn(ModelNotServable):  # REQ-1929
    """A relationship of one GraphQL type named for a field one of its columns already is:
    refused, naming both, rather than the relationship silently hiding the column."""

    code = "model.relationship_hides_column"

    def __init__(self, type_name: str, field: str, refused: str) -> None:
        self.type_name = type_name
        self.field = field
        self.refused = refused
        self.params = {"type": type_name, "field": field, "refused": refused}
        super().__init__(
            f"relationship {refused!r} would be field {field!r} of {type_name}, which a column "
            f"already is: give the relationship its own GraphQL alias"
        )


def _register_relationship_joins(
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    ctx: CompilationContext,
    table_lookup: Mapping[int, _TableInfoProto],
    physical_map: dict[tuple[str, str], str],
    marked: frozenset[int],
) -> None:
    """Register JoinMeta entries for all explicit relationships. ``marked``: the tables named by
    their catalog (:func:`_mark_named_by_catalog`)."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    # (type, field) -> the relationship holding it: two relationships never share a field.
    joined_by: dict[tuple[str, str], str] = {}
    # (table id, GraphQL field) of every column a role reads, as _register_table_in_ctx named it.
    column_fields = {(tid, gql) for (tid, _phys), gql in ctx.physical_to_gql.items()}
    for rel in si.relationships:
        src_id = rel["source_table_id"]
        tgt_id = rel["target_table_id"]
        if src_id not in table_lookup or tgt_id not in table_lookup:
            continue
        if not rel.get("source_column") and not rel.get("target_function_name"):
            continue
        # REQ-1586: a junction-backed edge is only traversable when the junction table is visible;
        # without it there is no join path at all, so the edge is not registered.
        if not junction_read(rel, table_lookup, si.tables, si.role["id"]):
            continue

        src_info = table_lookup[src_id]
        tgt_info = table_lookup[tgt_id]

        _tgt_physical_name = physical_table_name(
            physical_map, tgt_info.source_id, tgt_info.table_name
        )
        tgt_meta = TableMeta(
            table_id=tgt_info.table_id,
            field_name=tgt_info.field_name,
            type_name=tgt_info.type_name,
            source_id=tgt_info.source_id,
            catalog_name=_catalog_of(si, tgt_info.source_id, _tgt_physical_name),
            schema_name=tgt_info.schema_name,
            table_name=_tgt_physical_name,
            domain_id=tgt_info.domain_id,
            original_table_name=tgt_info.table_name
            if _tgt_physical_name != tgt_info.table_name
            else "",
            named_by_catalog=tgt_info.table_id in marked,
        )

        src_col_type = _lookup_column_type(
            si,
            src_id,
            rel["source_column"],
            catalog=lowered_catalog(si.source_catalogs, src_info.source_id),
            schema=src_info.schema_name,
            table=src_info.table_name,
        )
        tgt_col_type = _lookup_column_type(
            si,
            tgt_id,
            rel["target_column"],
            catalog=lowered_catalog(si.source_catalogs, tgt_info.source_id),
            schema=tgt_info.schema_name,
            table=tgt_info.table_name,
        )

        join_field_name = _join_field_name(rel, tgt_info, table_lookup)
        # REQ-1929: a relationship never hides a column; one named for a column's field is refused.
        if (src_id, join_field_name) in column_fields:
            raise RelationshipHidesColumn(
                src_info.type_name, join_field_name, rel.get("id") or "(unnamed)"
            )
        held = joined_by.get((src_info.type_name, join_field_name))
        if held is not None:
            # Two relationships of one type under one field: the later replaced the earlier and
            # one was gone from the schema, with nothing said. Refused, naming both.
            raise RelationshipFieldTaken(
                src_info.type_name, join_field_name, held, rel.get("id") or "(unnamed)"
            )
        joined_by[(src_info.type_name, join_field_name)] = rel.get("id") or "(unnamed)"
        ctx.joins[(src_info.type_name, join_field_name)] = JoinMeta(
            source_column=rel["source_column"],
            target_column=rel["target_column"],
            source_column_type=src_col_type,
            target_column_type=tgt_col_type,
            target=tgt_meta,
            cardinality=rel["cardinality"],
            cypher_alias=rel.get("alias") or None,
            disable_cypher=rel.get("disable_cypher", False),
            source_json_key=rel.get("source_json_key") or None,
            via=_build_junction_meta(si, rel, table_lookup, physical_map, marked),
            registered=True,
            # REQ-2371: a generated entity relationship carries no kind.
            relation_kind=rel.get("relation_kind"),
        )


def _register_meta_synthetic_joins(
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    ctx: CompilationContext,
    tables: Sequence[_TableInfoProto],
    physical_map: dict[tuple[str, str], str],
) -> _TableInfoProto | None:
    """Inject synthetic _meta join for every non-meta table → meta:registered_tables."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    meta_rt = next(
        (t for t in tables if t.domain_id == "meta" and t.table_name == "registered_tables"),
        None,
    )
    if not meta_rt:
        return None
    meta_tgt = TableMeta(
        table_id=meta_rt.table_id,
        field_name=meta_rt.field_name,
        type_name=meta_rt.type_name,
        source_id=meta_rt.source_id,
        catalog_name=_catalog_of(
            si,
            meta_rt.source_id,
            physical_table_name(physical_map, meta_rt.source_id, meta_rt.table_name),
        ),
        schema_name=meta_rt.schema_name,
        table_name=physical_table_name(physical_map, meta_rt.source_id, meta_rt.table_name),
        domain_id=meta_rt.domain_id,
    )
    # Each registration answers the name its table is queried by (table_query_name), from the
    # same naming as the table's _name_, by table id: nothing stored, so nothing goes stale. A
    # name resolves to one table, so (domain_id, table_query_name) is a key, and every table
    # links to its registration on that pair -- the pgwire catalog publishes it as a foreign key.
    names = {t.table_id: ctx.virtual_columns[t.table_id]["_name_"] for t in tables}
    ctx.row_virtual_columns[meta_rt.table_id] = {_QUERY_NAME: ("id", names)}
    ctx.unique_constraints.setdefault(meta_rt.table_id, []).append(
        (f"uq_registered_tables_{_QUERY_NAME}", ["domain_id", _QUERY_NAME])
    )
    target_expr = exp.Tuple(expressions=[hole_column("domain_id"), query_name_case(names)])
    for t in tables:
        if t.domain_id == "meta":
            continue
        pair = exp.Tuple(expressions=[str_value(t.domain_id), str_value(names[t.table_id])])
        ctx.joins[(t.type_name, "_meta")] = JoinMeta(
            source_column="__table_id__",
            target_column=_QUERY_NAME,
            source_column_type="text",
            target_column_type="text",
            target=meta_tgt,
            cardinality="many-to-one",
            cypher_alias="HAS_TABLE",
            source_expr=pair,
            target_expr=target_expr,
        )
    return meta_rt


def _catalog_of(si: object, source_id: str, physical_name: str) -> str:  # object-ok: SchemaInput
    """The catalog a table is read under: its own when the schema input names one for it (a
    region's ops views, REQ-1922), else its source's."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    own = (si.table_catalogs or {}).get((source_id, physical_name))
    if own is not None:
        return own
    return lowered_catalog(si.source_catalogs, source_id)


_QUERY_NAME = META_QUERY_NAME


def query_name_case(names: dict[int, str]) -> exp.Expr:
    """``CASE <alias hole>."id" WHEN <table id> THEN '<name as queried>' ... END``: a
    registration's table_query_name, from the names this compilation gives the tables it holds
    (NULL for a registration of a table it does not hold)."""
    if not names:
        return exp.Cast(this=exp.Null(), to=bare_type(exp.DType.VARCHAR))
    return exp.Case(
        this=hole_column("id"),
        ifs=[
            exp.If(this=exp.Literal.number(tid), true=str_value(n))
            for tid, n in sorted(names.items())
        ],
    )


def _domain_table() -> exp.Expr:
    """``CONCAT(<alias hole>."domain_id", '.', <alias hole>."table_name")``: a registration's or an
    ops row's ``domain.table``, read under the alias each use fills."""
    return exp.func(
        "CONCAT",
        hole_column("domain_id"),
        exp.Literal.string("."),
        hole_column("table_name"),
        dialect="postgres",
    )


def _register_ops_synthetic_joins(
    si: object,  # object-ok: circular import boundary — SchemaInput imported inside function body
    ctx: CompilationContext,
    tables: Sequence[_TableInfoProto],
    physical_map: dict[tuple[str, str], str],
    meta_rt: _TableInfoProto | None,
) -> None:
    """Inject synthetic traversal joins: registered_tables → ops tables with table_name FK."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    for ops_t in tables:
        if ops_t.domain_id != OPS_DOMAIN_ID:
            continue
        # The link matches the registration's (domain_id, table_name) on the ops row's own pair;
        # a row naming its table otherwise (replica_build_log: source, schema, physical name)
        # has no such pair to match.
        if not {"domain_id", "table_name"} <= {c["column_name"] for c in ops_t.visible_columns}:
            continue
        ops_tgt = TableMeta(
            table_id=ops_t.table_id,
            field_name=ops_t.field_name,
            type_name=ops_t.type_name,
            source_id=ops_t.source_id,
            catalog_name=_catalog_of(
                si,
                ops_t.source_id,
                physical_table_name(physical_map, ops_t.source_id, ops_t.table_name),
            ),
            schema_name=ops_t.schema_name,
            table_name=physical_table_name(physical_map, ops_t.source_id, ops_t.table_name),
            domain_id=ops_t.domain_id,
        )
        _base = bare_field_name(ops_t.field_name, ops_t.domain_id)
        join_field = f"_{_base}"
        if meta_rt:
            ctx.joins[(meta_rt.type_name, join_field)] = JoinMeta(
                source_column="table_name",
                source_expr=_domain_table(),
                target_column="table_name",
                target_expr=_domain_table(),
                source_column_type="text",
                target_column_type="text",
                target=ops_tgt,
                cardinality="one-to-many",
                cypher_alias=f"HAS_{_base.upper()}",
                default_limit=10,
            )


def _epoch_columns(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
) -> dict[tuple[str, str], dict[str, tuple[str, str]]]:
    """REQ-1908: every registered temporal column its source stores as an epoch number, keyed by
    physical (schema, table) and the names emitted SQL uses for it (physical and SQL-exposed). All
    registered tables, not only the role's visible ones: storage is a fact of the table, and an
    RLS predicate may read a column the role cannot select."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    out: dict[tuple[str, str], dict[str, tuple[str, str]]] = {}
    for td in si.tables:
        for col in td.get("columns") or []:
            unit = col.get("epoch_unit")
            if not unit:
                continue
            key = (
                td["schema_name"].lower(),
                physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
            )
            spec = (unit, col["data_type"])
            phys = col["column_name"]
            names = out.setdefault(key, {})
            names[phys.lower()] = spec
            names[(col.get("alias") or apply_sql_name(phys)).lower()] = spec
    return out


def _where_values(  # REQ-221, REQ-2171
    columns: Sequence[tuple[str, str, str | None]], enum_types: dict[str, GraphQLEnumType]
) -> dict[str, WhereValues]:
    """Each column ``(name, data_type, subtype)`` whose where value is not its value, by column
    name: a source enum's (schema_inputs' where filter, by its registered type), its enum's
    values; a money's, its amount."""
    from provisa.compiler.enum_detect import resolve_column_type

    out: dict[str, WhereValues] = {}
    for name, data_type, subtype in columns:
        enum = resolve_column_type(data_type, enum_types)
        if enum is not None:
            out[name] = WhereValues(
                labels={value_name: value.value for value_name, value in enum.values.items()}
            )
        elif subtype == "money":
            out[name] = WhereValues(money=True)
    return out


def _native_array_values(columns: Sequence[Mapping]) -> dict[str, WhereValues]:  # REQ-2398
    """Each column natively PostgreSQL's array of a non-primitive element, by column name: its
    where value is a list of its elements' texts, read as that array type."""
    from provisa.compiler.type_map import native_array_type

    out: dict[str, WhereValues] = {}
    for col in columns:
        native = native_array_type(col)
        if native is not None:
            out[col["column_name"]] = WhereValues(native_array=native)
    return out


def _typed_array_columns(columns: Sequence[Mapping]) -> dict[str, str]:  # REQ-2398
    """Each typed array column's type, the one a where's list compared with it is cast to, by
    column name: a column natively an array of a primitive at its source, as its hidden attributes
    record (REQ-1965), its IR array type (``integer[]``). An array of a subtype (REQ-2171: an
    inet's, a range's) is held as an array of its base, text, which PostgreSQL does not compare
    with the column's own: a PostgreSQL source's, its native array type (``inet[]``), read by the
    type's own input. Its depth is the recorded one: PostgreSQL spells every depth ``inet[]``."""
    from provisa.core.ir_arrays import ARRAY_SUFFIX, column_array_type
    from provisa.core.source_registry import engine_dialect
    from provisa.core.ir_types import element_subtype
    from provisa.core.native_types import natively_nested, parse_native_type

    out: dict[str, str] = {}
    for col in columns:
        native = col.get("native_type")
        if not natively_nested(native):
            continue
        typed = column_array_type(col.get("array_depth"), col.get("element_type"))
        if typed is None:
            continue
        platform = col.get("native_platform")
        held_as_text = (
            platform is not None
            and engine_dialect(platform) == "postgres"
            and element_subtype(native, platform) is not None
        )
        if not held_as_text:
            out[col["column_name"]] = typed.name
            continue
        element = parse_native_type(native)
        while element.element is not None:
            element = element.element
        out[col["column_name"]] = element.spelling + ARRAY_SUFFIX * typed.depth
    return out


def _nested_columns(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
) -> NestedColumns:
    """REQ-1965: every registered column that is natively an array, a struct or a map at its
    source (its native type is recorded), keyed like ``_epoch_columns``. All registered tables,
    not only the role's visible ones: what a column is at its source is a fact of the table."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput
    from provisa.core.native_types import natively_nested

    assert isinstance(si, SchemaInput)
    out: NestedColumns = {}
    for td in si.tables:
        for col in td.get("columns") or []:
            native = col.get("native_type")
            if not natively_nested(native):
                continue  # none recorded, or a character column's (REQ-1961)
            key = (
                td["schema_name"].lower(),
                physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
            )
            nested = NestedColumn(
                native,
                col.get("array_depth") or 0,
                col.get("element_type"),
                col.get("native_platform") or "",
            )
            phys = col["column_name"]
            names = out.setdefault(key, {})
            names[phys.lower()] = nested
            names[(col.get("alias") or apply_sql_name(phys)).lower()] = nested
    return out


def _drifted_columns(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
) -> DriftedColumns:
    """REQ-2320: every registered column whose type at its source is no longer its recorded one,
    keyed like ``_nested_columns``. All registered tables: a drift is a fact of the table."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    out: DriftedColumns = {}
    for td in si.tables:
        for col in td.get("columns") or []:
            found = drifted(td["table_name"], col)
            if found is None:
                continue
            key = (
                td["schema_name"].lower(),
                physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
            )
            phys = col["column_name"]
            names = out.setdefault(key, {})
            names[phys.lower()] = found
            names[(col.get("alias") or apply_sql_name(phys)).lower()] = found
    return out


def _columns_of_subtypes(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
    kept: Callable[[Subtype], bool],
) -> SubtypeColumns:
    """REQ-2171: every registered column whose subtype is ``kept``, keyed like
    ``_nested_columns``. All registered tables: a column's subtype is a fact of the table."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput
    from provisa.core.ir_types import SUBTYPES

    assert isinstance(si, SchemaInput)
    out: SubtypeColumns = {}
    for td in si.tables:
        for col in td.get("columns") or []:
            subtype = col.get("subtype")
            if not subtype or not kept(SUBTYPES[subtype]):
                continue
            key = (
                td["schema_name"].lower(),
                physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
            )
            phys = col["column_name"]
            names = out.setdefault(key, {})
            names[phys.lower()] = subtype
            names[(col.get("alias") or apply_sql_name(phys)).lower()] = subtype
    return out


def _registered_columns(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
) -> RegisteredColumns:
    """REQ-2171: the stored name of every column of each registered table that its relation holds,
    keyed like ``_columns_of_subtypes``. Two sources' tables of one schema and name are one key: with
    other columns, neither's are known by it."""
    from provisa.compiler.schema_gen import SchemaInput
    from provisa.compiler.stage2 import columns_held

    assert isinstance(si, SchemaInput)
    found: dict[tuple[str, str], set[frozenset[str]]] = {}
    for td in si.tables:
        key = (
            td["schema_name"].lower(),
            physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
        )
        held = columns_held(td["id"], td.get("columns") or [], si.columns_outside_relation)
        found.setdefault(key, set()).add(frozenset(c["column_name"].lower() for c in held))
    return {key: names.pop() for key, names in found.items() if len(names) == 1}


@functools.lru_cache(maxsize=4096)
def _is_instant_type(data_type: str) -> bool:
    """Whether the stored column type ``data_type`` reads as a timestamptz. Kept per type string:
    every role's context is built from the same model's types, one role after another in the
    background after each rebuild (app_loaders.warm_role_surfaces) while requests are served, and
    a type the model has already shown is not tokenized again (REQ-1877). A type sqlglot cannot
    read is not an instant -- as it was before it was kept."""
    import sqlglot.expressions as exp
    from sqlglot.errors import SqlglotError

    try:
        kind = exp.DataType.build(data_type, dialect="postgres")
    except (SqlglotError, ValueError):
        return False
    return kind.is_type(exp.DataType.Type.TIMESTAMPTZ)


def _instant_columns(
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    physical_map: dict[tuple[str, str], str],
) -> SubtypeColumns:
    """REQ-2171: every registered column whose type is timestamptz, keyed like
    ``_columns_of_subtypes``, for to_json to be told what it reads (compiler.json_instants)."""
    from provisa.compiler.json_instants import INSTANT
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    out: SubtypeColumns = {}
    for td in si.tables:
        typed = {m.column_name.lower(): m.data_type for m in si.column_types.get(td["id"]) or []}
        for col in td.get("columns") or []:
            phys = col["column_name"]
            if not _is_instant_type(typed.get(phys.lower()) or ""):
                continue
            key = (
                td["schema_name"].lower(),
                physical_table_name(physical_map, td["source_id"], td["table_name"]).lower(),
            )
            names = out.setdefault(key, {})
            names[phys.lower()] = INSTANT
            names[(col.get("alias") or apply_sql_name(phys)).lower()] = INSTANT
    return out


def build_context(  # REQ-008, REQ-009, REQ-151, REQ-393
    si: object,  # object-ok: circular-import boundary — SchemaInput imported inside function body
    *,
    found: object = None,  # object-ok: schema_gen.RoleTables, imported inside (circular boundary)
) -> (
    CompilationContext
):  # object-ok: circular import boundary — SchemaInput imported inside function body
    """Build CompilationContext from a SchemaInput.

    This mirrors the logic in schema_gen._build_visible_tables and _assign_names
    to produce the same field_name/type_name mapping. ``found``: ``si``'s tables already found and
    named for the role's other parts (schema_gen.role_tables).
    """
    from provisa.compiler.schema_gen import (
        RoleTables,
        SchemaInput,
        _assign_names,
        _build_visible_tables,
    )

    assert isinstance(si, SchemaInput)
    ctx = CompilationContext(role_id=si.role["id"], exact_decimals=si.exact_decimals)
    ctx.registry = _registry(si)  # REQ-1366

    from provisa.compiler.naming import domain_alias_map as _domain_alias_map

    domain_alias_map = _domain_alias_map(si.domains)
    if found is not None:
        assert isinstance(found, RoleTables)
        tables = found.for_sql()
    else:
        tables = _build_visible_tables(si, for_sql=True)
    if not tables:
        _register_missing_capabilities(si, ctx, domain_alias_map)  # REQ-1132
        return ctx
    if found is None:
        _assign_names(
            tables,
            si.naming_rules,
            domain_prefix=si.domain_prefix,
            domain_alias_map=domain_alias_map,
        )

    table_lookup = {t.table_id: t for t in tables}
    physical_map = getattr(si, "physical_table_map", None) or {}

    # REQ-1093: each table's declared UNIQUE constraints, by id (_visible_unique_constraints).
    declared_unique: dict[int, list[dict]] = {}
    raw: dict[int, dict] = {}
    for tbl in si.tables:
        raw.setdefault(tbl["id"], tbl)
        declared_unique.setdefault(tbl["id"], tbl.get("unique_constraints", []))
    for t in tables:
        _register_table_in_ctx(t, ctx, si, physical_map, declared_unique, raw[t.table_id])
    ctx.node_keys = node_keys(si.tables, si.relationships, si.column_types)
    marked = _mark_named_by_catalog(ctx)  # REQ-039, REQ-1366

    ctx.row_level_tables = si.row_level_tables
    ctx.epoch_columns = _epoch_columns(si, physical_map)
    ctx.nested_columns = _nested_columns(si, physical_map)
    ctx.drifted_columns = _drifted_columns(si, physical_map)
    ctx.subtype_columns = _columns_of_subtypes(si, physical_map, lambda s: s.semantics is not None)
    ctx.registered_columns = _registered_columns(si, physical_map)
    # Money too: an engine may hold it in its source's text form (transpiler.pg_money).
    ctx.read_columns = _columns_of_subtypes(
        si, physical_map, lambda s: s.base == "text" or s.semantics == "money"
    )
    ctx.instant_columns = _instant_columns(si, physical_map)

    _register_relationship_joins(si, ctx, table_lookup, physical_map, marked)
    _register_unserved_ends(si, ctx, table_lookup, domain_alias_map)
    _register_left_out_fields(si, ctx, table_lookup, domain_alias_map)

    meta_rt = _register_meta_synthetic_joins(si, ctx, tables, physical_map)

    _register_ops_synthetic_joins(si, ctx, tables, physical_map, meta_rt)

    ctx.gql_governed_object_cols = si.gql_governed_object_cols or set()
    ctx.columns_outside_relation = si.columns_outside_relation
    _register_missing_capabilities(si, ctx, domain_alias_map)
    _register_listed_only(si, ctx, domain_alias_map)

    return ctx


def _mark_named_by_catalog(ctx: CompilationContext) -> frozenset[int]:  # REQ-039, REQ-1366
    """Mark each table of ``ctx`` whose physical ``schema.table`` names another table
    (stage2.named_by_catalog_ids) as named by its catalog (``TableMeta.named_by_catalog``), under
    every key it is held by; the ids marked, for the tables a join reaches."""
    import dataclasses

    from provisa.compiler.stage2 import named_by_catalog_ids

    marked = named_by_catalog_ids(ctx)
    replaced: dict[int, TableMeta] = {}
    for key, meta in list(ctx.tables.items()):
        if meta.table_id in marked:
            if id(meta) not in replaced:
                replaced[id(meta)] = dataclasses.replace(meta, named_by_catalog=True)
            ctx.tables[key] = replaced[id(meta)]
    return marked


def _registry(
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
) -> tuple[RegisteredTable, ...]:  # REQ-1366
    """Every table of ``si``, served to the role or not, by its stored names and where the engine
    reads it -- the catalog and relation a served table's ``TableMeta`` is given
    (:func:`_register_table_in_ctx`)."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    physical_map = si.physical_table_map or {}
    registry: list[RegisteredTable] = []
    for row in si.tables:
        physical = physical_table_name(physical_map, row["source_id"], row["table_name"])
        registry.append(
            RegisteredTable(
                table_id=row["id"],
                domain_id=row.get("domain_id") or "",
                schema=row.get("schema_name") or "",
                table=row["table_name"],
                catalog=_catalog_of(si, row["source_id"], physical),
                physical=physical,
                source_id=row["source_id"],
            )
        )
    return tuple(registry)


def _register_missing_capabilities(  # REQ-1132
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
    ctx: CompilationContext,
    domain_alias_map: dict[str, str],
) -> None:
    """Every name a statement could give a table of a system domain this role holds no capability
    for, and ``_meta`` when that is meta: the table is in no schema of the role, so a statement
    naming one is refused naming the capability, not as unknown."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    for row in si.tables:
        domain = row["domain_id"]
        if domain not in SYSTEM_DOMAINS or "class_bindings" in row:
            continue
        if reaches_domain(si.role["domain_access"], domain):
            continue
        if domain == META_DOMAIN_ID:
            ctx.missing_capability["_meta"] = domain
        for said in _names_of_table(si, row, domain_alias_map):
            ctx.missing_capability[said] = domain


def _register_unserved_ends(  # REQ-440, REQ-444, REQ-1132
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
    ctx: CompilationContext,
    table_lookup: Mapping[int, _TableInfoProto],
    domain_alias_map: dict[str, str],
) -> None:
    """Every registered relationship from a table the role is served to one it is served no column
    of, in either direction -- but for one hiding its target, one hiding its ends (an entity's,
    generated between two domains: REQ-2281), and one reaching a system domain the role does not
    hold, none of which the role is described (rights.compute_meta_row_scope)."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    rows = {row["id"]: row for row in si.tables}
    for rel in si.relationships:
        ends = (rel["source_table_id"], rel["target_table_id"])
        unserved = [end for end in ends if end not in table_lookup]
        if len(unserved) != 1 or unserved[0] not in rows:
            continue
        (far_id,) = unserved
        # Only a generated relationship states it; to this role it is a name nobody made.
        if rel.get("hide_ends_meta"):
            continue
        if far_id == rel["target_table_id"] and rel["hide_target_meta"]:
            continue
        far = rows[far_id]
        domain = far["domain_id"]
        if domain in SYSTEM_DOMAINS and not reaches_domain(si.role["domain_access"], domain):
            continue
        ctx.unserved_ends.append(
            UnservedEnd(
                rel, far, _field_names(si.naming_rules, si.domain_prefix, far, domain_alias_map)[1]
            )
        )


def _register_left_out_fields(  # REQ-2426
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
    ctx: CompilationContext,
    table_lookup: Mapping[int, _TableInfoProto],
    domain_alias_map: dict[str, str],
) -> None:
    """The GraphQL field each relationship from a served table would be served under where the
    role cannot read its target or its junction (REQ-2426, amended 2026-12-20, EVERY RELATIONSHIP
    IS OPTIONAL, NO ATTRIBUTE): no join is registered for it (_register_relationship_joins), and a
    statement naming it has it left out rather than refused. Named as a served one is
    (_join_field_name), from the registry rows of the ends the role is not served. One hiding its
    ends (REQ-2281) does not exist for a role not served both: its field is an unknown one."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    rows = {row["id"]: row for row in si.tables}
    for rel in si.relationships:
        src_id, tgt_id = rel["source_table_id"], rel["target_table_id"]
        if src_id not in table_lookup or rel.get("target_function_name"):
            continue
        via_id = rel.get("via_table_id")
        if tgt_id in table_lookup and junction_read(rel, table_lookup, si.tables, si.role["id"]):
            continue  # followed: _register_relationship_joins registered it
        if rel.get("hide_ends_meta") and tgt_id not in table_lookup:
            continue
        if tgt_id not in rows or (via_id and via_id not in rows):
            continue  # an end outside the registry: no table it could reach
        target = rows[tgt_id]
        target_field = (
            unprefixed_field_name(table_lookup[tgt_id].field_name, table_lookup[tgt_id].domain_id)
            if tgt_id in table_lookup
            else _field_names(si.naming_rules, si.domain_prefix, target, domain_alias_map)[1]
        )
        field = relationship_field_name(
            rel["cardinality"],
            target_field_name=target_field,
            graphql_alias=rel.get("graphql_alias"),
            via_label_source=rel.get("via_label_source"),
            via_type_value=rel.get("via_type_value"),
            via_table_name=rows[via_id]["table_name"] if via_id else None,
            cypher_alias=rel.get("alias"),
        )
        ctx.left_out_fields[(table_lookup[src_id].type_name, field)] = (
            rel.get("id") or "(unnamed)",
            tgt_id,
        )


def _register_listed_only(  # REQ-1132, REQ-2153
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
    ctx: CompilationContext,
    domain_alias_map: dict[str, str],
) -> None:
    """Every name a statement could give a table this role can only list: it is in no schema of
    the role, so a statement naming one is refused as listed, not as unknown."""
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    for row in si.tables:
        if not lists_table(row) or serves_table(si.role, row) or writes_table(si.role, row):
            continue
        for said in _names_of_table(si, row, domain_alias_map):
            ctx.listed_only[said] = f"{row['domain_id']}.{row['table_name']}"


def _field_names(  # REQ-471, REQ-194, REQ-1366
    naming_rules: list[dict],
    domain_prefix: bool,
    row: Mapping[str, Any],
    domain_alias_map: Mapping[str, str],
) -> tuple[str, str]:
    """The field name the table ``row`` has or would have in a role's schema under the org's
    ``naming_rules`` and ``domain_prefix``, and the same without its domain's prefix: named by
    ``schema_gen.served_field_name``, the rule ``schema_gen._assign_names`` names a table by
    (its convention, its source's, a Hasura preset's names). The save-time row-rule validator
    names a table's fields by this too (compiler.rls_validate, REQ-1366)."""
    from provisa.compiler.schema_gen import ServedTable, served_field_name, table_convention

    served = served_field_name(
        ServedTable(
            row["domain_id"],
            row["table_name"],
            row.get("alias"),
            row.get("schema_name") or "",
            row.get("root_fields") or {},
            table_convention(row),
        ),
        naming_rules,
        domain_prefix,
        domain_alias_map,
    )
    return served.field, served.unprefixed


def _names_of_table(
    si: object,  # object-ok: SchemaInput, imported inside build_context (circular boundary)
    row: dict,
    domain_alias_map: dict[str, str],
) -> set[str]:
    """Every name a statement could give the table ``row``: its field name (named as
    ``schema_gen._assign_names`` names a table), table name, alias, and the qualified names a
    served table answers to (``domain.semantic``, ``domain.table``, ``schema.table``,
    ``catalog.schema.table``: the one rule in :mod:`provisa.compiler.naming`)."""
    from provisa.compiler.naming import (
        apply_sql_name,
        physical_relation_name,
        semantic_relation_names,
        stored_relation_names,
    )
    from provisa.compiler.schema_gen import SchemaInput

    assert isinstance(si, SchemaInput)
    domain = row["domain_id"]
    name, alias = row["table_name"], row.get("alias")
    field_name, unprefixed = _field_names(si.naming_rules, si.domain_prefix, row, domain_alias_map)
    # Its semantic name, as ``semantic_table_name`` reads a served table's: the alias, else
    # the field name without its domain prefix.
    semantic = apply_sql_name(alias or unprefixed)
    return {
        said
        for said in (
            field_name,
            name,
            alias,
            *semantic_relation_names(domain, semantic),
            *stored_relation_names(domain, row["schema_name"], name),
            physical_relation_name(
                _catalog_of(si, row["source_id"], name), row["schema_name"], name
            ),
        )
        if said
    }


# --- AST value extraction ---
