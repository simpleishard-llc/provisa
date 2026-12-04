# Copyright (c) 2026 Kenneth Stott
# Canary: 3893ff95-8953-4806-bf0f-29b64de77d15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL catalog DuckDB population.

Builds the in-memory DuckDB catalog snapshot that answers intercepted
information_schema / pg_catalog queries: the CatalogIndex (single source of
truth for OID/attnum/name mappings) plus every _populate_* table builder.
"""

# Requirements: REQ-127, REQ-128, REQ-363

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import Any

from provisa.core.ir_types import SUBTYPES
from provisa.core.modeling_tags import append_modeling_tag, column_comment
from provisa.core.parameters import describe_limits
from provisa.pgwire.cast_types import described_type, registered_spelling
from provisa.pgwire.catalog_pg17 import RELATIONS, TYPES
from provisa.transpiler.metadata_oids import INFORMATION_SCHEMA_OID, PG_CATALOG_OID, PUBLIC_OID
from provisa.pgwire.catalog_pg17_tables import (
    create_relation,
    insert_rows,
    populate_client_relations,
    populate_unqueried_relations,
)
from provisa.pgwire.catalog_rewrite import _CATALOG_CLASS_OIDS
from provisa.pgwire.function_catalog import populate_functions
from provisa.pgwire.catalog_macros import populate_catalog_macros
from provisa.security.rights import SQL_CATALOG_TABLES, Capability, has_capability
from provisa.pgwire.catalog_privileges import populate_privilege_macros, populate_table_privileges
from provisa.pgwire.catalog_data import (
    served_database_name,
    UNQUERIED_RELATIONS,
    _TABLE_MAP,
    _PG_OID_ATTR_META,
    _PG_SETTINGS_ROWS,
    _PG_SYSTEM_ROLES,
    pg_type_rows,
)
from provisa.pgwire.ext_surfaces import extension_rows
from provisa.core.org_forget import on_forget
from provisa.pgwire.system_tables import _populate_empty_system_tables
from provisa.pgwire.catalog_constraints import (
    _populate_pg_constraint,
    _populate_index_classes,
    _populate_pg_index,
    _populate_is_constraints,
)

log = logging.getLogger(__name__)


# Stable OID assignments for system objects surfaced in pg_class/pg_attribute: PostgreSQL's own for
# the catalogs other relations name by oid (a comment's classoid, a 'pg_type'::regclass), else 8001+
# for pg_catalog tables, 9001+ for information_schema views.
_PG_CAT_TABLE_NAMES: list[str] = sorted(k[1] for k in _TABLE_MAP if k[0] == "pg_catalog")
_PG_CAT_TABLE_OIDS: dict[str, int] = {
    n: _CATALOG_CLASS_OIDS.get(n, 8001 + i) for i, n in enumerate(_PG_CAT_TABLE_NAMES)
}

_IS_VIEW_NAMES: list[str] = [
    "schemata",
    "tables",
    "columns",
    "views",
    "key_column_usage",
    "table_constraints",
    "referential_constraints",
    "role_table_grants",
    "role_column_grants",
    "triggers",
    "sequences",
    "routines",
    "parameters",
    "enabled_roles",
    "applicable_roles",
]
_IS_VIEW_OIDS: dict[str, int] = {n: 9001 + i for i, n in enumerate(_IS_VIEW_NAMES)}


def _physical_to_pg_name(column_type: str) -> str:
    t = column_type.lower().split("(")[0].strip()
    return {
        "varchar": "character varying",
        "char": "character",
        # REQ-1961: a text column recording a character native type is listed as that type.
        "character varying": "character varying",
        "character": "character",
        "bpchar": "character",
        "numeric": "numeric",
        "integer": "integer",
        "int": "integer",
        "bigint": "bigint",
        "smallint": "smallint",
        "boolean": "boolean",
        "double": "double precision",
        "real": "real",
        "date": "date",
        "time": "time without time zone",
        "timestamp": "timestamp without time zone",
        "timestamp with time zone": "timestamp with time zone",
        "timestamptz": "timestamp with time zone",  # REQ-2050
        "decimal": "numeric",
        "json": "json",
        "row": "jsonb",
        "array": "ARRAY",
        "varbinary": "bytea",
        "uuid": "uuid",
        **{name: name for name in SUBTYPES},  # REQ-2171: a subtype is its PostgreSQL type
    }.get(t, "text")


def _physical_to_pg_oid(column_type: str) -> int:
    t = column_type.lower().split("(")[0].strip()
    return {
        "varchar": 1043,
        "char": 1042,  # REQ-1961: char(n) is bpchar; only the quoted "char" is oid 18
        "character varying": 1043,  # REQ-1961
        "character": 1042,
        "bpchar": 1042,
        "numeric": 1700,
        "integer": 23,
        "int": 23,
        "bigint": 20,
        "smallint": 21,
        "boolean": 16,
        "double": 701,
        "real": 700,
        "date": 1082,
        "time": 1083,
        "timestamp": 1114,
        "timestamp with time zone": 1184,
        "timestamptz": 1184,  # REQ-2050
        "decimal": 1700,
        "json": 114,
        "row": 3802,
        "array": 2277,
        "varbinary": 17,
        "uuid": 2950,
        **{name: s.pg_oid for name, s in SUBTYPES.items()},  # REQ-2171
    }.get(t, 25)


class CatalogIndex:  # REQ-532
    """Single source of truth for all OID/attnum/name mappings used by catalog populate functions."""

    __slots__ = (
        "tables",
        "all_cols",
        "table_id_to_oid",
        "toid_to_table",
        "col_attnum",
        "attnum_to_col",
        "ns_map",
        "metric_oids",
        "database",
    )

    def __init__(self, database: str) -> None:
        # REQ-588: the served database, every catalog the index lists its tables and schemas under.
        self.database = database
        self.tables: list[tuple] = []
        self.all_cols: list[tuple] = []
        self.table_id_to_oid: dict[int, int] = {}
        self.toid_to_table: dict[int, tuple] = {}
        self.col_attnum: dict[tuple[int, str], int] = {}
        self.attnum_to_col: dict[tuple[int, int], str] = {}
        self.ns_map: dict[str, int] = {
            "pg_catalog": PG_CATALOG_OID,
            "information_schema": INFORMATION_SCHEMA_OID,
            "public": PUBLIC_OID,
        }
        # REQ-1319: metric name -> relation OID for the reserved `metrics` namespace.
        self.metric_oids: dict[str, int] = {}


def _build_catalog_index(
    ctx,
    col_types: dict,
    metrics: list | None = None,
    *,
    database: str,
    masked: frozenset[tuple[int, str]],
) -> CatalogIndex:  # REQ-128, REQ-363
    """Build the CatalogIndex once. All populate functions read from it — nothing recomputes.
    A column the role reads under a mask (``masked``: table id, column) is listed nullable,
    whatever it declares (REQ-2131)."""
    from provisa.compiler.naming import domain_to_sql_name, apply_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    idx = CatalogIndex(database)
    if not ctx:
        return idx

    # Assign stable namespace OIDs — sort extra schemas so OIDs don't depend on iteration order.
    extra_schemas: set[str] = set()
    for tm in ctx.tables.values():
        raw = tm.domain_id or tm.schema_name or "public"
        sch = domain_to_sql_name(raw)
        if sch not in idx.ns_map:
            extra_schemas.add(sch)
    _ns_extra = 2201
    for sch in sorted(extra_schemas):
        idx.ns_map[sch] = _ns_extra
        _ns_extra += 1

    seen_table_ids: set[int] = set()

    for tm in ctx.tables.values():
        if tm.table_id in seen_table_ids:
            continue
        seen_table_ids.add(tm.table_id)
        if (tm.domain_id, tm.original_table_name or tm.table_name) in SQL_CATALOG_TABLES:
            continue  # REQ-2190: the catalog's own views are no table of it
        cat = idx.database
        raw_schema = tm.domain_id or tm.schema_name or "public"
        sch = domain_to_sql_name(raw_schema)
        tname = semantic_table_name(tm)
        toid = 16384 + tm.table_id

        idx.tables.append((cat, sch, tname, tm.table_id, toid))
        idx.table_id_to_oid[tm.table_id] = toid
        idx.toid_to_table[toid] = (cat, sch, tname)

        _p2s_raw = getattr(ctx, "physical_to_sql", None)
        _p2s: dict = _p2s_raw if isinstance(_p2s_raw, dict) else {}
        real_cols = col_types.get(tm.table_id, [])
        for i, col in enumerate(real_cols, 1):
            phys = col.column_name
            # Skip columns not visible to this role (absent from physical_to_sql).
            if _p2s and (tm.table_id, phys) not in _p2s:
                continue
            if (tm.table_id, phys) in ctx.columns_outside_relation:
                continue  # registered, but the relation a statement reads does not hold it
            exposed = _p2s.get((tm.table_id, phys)) or apply_sql_name(phys)
            # REQ-2171: a subtyped column is listed as its subtype's PostgreSQL type; REQ-1961: a
            # text column recording a character native type as that type.
            listed_type = col.subtype or registered_spelling(col.data_type, col.native_type)
            nullable = col.is_nullable or (tm.table_id, phys) in masked  # REQ-2131
            idx.all_cols.append((toid, exposed, listed_type, nullable, i))
            idx.col_attnum[(toid, exposed)] = i
            idx.attnum_to_col[(toid, i)] = exposed

        virtual = [
            *getattr(ctx, "virtual_columns", {}).get(tm.table_id, {}),
            *getattr(ctx, "row_virtual_columns", {}).get(tm.table_id, {}),
        ]
        for j, vcol in enumerate(virtual, len(real_cols) + 1):
            idx.all_cols.append((toid, vcol, "varchar", True, j))
            idx.col_attnum[(toid, vcol)] = j
            idx.attnum_to_col[(toid, j)] = vcol

    # REQ-1319: reserved `metrics` namespace — one relation per visible metric with a single
    # `value` column. Dimensions are caller-chosen at query time, so they cannot be
    # enumerated as columns. Relation OIDs live in a dedicated 60000+ range, disjoint from
    # the 16384+table_id user tables and the 8001/9001 system objects.
    if metrics:
        idx.ns_map["metrics"] = _ns_extra
        for i, m in enumerate(sorted(metrics, key=lambda m: m.name)):
            toid = 60000 + i
            idx.tables.append((idx.database, "metrics", m.name, toid, toid))
            idx.toid_to_table[toid] = (idx.database, "metrics", m.name)
            idx.metric_oids[m.name] = toid
            # A metric with no declared datatype surfaces as double — the natural type of
            # an aggregate value; the design mandates this default (REQ-1319: datatype is
            # optional in the Metric model but pg_attribute requires a type).
            idx.all_cols.append((toid, "value", m.datatype or "double", True, 1))
            idx.col_attnum[(toid, "value")] = 1
            idx.attnum_to_col[(toid, 1)] = "value"

    return idx


def _populate_is_schemata(db, idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _is_schemata (
        catalog_name VARCHAR, schema_name VARCHAR, schema_owner VARCHAR,
        default_character_set_catalog VARCHAR, default_character_set_schema VARCHAR,
        default_character_set_name VARCHAR, sql_path VARCHAR)""")
    seen_schemas: set[tuple] = {(c, s) for c, s, *_ in idx.tables}
    # Always include schemas from the namespace map (public, information_schema, pg_catalog).
    for ns in idx.ns_map:
        seen_schemas.add((idx.database, ns))
    if seen_schemas:
        db.executemany(
            "INSERT INTO _is_schemata VALUES (?,?,'provisa',NULL,NULL,NULL,NULL)",
            list(seen_schemas),
        )


def _populate_is_tables(db, idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _is_tables (
        table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR, table_type VARCHAR,
        self_referencing_column_name VARCHAR, reference_generation VARCHAR,
        user_defined_type_catalog VARCHAR, user_defined_type_schema VARCHAR,
        user_defined_type_name VARCHAR, is_insertable_into VARCHAR,
        is_typed VARCHAR, commit_action VARCHAR)""")
    if idx.tables:
        db.executemany(
            "INSERT INTO _is_tables VALUES (?,?,?,'BASE TABLE',NULL,NULL,NULL,NULL,NULL,'YES','NO',NULL)",
            [(row[0], row[1], row[2]) for row in idx.tables],
        )


def _populate_is_columns(db, idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _is_columns (
        table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
        column_name VARCHAR, ordinal_position INTEGER, column_default VARCHAR,
        is_nullable VARCHAR, data_type VARCHAR,
        character_maximum_length INTEGER, character_octet_length INTEGER,
        numeric_precision INTEGER, numeric_precision_radix INTEGER, numeric_scale INTEGER,
        datetime_precision INTEGER, interval_type VARCHAR, interval_precision INTEGER,
        character_set_catalog VARCHAR, character_set_schema VARCHAR, character_set_name VARCHAR,
        collation_catalog VARCHAR, collation_schema VARCHAR, collation_name VARCHAR,
        domain_catalog VARCHAR, domain_schema VARCHAR, domain_name VARCHAR,
        udt_catalog VARCHAR, udt_schema VARCHAR, udt_name VARCHAR,
        scope_catalog VARCHAR, scope_schema VARCHAR, scope_name VARCHAR,
        maximum_cardinality INTEGER, dtd_identifier VARCHAR,
        is_self_referencing VARCHAR, is_identity VARCHAR, identity_generation VARCHAR,
        identity_start VARCHAR, identity_increment VARCHAR, identity_maximum VARCHAR,
        identity_minimum VARCHAR, identity_cycle VARCHAR, is_generated VARCHAR,
        generation_expression VARCHAR, is_updatable VARCHAR)""")
    col_rows = []
    for toid, col_name, col_type, is_nullable, ordinal in idx.all_cols:
        c, s, t = idx.toid_to_table.get(toid, (idx.database, "public", ""))
        pg_type = _physical_to_pg_name(col_type)
        null_str = "YES" if is_nullable else "NO"
        col_rows.append(
            (
                c,
                s,
                t,
                col_name,
                ordinal,
                None,
                null_str,
                pg_type,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                pg_type,
                None,
                None,
                None,
                None,
                str(ordinal),
                "NO",
                "NO",
                None,
                None,
                None,
                None,
                None,
                "NO",
                "NEVER",
                None,
                "YES",
            )
        )
    if col_rows:
        db.executemany(insert_rows("_is_columns", 44), col_rows)


def _populate_pg_namespace(db, idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _pg_namespace (
        oid INTEGER, nspname VARCHAR, nspowner INTEGER, nspacl VARCHAR[])""")
    ns_rows = [(oid, name, 10, None) for name, oid in idx.ns_map.items()]
    db.executemany("INSERT INTO _pg_namespace VALUES (?,?,?,?)", ns_rows)


def _populate_pg_class(db, idx: CatalogIndex, row_counts: dict[int, float] | None = None) -> None:
    db.execute("""CREATE TABLE _pg_class (
        oid INTEGER, relname VARCHAR, relnamespace INTEGER, reltype INTEGER,
        reloftype INTEGER, relowner INTEGER, relam INTEGER, relfilenode INTEGER,
        reltablespace INTEGER, relpages INTEGER, reltuples REAL, relallvisible INTEGER,
        reltoastrelid INTEGER, relhasindex BOOLEAN, relisshared BOOLEAN,
        relpersistence VARCHAR, relkind VARCHAR, relnatts INTEGER, relchecks SMALLINT,
        relhasrules BOOLEAN, relhastriggers BOOLEAN, relhassubclass BOOLEAN,
        relrowsecurity BOOLEAN, relforcerowsecurity BOOLEAN, relispopulated BOOLEAN,
        relreplident VARCHAR, relispartition BOOLEAN, relrewrite INTEGER,
        relfrozenxid INTEGER, relminmxid INTEGER, relacl VARCHAR[],
        reloptions VARCHAR[], relpartbound VARCHAR)""")
    natts_by_toid: dict[int, int] = {}
    for col in idx.all_cols:
        natts_by_toid[col[0]] = natts_by_toid.get(col[0], 0) + 1
    pg_class_rows = []
    for _, s, t, _, toid in idx.tables:
        ns_oid = idx.ns_map.get(s, 2200)
        natts = natts_by_toid.get(toid, 0)
        reltuples = float(row_counts.get(toid, 0.0)) if row_counts else 0.0
        pg_class_rows.append(
            (
                toid,
                t,
                ns_oid,
                toid + 100000,
                0,
                10,
                0,
                toid,
                0,
                0,
                reltuples,
                0,
                0,
                False,
                False,
                "p",
                "r",
                natts,
                0,
                False,
                False,
                False,
                False,
                False,
                True,
                "d",
                False,
                0,
                0,
                0,
                None,
                None,
                None,
            )
        )
    for vname, oid in _IS_VIEW_OIDS.items():
        natts = len(RELATIONS[("information_schema", vname)])
        pg_class_rows.append(
            (
                oid,
                vname,
                INFORMATION_SCHEMA_OID,
                oid + 100000,
                0,
                10,
                0,
                oid,
                0,
                0,
                0.0,
                0,
                0,
                False,
                False,
                "p",
                "v",
                natts,
                0,
                False,
                False,
                False,
                False,
                False,
                True,
                "d",
                False,
                0,
                0,
                0,
                None,
                None,
                None,
            )
        )
    for tname, oid in _PG_CAT_TABLE_OIDS.items():
        natts = len(RELATIONS[("pg_catalog", tname)])
        pg_class_rows.append(
            (
                oid,
                tname,
                11,
                oid + 100000,
                0,
                10,
                0,
                oid,
                0,
                0,
                0.0,
                0,
                0,
                False,
                False,
                "p",
                "r",
                natts,
                0,
                False,
                False,
                False,
                False,
                False,
                True,
                "d",
                False,
                0,
                0,
                0,
                None,
                None,
                None,
            )
        )
    if pg_class_rows:
        db.executemany(insert_rows("_pg_class", 33), pg_class_rows)


def _populate_pg_description(
    db,
    idx: CatalogIndex,
    raw_tables: list,
    raw_domains: list | None = None,
    metrics: list | None = None,
) -> None:
    from provisa.compiler.naming import domain_to_sql_name

    tid_desc: dict[int, str] = {}
    tid_col_desc: dict[int, dict[str, str]] = {}
    for rt in raw_tables:
        _tid = rt["id"] if isinstance(rt, dict) else getattr(rt, "id", None)
        _tdesc = rt.get("description") if isinstance(rt, dict) else getattr(rt, "description", None)
        _cols = rt["columns"] if isinstance(rt, dict) else getattr(rt, "columns", [])
        if _tid is None:
            continue
        # REQ-1320: role/SCD mode ride the catalog description so BI tools that infer
        # star shapes read them instead of guessing — same suffix as GraphQL docs.
        _role = (
            rt.get("modeling_role") if isinstance(rt, dict) else getattr(rt, "modeling_role", None)
        )
        _hist = (
            rt.get("modeling_history")
            if isinstance(rt, dict)
            else getattr(rt, "modeling_history", None)
        )
        # REQ-1415: the table's tag ids follow the role in the same suffix.
        _tags = (rt.get("tags") if isinstance(rt, dict) else getattr(rt, "tags", None)) or ()
        # REQ-1986: a table that requires parameters says so in its comment, and what it
        # therefore cannot give.
        _tdesc = describe_limits(_tdesc, _cols)
        if _role or _tags:
            _tdesc = append_modeling_tag(_tdesc, _role, _hist, _tags)
        if _tdesc:
            tid_desc[_tid] = _tdesc
        cdesc: dict[str, str] = {}
        for col in _cols:
            _cname = col["column_name"] if isinstance(col, dict) else getattr(col, "name", "")
            _cdesc = (
                col.get("description")
                if isinstance(col, dict)
                else getattr(col, "description", None)
            )
            _ctags = (
                col.get("tags") if isinstance(col, dict) else getattr(col, "tags", None)
            ) or ()
            _cdesc = column_comment(_cdesc, _role, _ctags)  # REQ-1415
            if _cdesc:
                cdesc[_cname] = _cdesc
        if cdesc:
            tid_col_desc[_tid] = cdesc

    desc_rows: list[tuple] = []

    # Namespace (schema/domain) descriptions
    for dom in raw_domains or []:
        _did = dom["id"] if isinstance(dom, dict) else getattr(dom, "id", None)
        _ddesc = (
            dom.get("description") if isinstance(dom, dict) else getattr(dom, "description", None)
        )
        if not _did or not _ddesc:
            continue
        ns_oid = idx.ns_map.get(domain_to_sql_name(_did))
        if ns_oid is not None:
            desc_rows.append((ns_oid, _CATALOG_CLASS_OIDS["pg_namespace"], 0, _ddesc))

    for _, _, _, table_id, toid in idx.tables:
        tdesc = tid_desc.get(table_id)
        if tdesc:
            desc_rows.append((toid, _CATALOG_CLASS_OIDS["pg_class"], 0, tdesc))
        for cname, cdesc_val in (tid_col_desc.get(table_id) or {}).items():
            attnum = idx.col_attnum.get((toid, cname))
            if attnum is not None:
                desc_rows.append((toid, _CATALOG_CLASS_OIDS["pg_class"], attnum, cdesc_val))

    # REQ-1319: metric relation descriptions — description, else ai_context (the definition
    # text written for AI consumers; the design mandates this fallback so an AI-documented
    # metric is never undescribed in the served catalog).
    for m in metrics or []:
        m_toid = idx.metric_oids.get(m.name)
        text = m.description or m.ai_context
        if m_toid is not None and text:
            desc_rows.append((m_toid, _CATALOG_CLASS_OIDS["pg_class"], 0, text))

    if desc_rows:
        db.executemany("INSERT INTO _pg_description VALUES (?,?,?,?)", desc_rows)


def _attribute_row(
    attrelid: int,
    attname: str,
    atttypid: int,
    attnum: int,
    storage: tuple[int, bool, str, str],
    atttypmod: int = -1,
    attnotnull: bool = False,
) -> tuple:
    """One _pg_attribute row, in PostgreSQL 17's order, of a plain column: no compression method
    (attcompression is the empty "char"), no statistics target set (attstattarget is NULL since
    PostgreSQL 17), no value stored for rows older than the column (attmissingval)."""
    attlen, attbyval, attalign, attstorage = storage
    return (
        attrelid,
        attname,
        atttypid,
        attlen,
        attnum,
        -1,  # attcacheoff
        atttypmod,
        0,  # attndims
        attbyval,
        attalign,
        attstorage,
        "",  # attcompression
        attnotnull,
        False,  # atthasdef
        False,  # atthasmissing
        "",  # attidentity
        "",  # attgenerated
        False,  # attisdropped
        True,  # attislocal
        0,  # attinhcount
        0,  # attcollation
        None,  # attstattarget
        None,  # attacl
        None,  # attoptions
        None,  # attfdwoptions
        None,  # attmissingval
    )


_PG_ATTRIBUTE_WIDTH = len(RELATIONS[("pg_catalog", "pg_attribute")])
_ATTRIBUTE_BATCH = 1024


def _insert_attributes(db, rows: list[tuple]) -> None:
    """One statement per batch: a row at a time, the system relations' columns alone were most of
    the time a catalog build took (REQ-2167: DBeaver waits on the build when it connects)."""
    at = 0
    while at < len(rows):
        # A batch of a power-of-two size: few statement shapes, each built once (insert_rows).
        size = min(_ATTRIBUTE_BATCH, 1 << ((len(rows) - at).bit_length() - 1))
        batch = rows[at : at + size]
        at += size
        db.execute(
            insert_rows("_pg_attribute", _PG_ATTRIBUTE_WIDTH, len(batch)),
            [value for values in batch for value in values],
        )


def _populate_pg_attribute(db, idx: CatalogIndex) -> None:
    create_relation(db, "pg_catalog", "pg_attribute")
    attr_rows = []
    for toid, col_name, col_type, is_nullable, ordinal in idx.all_cols:
        pg_oid = _physical_to_pg_oid(col_type)
        # REQ-1961: a sized numeric's typmod and a character type's length, as pgwire sends them.
        described = described_type(col_type)
        typmod = described.typmod if described is not None and described.oid == pg_oid else -1
        storage = _PG_OID_ATTR_META.get(pg_oid, (-1, False, "i", "x"))
        attr_rows.append(
            _attribute_row(toid, col_name, pg_oid, ordinal, storage, typmod, not is_nullable)
        )
    _insert_attributes(db, attr_rows)


def _type_storage(type_oid: int) -> tuple[int, bool, str, str]:
    """A PostgreSQL 17 type's (typlen, typbyval, typalign, typstorage)."""
    _ns, _name, length, _kind, _category, _notnull, _base, byval, align, storage, *_ = TYPES[
        type_oid
    ]
    return length, byval, align, storage


def _populate_system_attributes(db) -> None:  # REQ-2167
    """Each pg_catalog and information_schema relation's columns, as PostgreSQL 17 declares them
    (what SELECT * from one sends), so a client describing one is told what it will read."""
    _insert_attributes(
        db,
        [
            _attribute_row(relid, column, type_oid, attnum, _type_storage(type_oid))
            for schema, relations in (
                ("information_schema", _IS_VIEW_OIDS),
                ("pg_catalog", _PG_CAT_TABLE_OIDS),
            )
            for name, relid in relations.items()
            for attnum, (column, _, type_oid) in enumerate(RELATIONS[(schema, name)], 1)
        ],
    )


# PostgreSQL 17's subscripting functions (pg_type.dat's typsubscript): an array's, a fixed-length
# type's that subscripts as an array of its parts, and jsonb's.
_ARRAY_SUBSCRIPT_HANDLER = 6179
_RAW_ARRAY_SUBSCRIPT_HANDLER = 6180
_JSONB_SUBSCRIPT_HANDLER = 6098
_JSONB_OID = 3802
#: name, point, lseg, box and line.
_RAW_ARRAY_TYPES = frozenset({19, 600, 601, 603, 628})


def _subscript_handler(oid: int, category: str, base: int) -> int:
    """pg_type.typsubscript: 0 (written "-") for a type that takes no subscript. A domain
    subscripts as its base type does."""
    subscripted = base or oid
    if subscripted == _JSONB_OID:
        return _JSONB_SUBSCRIPT_HANDLER
    if subscripted in _RAW_ARRAY_TYPES:
        return _RAW_ARRAY_SUBSCRIPT_HANDLER
    return _ARRAY_SUBSCRIPT_HANDLER if category == "A" else 0


def _element_type(oid: int) -> int:
    """pg_type.typelem: the element type of an array type (oidvector and int2vector too), as
    PostgreSQL 17 records it; 0 for any other type."""
    entry = TYPES.get(oid)
    return 0 if entry is None or entry[4] != "A" else entry[10]


def _populate_pg_type(db) -> None:
    create_relation(db, "pg_catalog", "pg_type")
    db.executemany(
        insert_rows("_pg_type", len(RELATIONS[("pg_catalog", "pg_type")])),
        [
            (
                oid,
                name,
                ns,
                10,
                ln,
                byval,
                tt,
                cat,
                False,
                True,
                ",",
                0,
                _subscript_handler(oid, cat, base),
                _element_type(oid),
                0,
                # regproc: no I/O functions are listed (0, whose text form is "-").
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                align,
                storage,
                nn,
                base,
                -1,
                0,
                0,
                None,
                None,
                None,
            )
            for oid, name, ns, ln, tt, cat, nn, base, byval, align, storage in pg_type_rows()
        ],
    )


def _populate_pg_extension(db) -> None:
    """Advertise every enabled extension surface in _pg_extension (REQ-892)."""
    rows = extension_rows()
    if rows:
        db.executemany("INSERT INTO _pg_extension VALUES (?,?,?,?,?,?,?,?)", rows)


#: What pg_roles shows of every role's password, whatever it is.
_MASKED = "********"


def _populate_pg_roles_and_database(db, role_id: str, state=None) -> None:
    create_relation(db, "pg_catalog", "pg_roles")

    rows: list[tuple] = []
    seen_names: set[str] = set()
    # Provisa roles from state (all defined roles, not just the connected one)
    _roles_attr = getattr(state, "roles", None)
    provisa_roles = list(_roles_attr.values()) if isinstance(_roles_attr, dict) else []
    for i, role in enumerate(provisa_roles):
        rname = role["id"] if isinstance(role, dict) else getattr(role, "id", None)
        if not rname or rname in seen_names:
            continue
        seen_names.add(rname)
        roid = 10 + i
        rows.append(
            (roid, rname, False, True, False, False, True, False, -1, _MASKED, None, False, None)
        )
    # Ensure the connected role is present even if state.roles is empty
    if role_id not in seen_names:
        rows.append(
            (10, role_id, False, True, False, False, True, False, -1, _MASKED, None, False, None)
        )
        seen_names.add(role_id)
    # Standard PG system roles
    for oid, name, sup, inh, crrole, crdb, login, repl, conn, byp in _PG_SYSTEM_ROLES:
        if name not in seen_names:
            rows.append(
                (oid, name, sup, inh, crrole, crdb, login, repl, conn, _MASKED, None, byp, None)
            )
            seen_names.add(name)

    db.executemany(
        "INSERT INTO _pg_roles (oid, rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, "
        "rolcanlogin, rolreplication, rolconnlimit, rolpassword, rolvaliduntil, rolbypassrls, "
        "rolconfig) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    create_relation(db, "pg_catalog", "pg_user")
    db.execute(
        "INSERT INTO _pg_user SELECT rolname, oid, rolcreatedb, rolsuper, rolreplication, "
        "rolbypassrls, rolpassword, rolvaliduntil, rolconfig FROM _pg_roles WHERE rolcanlogin"
    )
    create_relation(db, "pg_catalog", "pg_database")
    # A libc-provider database (datlocale and daticurules are NULL) with no login event trigger
    # (dathasloginevt) and no recorded collation version.
    db.execute(
        "INSERT INTO _pg_database VALUES (16384,?,10,6,'c',FALSE,TRUE,FALSE,-1,726,1,1663,"
        "'en_US.UTF-8','en_US.UTF-8',NULL,NULL,NULL,NULL)",
        [served_database_name(state)],
    )


def _populate_pg_settings(db) -> None:
    db.execute("""CREATE TABLE _pg_settings (
        name VARCHAR, setting VARCHAR, unit VARCHAR, category VARCHAR,
        short_desc VARCHAR, extra_desc VARCHAR, context VARCHAR,
        vartype VARCHAR, source VARCHAR, min_val VARCHAR, max_val VARCHAR,
        enumvals VARCHAR[], boot_val VARCHAR, reset_val VARCHAR,
        sourcefile VARCHAR, sourceline INTEGER, pending_restart BOOLEAN)""")
    db.executemany(
        insert_rows("_pg_settings", 17),
        _PG_SETTINGS_ROWS,
    )


def _populate_pg_tables_and_am(db, idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _pg_tables (
        schemaname VARCHAR, tablename VARCHAR, tableowner VARCHAR,
        tablespace VARCHAR, hasindexes BOOLEAN, hasrules BOOLEAN,
        hastriggers BOOLEAN, rowsecurity BOOLEAN)""")
    if idx.tables:
        db.executemany(
            "INSERT INTO _pg_tables VALUES (?,?,'provisa',NULL,FALSE,FALSE,FALSE,FALSE)",
            [(row[1], row[2]) for row in idx.tables],
        )
    # amhandler is regproc (an oid) in PG; clients cast/join it numerically,
    # so it must be stored as the builtin proc oid, never the handler name.
    db.execute("""CREATE TABLE _pg_am (
        oid INTEGER, amname VARCHAR, amhandler INTEGER, amtype VARCHAR)""")
    db.executemany(
        "INSERT INTO _pg_am VALUES (?,?,?,?)",
        [
            (2, "heap", 3, "t"),
            (403, "btree", 330, "i"),
            (405, "hash", 331, "i"),
            (783, "gist", 332, "i"),
            (2742, "gin", 333, "i"),
            (4000, "spgist", 334, "i"),
            (3580, "brin", 335, "i"),
        ],
    )


_row_count_cache: dict[tuple[str, str], tuple[float, dict[int, float]]] = {}


@on_forget(size=lambda: len(_row_count_cache))
def _forget_row_counts(org_id: str) -> None:
    for key in [k for k in _row_count_cache if k[0] == org_id]:
        _row_count_cache.pop(key, None)


_ROW_COUNT_TTL = 300.0
# REQ-1905: reltuples is a best-effort estimate for BI tools -- one SHOW STATS FOR engine round-trip
# per visible table. A catalog reflection (SQLAlchemy get_columns, the hstore oid lookup) runs on the
# connection thread inside the request deadline, so an estate with many tables (or a slow/hung stats
# call) could consume the whole deadline and fail the reflection -- and, interrupted before its cache
# write, re-fail every time. The row-count phase is capped here so it can never do that: once the
# budget is spent the remaining tables keep reltuples 0 and the (partial) result is still cached.
_ROW_COUNT_BUDGET_S = 2.0


def _fetch_row_counts(ctx, idx: CatalogIndex, engine_conn) -> dict[int, float]:
    """Fetch row count estimates via SHOW STATS FOR. Returns {toid: row_count}."""
    if ctx is None or engine_conn is None:
        return {}
    table_id_to_meta: dict[int, tuple[str, str, str]] = {
        tm.table_id: (tm.catalog_name, tm.schema_name, tm.table_name) for tm in ctx.tables.values()
    }
    result: dict[int, float] = {}
    deadline = time.monotonic() + _ROW_COUNT_BUDGET_S
    for _, _, _, table_id, toid in idx.tables:
        # Stop issuing engine round-trips once the best-effort budget is spent: the remaining tables
        # keep reltuples 0 and the request deadline is left for the rest of the catalog build and the
        # query. The whole result (partial or not) is cached by the caller, so this is paid at most
        # once per role per TTL, never re-run to re-fail.
        if time.monotonic() >= deadline:
            break
        ref = table_id_to_meta.get(table_id)
        if not ref:
            continue
        cat, sch, tname = ref
        try:
            cur = engine_conn.cursor()
            cur.execute(f'SHOW STATS FOR "{cat}"."{sch}"."{tname}"')
            for row in cur.fetchall():
                if row[0] is None and row[4] is not None:
                    result[toid] = float(row[4])
                    break
        except Exception:  # complexity-gate: allow-ble=1 reason=row-count estimates are best-effort; any engine error (missing table, stats unavailable) leaves the toid absent and reltuples defaults to 0
            pass
    return result


def _row_counts_for(role_id: str, ctx, idx, engine_conn) -> dict[int, float]:
    """The role's row-count estimates, kept for ``_ROW_COUNT_TTL`` by org and role: a role's id is
    its org's (org_admin, sandbox), and one org's estimates are never another's."""
    from provisa.core.request_context import require_current_org

    now = time.monotonic()
    key = (require_current_org(), role_id)
    cached = _row_count_cache.get(key)
    if cached and now - cached[0] < _ROW_COUNT_TTL:
        return cached[1]
    row_counts = _fetch_row_counts(ctx, idx, engine_conn)
    _row_count_cache[key] = (now, row_counts)
    return row_counts


def role_catalog_index(state, role_id: str) -> tuple[object, CatalogIndex, list]:
    """The role's compilation context, its catalog index and the metrics it is served: what a SQL
    surface lists as the role's catalog (pgwire's catalog, Flight SQL's catalog commands,
    REQ-2175)."""
    from provisa.security.masking import columns_masked_for

    ctx = state.contexts.get(role_id)
    col_types: dict = state.schema_build_cache.get("column_types", {})
    # REQ-1319: governed metrics from the loaded config, filtered to the connected role's
    # visible_to before they enter the served catalog. isinstance guard mirrors
    # _populate_pg_roles_and_database — partial/mock states carry no metrics list.
    _metrics_attr = getattr(getattr(state, "config", None), "metrics", None)
    all_metrics = _metrics_attr if isinstance(_metrics_attr, list) else []
    metrics = [m for m in all_metrics if role_id in m.visible_to]
    return (
        ctx,
        _build_catalog_index(
            ctx,
            col_types,
            metrics,
            database=served_database_name(state),
            masked=columns_masked_for(state.masking_rules, role_id),  # REQ-2131
        ),
        metrics,
    )


def _build_catalog_db(role_id: str, state):  # REQ-127, REQ-128, REQ-363
    from provisa.federation.duckdb_backend import local_catalog_connection

    db = local_catalog_connection()
    ctx, idx, metrics = role_catalog_index(state, role_id)

    row_counts = _row_counts_for(role_id, ctx, idx, getattr(state, "engine_conn", None))

    _populate_is_schemata(db, idx)
    _populate_is_tables(db, idx)
    _populate_is_columns(db, idx)
    _populate_pg_namespace(db, idx)
    _populate_pg_class(db, idx, row_counts)
    _populate_pg_attribute(db, idx)
    _populate_system_attributes(db)
    _populate_pg_type(db)
    _populate_empty_system_tables(db)
    roles = getattr(state, "roles", None)
    role = roles.get(role_id) if isinstance(roles, dict) else None
    raw_tables = state.schema_build_cache.get("tables", []) if state else []
    populate_table_privileges(  # REQ-2167: has_table_privilege, pg_get_expr
        db,
        idx,
        ctx,
        raw_tables,
        role_id,
        isinstance(role, dict) and has_capability(role, Capability.WRITE),
    )
    populate_privilege_macros(db, role_id)
    _populate_pg_extension(db)  # REQ-892: advertise enabled extension surfaces
    populate_functions(db, state, role_id, idx.database)  # REQ-872
    raw_domains = state.schema_build_cache.get("domains", []) if state else []
    _populate_pg_description(db, idx, raw_tables, raw_domains, metrics)
    constraint_rows = _populate_pg_constraint(db, ctx, idx)
    _populate_pg_index(db, constraint_rows)
    _populate_index_classes(db, constraint_rows)
    _populate_pg_roles_and_database(db, role_id, state)
    _populate_pg_settings(db)
    _populate_pg_tables_and_am(db, idx)
    _populate_is_constraints(db, constraint_rows, idx)
    populate_client_relations(db)  # REQ-2167
    populate_unqueried_relations(db, UNQUERIED_RELATIONS)
    populate_catalog_macros(db)  # REQ-2167: over the relations above

    return db


# REQ-2167: a role's catalog DB, built once and kept for every catalog statement of the role while
# what it was built from is unchanged -- DBeaver sends dozens on connect, and building the catalog
# for each cost each one. Kept per org and role, the most recently used first out of the bound.
_CATALOG_DB_LIMIT = 256
_catalog_dbs: OrderedDict[tuple[str, str], tuple[tuple[Any, ...], Any]] = OrderedDict()
_catalog_dbs_lock = threading.Lock()


@on_forget(size=lambda: len(_catalog_dbs))
def _forget_catalog_dbs(org_id: str) -> None:
    with _catalog_dbs_lock:
        for key in [k for k in _catalog_dbs if k[0] == org_id]:
            _catalog_dbs.pop(key, None)


def _current_row_counts(role_id: str) -> dict[int, float] | None:
    """The role's row-count estimates while they are current (``_row_counts_for``); None once they
    are due to be fetched again."""
    from provisa.core.request_context import require_current_org

    cached = _row_count_cache.get((require_current_org(), role_id))
    if cached and time.monotonic() - cached[0] < _ROW_COUNT_TTL:
        return cached[1]
    return None


def _catalog_inputs(role_id: str, state) -> tuple[Any, ...]:
    """What a role's catalog DB is built from: the schema generation, and objects compared by
    identity (each replaced, never mutated, when the model is rebuilt); by value the role ids
    (pg_roles lists every role, and a meta-role is added to and dropped from the registry in
    place), the served database and the enabled surfaces."""
    from provisa.pgwire.ext_surfaces import enabled_surface_keys

    registry = state.schema_build_cache
    config = getattr(state, "config", None)
    roles = getattr(state, "roles", None)
    return (
        getattr(state, "schema_boot_id", None),
        getattr(state, "schema_version", None),
        state.contexts.get(role_id),
        registry,
        registry.get("column_types"),
        registry.get("tables"),
        registry.get("domains"),
        config,
        getattr(config, "metrics", None),
        roles,
        frozenset(roles) if isinstance(roles, dict) else None,
        getattr(state, "tracked_functions", None),
        state.masking_rules,  # REQ-2131: a masked column is listed nullable
        _current_row_counts(role_id),
        served_database_name(state),
        enabled_surface_keys(),
    )


def _same_inputs(kept: tuple[Any, ...], now: tuple[Any, ...]) -> bool:
    return len(kept) == len(now) and all(
        a is b or (isinstance(a, (str, int, frozenset)) and a == b) for a, b in zip(kept, now)
    )


def catalog_db_for(role_id: str, state):  # REQ-2167
    """The role's catalog DB, built only when none is kept for what it is built from now. Shared
    by every statement it answers: each runs on its own cursor, and the DB is never closed (it is
    dropped when replaced, a cursor still in use keeping it open). Nothing is kept while the model
    is being rebuilt, or when the row-count estimates were due (the build fetches them anew)."""
    from provisa.core.request_context import require_current_org
    from provisa.pgwire.governed_plan import _rebuild_in_progress

    key = (require_current_org(), role_id)
    inputs = _catalog_inputs(role_id, state)
    with _catalog_dbs_lock:
        kept = _catalog_dbs.get(key)
        if kept is not None and _same_inputs(kept[0], inputs):
            _catalog_dbs.move_to_end(key)
            return kept[1]
    rebuilding = _rebuild_in_progress()
    db = _build_catalog_db(role_id, state)
    if rebuilding or _rebuild_in_progress():
        return db
    built_from = _catalog_inputs(role_id, state)
    with _catalog_dbs_lock:
        _catalog_dbs[key] = (built_from, db)
        _catalog_dbs.move_to_end(key)
        while len(_catalog_dbs) > _CATALOG_DB_LIMIT:
            _catalog_dbs.popitem(last=False)
    return db
