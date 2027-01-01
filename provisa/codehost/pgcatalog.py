# Copyright (c) 2026 Kenneth Stott
# Canary: dd213021-d18a-442f-a08a-277241a2f208
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL catalog of a built host's functions (REQ-2100), as PostgreSQL keeps it.

An engine attaching the host reads its tables from ``pg_catalog`` and ``information_schema``
(a JDBC driver's metadata, DuckDB's postgres scanner, postgres_fdw's IMPORT FOREIGN SCHEMA), and
joins them by PostgreSQL's own object ids. DuckDB's built-in ``pg_catalog`` keeps DuckDB's type ids
instead, so the front end keeps the catalog itself: tables of its in-memory DuckDB under schemas
``pgc`` and ``pgis``, holding each function as a table of schema ``public`` -- its columns the
code's declared names and its ``_nf_`` parameters, typed with PostgreSQL's type ids -- and a
client's catalog statement is rewritten to read them (:func:`rewrite`). ``pg_class.reltuples`` is
each function's row count as last answered, -1 before its first call.

REQ-532: what PostgreSQL itself fixes -- every relation's columns, every type, the type ids, and
which tables a catalog statement reads -- is the shared catalog core's (provisa/pgcatalog_core),
the one Provisa's own catalog reads; this module supplies only the host's objects: its functions'
tables, its database, its owner and its settings.
"""

# Requirements: REQ-2100, REQ-532
from __future__ import annotations

from typing import Any

from sqlglot import exp

from provisa.pgcatalog_core import statements
from provisa.pgcatalog_core.pg17 import RELATIONS, STATIC_ROWS, TYPES
from provisa.pgcatalog_core.relations import create_relation, insert_all, insert_named
from provisa.pgcatalog_core.types import (
    ARRAYS,
    NAMESPACE_OIDS,
    format_type,
    ir_type_oid,
    pg_type_fields,
    pg_type_row,
    standard_type_name,
    storage,
    typname,
)

PUBLIC = "public"
DATABASE = "code"
OWNER = "provisa"
OWNER_OID = 10
#: What the server says it is: a PostgreSQL client reads its version from this.
VERSION = "PostgreSQL 16.0 (Provisa code host)"

#: The first oid of the schemas the functions' tables appear in; public's, as PostgreSQL's.
_FIRST_SCHEMA_OID = 2200
_FIRST_TABLE_OID = 16384
#: Where the host keeps a catalog schema's relations: a schema of its DuckDB of the same tables.
_KEPT = {statements.PG_CATALOG: "pgc", statements.INFORMATION_SCHEMA: "pgis"}

_SETTINGS = [
    ("server_version", "16.0"),
    ("server_version_num", "160000"),
    ("server_encoding", "UTF8"),
    ("client_encoding", "UTF8"),
    ("standard_conforming_strings", "on"),
    ("TimeZone", "UTC"),
    ("DateStyle", "ISO, MDY"),
    ("max_identifier_length", "63"),
]


def _kept(schema: str, name: str) -> str:
    return f"{_KEPT[schema]}.{name}"


def placements(names: dict, schemas: tuple[str, ...]) -> list[tuple[str, str, str]]:
    """Where each of ``names``' functions is a table: ``(schema, relation name, function)``. A
    function is a table of its own name in every one of ``schemas``; one its code binds to a
    relation (REQ-2486, ``@relation``) is that relation, in its schema alone."""
    placed: list[tuple[str, str, str]] = []
    for schema in schemas:
        for function, table in sorted(names.items()):
            bound = table["relation"]
            if bound is None:
                placed.append((schema, function, function))
            elif bound[0] == schema:
                placed.append((schema, bound[1], function))
    return placed


def build(db: Any, names: dict, schemas: tuple[str, ...]) -> dict[str, list[int]]:
    """The catalog of ``names``' functions in ``db``, each a table of every one of ``schemas``
    (the schemas the attaching Provisa registered the source's tables under); each function's
    tables' oids. Every PostgreSQL 17 relation is a table, empty but for what the host lists."""
    namespaces = {
        **NAMESPACE_OIDS,
        **{schema: _FIRST_SCHEMA_OID + i for i, schema in enumerate(schemas)},
    }
    for kept in _KEPT.values():
        made = exp.Create(this=exp.Table(db=exp.to_identifier(kept)), kind="SCHEMA", exists=True)
        db.execute(made.sql("duckdb"))
    for schema, name in RELATIONS:
        create_relation(db, schema, name, _kept(schema, name))
    for name, rows in STATIC_ROWS.items():
        insert_all(db, _kept(statements.INFORMATION_SCHEMA, name), list(rows))
    insert_named(
        db,
        "pgc.pg_namespace",
        [{"oid": oid, "nspname": n, "nspowner": OWNER_OID} for n, oid in namespaces.items()],
    )
    types = [pg_type_row(pg_type_fields(oid), array=ARRAYS.get(oid, 0)) for oid in TYPES]
    formatted = [(oid, format_type(oid)) for oid in TYPES]
    oids: dict[str, list[int]] = {}
    classes, attributes, standard_tables, standard_columns, tables_view = [], [], [], [], []
    for index, (schema, relation, function) in enumerate(placements(names, schemas)):
        table = names[function]
        oid = _FIRST_TABLE_OID + 2 * index
        rowtype = oid + 1
        oids.setdefault(function, []).append(oid)
        columns = [*table["columns"], *table["parameters"]]
        classes.append(_class(oid, relation, namespaces[schema], rowtype, len(columns)))
        types.append(
            pg_type_row(
                (rowtype, relation, namespaces[schema], -1, "c", "C", False, 0, False, "d", "x"),
                array=0,
                relid=oid,
            )
        )
        formatted.append((rowtype, relation))
        standard_tables.append(
            {"table_catalog": DATABASE, "table_schema": schema, "table_name": relation,
             "table_type": "BASE TABLE"}
        )  # fmt: skip
        tables_view.append(
            {"schemaname": schema, "tablename": relation, "tableowner": OWNER,
             "hasindexes": False, "hasrules": False, "hastriggers": False, "rowsecurity": False}
        )  # fmt: skip
        for number, column in enumerate(columns, start=1):
            type_oid = ir_type_oid(column["type"])
            attributes.append(_attribute(oid, column["name"], type_oid, number))
            standard_columns.append(
                {"table_catalog": DATABASE, "table_schema": schema, "table_name": relation,
                 "column_name": column["name"], "ordinal_position": number, "is_nullable": "YES",
                 "data_type": standard_type_name(type_oid), "udt_schema": "pg_catalog",
                 "udt_name": typname(type_oid)}
            )  # fmt: skip
    insert_all(db, "pgc.pg_type", types)
    insert_named(db, "pgc.pg_class", classes)
    insert_named(db, "pgc.pg_attribute", attributes)
    insert_named(db, "pgc.pg_tables", tables_view)
    insert_named(db, "pgc.pg_settings", [{"name": n, "setting": v} for n, v in _SETTINGS])
    db.execute("CREATE TABLE pgc.formatted (oid BIGINT, name VARCHAR)")
    insert_all(db, "pgc.formatted", formatted)
    insert_named(
        db,
        "pgc.pg_database",
        [{"oid": 1, "datname": DATABASE, "datdba": OWNER_OID, "encoding": 6, "datcollate": "C",
          "datctype": "C", "datistemplate": False, "datallowconn": True}],
    )  # fmt: skip
    insert_named(db, "pgc.pg_roles", [{"oid": OWNER_OID, "rolname": OWNER, "rolsuper": False}])
    insert_named(db, "pgc.pg_user", [{"usesysid": OWNER_OID, "usename": OWNER, "usesuper": False}])
    insert_named(db, "pgis.tables", standard_tables)
    insert_named(db, "pgis.columns", standard_columns)
    insert_named(
        db,
        "pgis.schemata",
        [{"catalog_name": DATABASE, "schema_name": n, "schema_owner": OWNER} for n in namespaces],
    )
    _macros(db)
    return oids


def _class(oid: int, name: str, namespace: int, rowtype: int, columns: int) -> dict[str, Any]:
    """A function's table's pg_class row: a table (relkind r) of heap storage (relam 2) with no
    index, rule, trigger or key."""
    return {
        "oid": oid, "relname": name, "relnamespace": namespace, "reltype": rowtype,
        "reloftype": 0, "relowner": OWNER_OID, "relam": 2, "relfilenode": oid,
        "reltablespace": 0, "relpages": 0, "reltuples": -1.0, "relallvisible": 0,
        "reltoastrelid": 0, "relhasindex": False, "relisshared": False, "relpersistence": "p",
        "relkind": "r", "relnatts": columns, "relchecks": 0, "relhasrules": False,
        "relhastriggers": False, "relhassubclass": False, "relrowsecurity": False,
        "relforcerowsecurity": False, "relispopulated": True, "relreplident": "d",
        "relispartition": False,
    }  # fmt: skip


def _attribute(relid: int, name: str, type_oid: int, number: int) -> dict[str, Any]:
    """A function's table's column's pg_attribute row, stored as its type is."""
    length, byval, align, kept = storage(type_oid)
    return {
        "attrelid": relid, "attname": name, "atttypid": type_oid, "attlen": length,
        "attnum": number, "attcacheoff": -1, "atttypmod": -1,
        "attndims": 1 if TYPES[type_oid][4] == "A" else 0, "attbyval": byval,
        "attalign": align, "attstorage": kept, "attcompression": "", "attnotnull": False,
        "atthasdef": False, "atthasmissing": False, "attidentity": "", "attgenerated": "",
        "attisdropped": False, "attislocal": True, "attinhcount": 0, "attcollation": 0,
    }  # fmt: skip


def _macros(db: Any) -> None:
    """The PostgreSQL functions catalog statements call, over the catalog's own tables."""
    for definition in (
        # pgc.formatted: every type's format_type, as PostgreSQL 17 names it.
        "pgc_format_type(t, m) AS (SELECT name FROM pgc.formatted WHERE oid = t)",
        "pgc_regclass(name) AS (SELECT oid FROM pgc.pg_class WHERE relname = "
        "split_part(replace(name, '\"', ''), '.', -1))",
        "pgc_relname(o) AS (SELECT relname FROM pgc.pg_class WHERE oid = o)",
        "pgc_typname(o) AS (SELECT typname FROM pgc.pg_type WHERE oid = o)",
        # A function's table has no key or index: an array of key columns is only ever bound.
        "pgc_expandarray(a) AS {'x': a[1], 'n': 1}",
        # REQ-2267: ClickHouse's PostgreSQL engine asks the server's version this way.
        "pgc_current_setting(n) AS (SELECT setting FROM pgc.pg_settings WHERE name = n)",
    ):
        db.execute(f"CREATE MACRO {definition}")


#: A PostgreSQL function, by name, as the catalog answers it: a macro, a constant, or None for
#: DuckDB's own.
_FUNCTIONS: dict[str, Any] = {
    "format_type": "pgc_format_type",
    "to_regclass": "pgc_regclass",
    "_pg_expandarray": "pgc_expandarray",
    "current_setting": "pgc_current_setting",
}
#: Functions whose answer is the same whatever they are given: no comments, no definitions (a
#: function's table has no index, constraint or default), every object visible and permitted.
_ANSWERED = {
    **dict.fromkeys(
        ("pg_get_expr", "col_description", "obj_description", "shobj_description",
         "pg_get_indexdef", "pg_get_constraintdef", "pg_get_viewdef"),
        exp.Null(),
    ),
    **dict.fromkeys(
        ("pg_table_is_visible", "pg_type_is_visible", "has_table_privilege",
         "has_schema_privilege", "has_database_privilege", "has_column_privilege",
         "has_any_column_privilege"),
        exp.true(),
    ),
    "pg_get_userbyid": exp.Literal.string(OWNER),
    "pg_encoding_to_char": exp.Literal.string("UTF8"),
}  # fmt: skip
_CONSTANTS = {
    "version": exp.Literal.string(VERSION),
    # sqlglot parses PostgreSQL's version() as CurrentVersion, named current_version.
    "current_version": exp.Literal.string(VERSION),
    "current_database": exp.Literal.string(DATABASE),
    "current_catalog": exp.Literal.string(DATABASE),
    "current_user": exp.Literal.string(OWNER),
    "session_user": exp.Literal.string(OWNER),
    "user": exp.Literal.string(OWNER),
    "pg_backend_pid": exp.Literal.number(1),
}


def _place(relation: tuple[str, str], alias: exp.TableAlias) -> exp.Expr:
    """Where the host keeps a catalog relation: its table of the same name in pgc or pgis."""
    schema, name = relation
    kept = exp.table_(name, db=_KEPT[schema])
    kept.set("alias", alias)
    return kept


#: The types SQLGlot knows that the cast rewrite reads, by PostgreSQL's name for each.
_KNOWN_TYPES = {exp.DataType.Type.NAME: "name", exp.DataType.Type.BPCHAR: "bpchar"}


def _type_name(target: exp.Expr) -> tuple[str, ...] | None:
    """A cast's target type as PostgreSQL names it, lower-cased: ``(name,)``, or ``(schema,
    name)`` written qualified; None for a type with modifiers or one named by neither form.
    SQLGlot reads PostgreSQL's object-identifier types (regclass, oid, ...) as an
    ObjectIdentifier, the types it knows as their DataType, and the rest as a user-defined
    DataType of the name written."""
    if isinstance(target, exp.ObjectIdentifier):
        return (target.name.lower(),)
    if not isinstance(target, exp.DataType) or target.expressions:
        return None
    if target.this == exp.DataType.Type.USERDEFINED:
        kind = target.args.get("kind")
        if isinstance(kind, exp.Dot):
            return (kind.this.name.lower(), kind.expression.name.lower())
        if isinstance(kind, exp.Identifier):
            return (kind.name.lower(),)
        return None
    named = _KNOWN_TYPES.get(target.this)
    return None if named is None else (named,)


def rewrite(tree: exp.Expr, schemas: tuple[str, ...]) -> exp.Expr:
    """A client's catalog statement, reading the catalog's own tables and functions;
    ``current_schema()`` the first of the session's ``schemas``."""

    def _catalog(node: exp.Expr) -> exp.Expr:
        called = statements.qualified_call(node)
        if called is not None:
            # pg_catalog.format_type(...): the function itself.
            return _catalog(called)
        if isinstance(node, exp.Column) and node.table.lower() == statements.PG_CATALOG:
            node.set("table", None)
            return node
        if isinstance(node, exp.Cast):
            target = _type_name(node.to)
            if target in (("regclass",), (statements.PG_CATALOG, "regclass")):
                inner = node.this
                if isinstance(inner, exp.Literal) and inner.is_string:
                    return exp.Anonymous(this="pgc_regclass", expressions=[inner])
                return exp.Anonymous(this="pgc_relname", expressions=[inner])
            if target in (("regtype",), (statements.PG_CATALOG, "regtype")):
                return exp.Anonymous(this="pgc_typname", expressions=[node.this])
            if target in (("oid",), ("regproc",), ("regnamespace",), ("xid",), ("tid",)):
                return exp.cast(node.this, "BIGINT")
            if target in (("name",), ("bpchar",), (statements.PG_CATALOG, "name")):
                return exp.cast(node.this, "VARCHAR")
            return node
        if isinstance(node, exp.Func):
            name = statements.function_name(node)
            if name == "current_schema":
                return exp.Literal.string(schemas[0])
            if name in _CONSTANTS:
                return _CONSTANTS[name].copy()
            if name in _ANSWERED:
                return _ANSWERED[name].copy()
            if name in _FUNCTIONS:
                return exp.Anonymous(
                    this=_FUNCTIONS[name], expressions=statements.call_arguments(node)
                )
        return node

    return statements.address(tree, _place).transform(_catalog)
