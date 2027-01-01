# Copyright (c) 2026 Kenneth Stott
# Canary: 2d84f6b0-7e19-4c35-a1d2-c9e07b3f5146
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""pg_catalog and information_schema as views in the meta domain (REQ-2190): meta is a superset of
the PostgreSQL catalog, and a client's relation is the view of its name, addressed by
:func:`catalog_view_name`. Nothing here is stored or kept in step: each view reads the model as it
stands, so there is nothing to populate.

Every view has its relation's PostgreSQL 17 columns in PostgreSQL 17's order
(pg17.RELATIONS), whatever the server's version, because each writes its own columns; only
the reference relations read the server's catalog, pg_collation alone by a column that differs
between versions. Two column types cannot be a view's or a value's as PostgreSQL has them, and are
held as text: anyarray, a pseudo-type, and pg_node_tree, which takes no input. An information_schema
relation has no oid to scope its rows by, so it carries one more column after PostgreSQL's,
:data:`SCOPE_COLUMN`.

Three things these views hold the shape of but not the rows of, because no view can: reltuples
(a live statistic of a source), the extension surfaces (a process's environment), and which of a
role's columns are served (provisa.transpiler.metadata_facts)."""

# Requirements: REQ-2190

from __future__ import annotations

from collections.abc import Mapping

import sqlglot.expressions as exp

from provisa.compiler.naming import SYSTEM_SCHEMA_GQL_PREFIX
from provisa.compiler.sql_literals import sql_literal
from provisa.pgwire.catalog_data import (
    _PG_SETTINGS_ROWS,
    _PG_SYSTEM_ROLES,
    PG_SYSTEM_ROLE_MEMBERS,
)
from provisa.pgcatalog_core.pg17 import RELATION_CLASS, RELATIONS, STATIC_ROWS, TYPES
from provisa.pgcatalog_core.pg17_procs import (
    DESCRIPTIONS,
    PROCS,
    SYSTEM_CONSTRAINTS,
    SYSTEM_INDEXES,
)
from provisa.transpiler.metadata_functions import (
    listed_type_sql,
    pg_type_name_sql,
    pg_type_oid_sql,
    pg_typmod_sql,
)
from provisa.transpiler.metadata_names import (
    bare_field_sql,
    domain_sql_name_sql,
    sql_name_sql,
    table_convention_sql,
    without_domain_prefix_sql,
)
from provisa.pgcatalog_core.types import INFORMATION_SCHEMA_OID, PG_CATALOG_OID
from provisa.transpiler.metadata_oids import (
    FIRST_FUNCTION_OID,
    OWNER_OID,
    PUBLIC_OID,
    key_oid_sql,
    metric_oid_sql,
    role_oid_sql,
    schema_oid_sql,
    table_oid_sql,
)
from provisa.transpiler.metadata_settings import asked_sql, masked_column_key, setting
from provisa.transpiler.metadata_views import (
    CATALOG_VIEW_NAMES,
    PG_CLASS_OID,
    SCOPE_COLUMN,
    SCOPED_BY_COLUMN,
    catalog_view_name,
)

_PG = "pg_catalog"
_IS = "information_schema"
#: PostgreSQL's oids of the catalogs pg_description names a row's kind by.
_PG_NAMESPACE = 2615
_BTREE = 403
_MASKED_PASSWORD = "'********'"
_SERVED_NAME = setting("database")
_METRICS_SCHEMA = "metrics"
#: What a type no pg_type row describes takes (catalog_data._PG_OID_ATTR_META's default).
_TYPES_HELD_AS_TEXT = frozenset({"anyarray", "pg_node_tree", "pg_statistic[]"})


#: Array types by the name PostgreSQL gives them, which the compiler reads where it cannot read
#: their ``element[]`` spelling.
_ARRAY_NAMES = {
    "oid[]": "_oid",
    "regtype[]": "_regtype",
    "aclitem[]": "_aclitem",
    '"char"[]': "_char",
    "name[]": "_name",
}


def _column_type(pg_type: str) -> str:
    return "text" if pg_type in _TYPES_HELD_AS_TEXT else _ARRAY_NAMES.get(pg_type, pg_type)


def _select(relation: tuple[str, str], values: Mapping[str, str], source: str) -> str:
    """One arm of ``relation``'s view: each of its columns, in order, the value ``values`` gives
    it or NULL, of its type."""
    columns = RELATIONS[relation]
    unknown = set(values) - {c for c, _, _ in columns} - {SCOPE_COLUMN}
    assert not unknown, (relation, unknown)
    written = [
        f'CAST({values.get(column, "NULL")} AS {_column_type(pg_type)}) AS "{column}"'
        for column, pg_type, _ in columns
    ]
    if SCOPE_COLUMN in values:
        written.append(f"CAST({values[SCOPE_COLUMN]} AS INTEGER) AS {SCOPE_COLUMN}")
    return f"SELECT {', '.join(written)} {source}"


def _view(relation: tuple[str, str], *arms: str) -> str:
    return f"CREATE OR REPLACE VIEW {catalog_view_name(*relation)} AS\n" + "\nUNION ALL\n".join(
        arms
    )


def _empty(relation: tuple[str, str]) -> str:
    return _view(relation, _select(relation, {}, "WHERE FALSE"))


def _literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return sql_literal(str(value), "postgres")


def _array(values, array_type: str) -> str:
    """``values`` as one array value, whose size a statement's plan does not pay for."""
    written = (
        "NULL"
        if v is None
        else ("t" if v else "f")
        if isinstance(v, bool)
        else '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
        for v in values
    )
    return f"CAST({sql_literal('{' + ','.join(written) + '}', 'postgres')} AS {array_type})"


def _unnested(rows, columns: tuple[tuple[str, str], ...]) -> str:
    """``rows`` as a derived table of ``columns`` (name, array type): the rows of a long fixed list, which
    written as VALUES a statement reading its view would copy and plan row by row."""
    arrays = ", ".join(_array(c, t) for c, (_, t) in zip(zip(*rows), columns))
    return f"UNNEST({arrays}) AS s({', '.join(name for name, _ in columns)})"


def _rows(rows, columns: str) -> str:
    """``rows`` as a derived table of ``columns``."""
    values = ", ".join("(" + ", ".join(_literal(v) for v in row) + ")" for row in rows)
    return f"(VALUES {values}) AS _v({columns})"


# --- what every view reads ----------------------------------------------------------------------

_SYSTEM_DOMAINS = ", ".join(f"'{domain}'" for domain in SYSTEM_SCHEMA_GQL_PREFIX)
_CATALOG_NAMES = ", ".join(
    f"'{name}'" for name in (*CATALOG_VIEW_NAMES, "table_details", "column_details", "table_keys")
)
_IS_ITSELF = f"rt.domain_id = 'meta' AND rt.table_name IN ({_CATALOG_NAMES})"
#: Over ``rt``, a row of registered_tables: whether a catalog lists it.
#: REQ-1921, REQ-2248: a withdrawn (itself or through its source) or retired table is in no
#: catalog.
LISTED_TABLE = (
    "NOT rt.retired AND NOT rt.withdrawn "
    "AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn) "
    f"AND NOT ({_IS_ITSELF})"
)


def _catalog_tables() -> str:
    """Every table a catalog lists, by the name a statement queries it by, and every metric:
    withdrawn tables are in no catalog, and these views are in none (security.rights.SQL_CATALOG_TABLES).
    The naming rules apply in order, each everywhere in the name, as naming._apply_naming_rules.
    Each step of a name is read once by a subquery held apart by OFFSET 0, and only for a table
    with no alias: written out, a step would be repeated in the next, and a statement plans
    every copy."""
    convention = (
        "COALESCE(t.gql_naming_convention, t.source_convention, " + setting("gql_convention") + ")"
    )
    field = table_convention_sql("t.named", convention)
    bare = bare_field_sql("f.field", f"t.domain_id IN ({_SYSTEM_DOMAINS})")
    schema = domain_sql_name_sql("t.domain_id")
    return f"""
        CREATE OR REPLACE VIEW catalog_tables AS
        WITH RECURSIVE ordered_rules AS (
            SELECT ROW_NUMBER() OVER (ORDER BY id) AS step, pattern, replacement
            FROM naming_rules
        ),
        listed AS (
            SELECT rt.id, rt.domain_id, rt.table_name, rt.alias, rt.gql_naming_convention,
                   s.gql_naming_convention AS source_convention,
                   {without_domain_prefix_sql("rt.table_name", "rt.domain_id")} AS base
            FROM registered_tables rt
            JOIN sources s ON s.id = rt.source_id
            WHERE {LISTED_TABLE}
        ),
        renamed (id, named, step) AS (
            SELECT id, base, CAST(0 AS BIGINT) FROM listed
            UNION ALL
            SELECT r.id, REGEXP_REPLACE(r.named, o.pattern, o.replacement, 'g'), o.step
            FROM renamed r
            JOIN ordered_rules o ON o.step = r.step + 1
        ),
        final AS (
            SELECT DISTINCT ON (l.id) l.id, l.domain_id, l.alias, l.gql_naming_convention,
                   l.source_convention, r.named
            FROM listed l
            JOIN renamed r ON r.id = l.id
            ORDER BY l.id, r.step DESC
        ),
        named AS (
            SELECT t.id AS table_id, t.domain_id, {schema} AS schema_name,
                   CASE WHEN t.alias IS NOT NULL AND t.alias <> ''
                        THEN {sql_name_sql("t.alias")}
                        ELSE (SELECT {sql_name_sql("b.bare")}
                              FROM (SELECT {field} AS field OFFSET 0) f
                              CROSS JOIN LATERAL (SELECT {bare} AS bare OFFSET 0) b)
                   END AS table_name
            FROM final t
        )
        SELECT table_id, {table_oid_sql("table_id")} AS relation_oid, domain_id, schema_name,
               {schema_oid_sql("schema_name")} AS schema_oid, table_name
        FROM named
        UNION ALL
        SELECT NULL, {metric_oid_sql("name")}, NULL, '{_METRICS_SCHEMA}',
               {schema_oid_sql(f"'{_METRICS_SCHEMA}'")}, name
        FROM metrics
        WHERE NOT retired
    """


def _catalog_asked_tables() -> str:
    """The tables a statement is about (:func:`~provisa.transpiler.metadata_settings.asked_sql`):
    every view of a table's columns or keys starts here, so a statement naming one table pays for
    that table. Every table where the statement names none."""
    return f"""
        CREATE OR REPLACE VIEW catalog_asked_tables AS
        SELECT t.* FROM catalog_tables t WHERE {asked_sql(exp.column("table_name", table="t"))}
    """


_VIRTUAL_TYPE = "'varchar'"


# A view that reaches table_columns through a join it cannot reorder (a LEFT JOIN, or CTEs that read
# registered_tables) names it as this: PostgreSQL locks a view's relations in the order of its
# stored range table, and schema.sql locks registered_tables before table_columns, so a reader that
# held table_columns while it waited for registered_tables would deadlock with it. Every
# table_columns row has its registered table, so the join drops none. REQ-2248: a retired column
# is absent from its table.
COLUMNS_OF_TABLES = (
    "(SELECT tc0.* FROM registered_tables rt0 JOIN table_columns tc0 ON tc0.table_id = rt0.id "
    "WHERE NOT tc0.retired)"
)


def registered_column_sql_name(column: str) -> str:
    """A registered column's SQL name, of its row ``column`` of table_columns."""
    return (
        f"CASE WHEN {column}.alias IS NOT NULL AND {column}.alias <> '' THEN {column}.alias "
        f"ELSE {sql_name_sql(f'{column}.column_name')} END"
    )


#: The columns no table registers: what every table is served with and the registration's name.
SERVED_COLUMN_NAMES = "('_name_', '_domain_', 'table_query_name')"


def _virtual_columns(table_id: str) -> str:
    """The columns every table is served with after its own (sql_where.SERVED_WITH_EVERY_TABLE),
    each with its place past the last; a place is NULL on a table without that column."""
    return f"""(
                VALUES ('_name_', 1), ('_domain_', 2),
                       ('table_query_name', CASE WHEN {table_id} = (
                            SELECT r.id FROM registered_tables r
                            WHERE r.domain_id = 'meta' AND r.table_name = 'registered_tables')
                            THEN 3 END)
            ) AS v(column_name, place)"""


def _catalog_columns() -> str:
    """Every column a catalog lists: a table's registered columns in order, then the columns every
    table is served with, then each metric's one value. A place is counted over table_columns, so
    the virtual columns need no second read of the registered ones."""
    listed = listed_type_sql("c.data_type", "c.native_type", "c.subtype")
    return f"""
        CREATE OR REPLACE VIEW catalog_columns AS
        WITH asked AS (
            SELECT * FROM catalog_asked_tables
        ),
        registered AS (
            SELECT t.relation_oid, t.table_id, t.schema_name, t.table_name, c.column_name,
                   {registered_column_sql_name("c")} AS sql_name,
                   CAST(ROW_NUMBER() OVER (PARTITION BY c.table_id ORDER BY c.id) AS INTEGER)
                       AS attnum,
                   {listed} AS listed_type,
                   -- a column the asking role reads under a mask is nullable to it.
                   c.not_null AND NOT ({masked_column_key("c.table_id", "c.column_name")}
                                       = ANY(CAST({setting("masked")} AS TEXT[]))) AS not_null
            FROM asked t
            JOIN {COLUMNS_OF_TABLES} c ON c.table_id = t.table_id
        ),
        virtual AS (
            SELECT t.relation_oid, t.table_id, t.schema_name, t.table_name, v.column_name,
                   v.column_name AS sql_name,
                   CAST(l.columns + v.place AS INTEGER) AS attnum,
                   {_VIRTUAL_TYPE} AS listed_type, FALSE AS not_null
            FROM asked t
            CROSS JOIN LATERAL (
                SELECT COUNT(*) AS columns FROM {COLUMNS_OF_TABLES} o WHERE o.table_id = t.table_id
            ) l
            CROSS JOIN LATERAL {_virtual_columns("t.table_id")}
            WHERE t.table_id IS NOT NULL AND v.place IS NOT NULL
        ),
        metric_values AS (
            SELECT t.relation_oid, t.table_id, t.schema_name, t.table_name,
                   'value' AS column_name, 'value' AS sql_name, 1 AS attnum,
                   COALESCE(m.datatype, 'double') AS listed_type, FALSE AS not_null
            FROM asked t
            JOIN metrics m ON m.name = t.table_name
            WHERE t.table_id IS NULL
        ),
        every_column AS (
            SELECT * FROM registered
            UNION ALL SELECT * FROM virtual
            UNION ALL SELECT * FROM metric_values
        )
        SELECT e.*, {pg_type_oid_sql("e.listed_type")} AS type_oid,
               {pg_type_name_sql("e.listed_type")} AS type_name,
               {pg_typmod_sql("e.listed_type")} AS typmod
        FROM every_column e
    """


def _catalog_keys() -> str:
    """Each key once, with what a catalog shows of it: its name and its columns' attnums in
    order. A key column's place is counted here, over the keys' tables alone: reading it from
    catalog_columns would name and type every column of the model for a few."""
    return f"""
        CREATE OR REPLACE VIEW catalog_keys AS
        WITH keyed AS (
            SELECT * FROM table_keys
        ),
        places AS (
            SELECT c.table_id, c.column_name,
                   ROW_NUMBER() OVER (PARTITION BY c.table_id ORDER BY c.id) AS attnum
            FROM {COLUMNS_OF_TABLES} c
            WHERE c.table_id IN (SELECT table_id FROM keyed
                                 UNION SELECT referenced_table_id FROM keyed)
        ),
        virtual AS (
            SELECT t.id AS table_id, v.column_name, l.columns + v.place AS attnum
            FROM (SELECT table_id AS id FROM keyed
                  UNION SELECT referenced_table_id FROM keyed) t
            CROSS JOIN LATERAL (
                SELECT COUNT(*) AS columns FROM {COLUMNS_OF_TABLES} o WHERE o.table_id = t.id
            ) l
            CROSS JOIN LATERAL {_virtual_columns("t.id")}
            WHERE v.place IS NOT NULL
        ),
        every_place AS (
            SELECT * FROM places
            UNION ALL
            SELECT * FROM virtual
        )
        SELECT n.key_id, {key_oid_sql("n.key_id")} AS key_oid, MIN(n.kind) AS kind,
               n.table_id, {table_oid_sql("n.table_id")} AS relation_oid,
               MIN(n.schema_name) AS schema_name, {schema_oid_sql("MIN(n.schema_name)")}
                   AS schema_oid,
               MIN(n.table_name) AS table_name, n.referenced_table_id,
               {table_oid_sql("n.referenced_table_id")} AS referenced_oid,
               CASE MIN(n.kind)
                    WHEN 'p' THEN 'pk_' || MIN(n.table_name)
                    WHEN 'u' THEN MIN(n.key_name)
                    ELSE 'fk_' || MIN(n.table_name) || '__' || MIN(n.column_sql_name) END
                   AS key_name,
               ARRAY_AGG(CAST(c.attnum AS INTEGER) ORDER BY n.position) AS columns,
               ARRAY_AGG(CAST(rc.attnum AS INTEGER) ORDER BY n.position)
                   FILTER (WHERE rc.attnum IS NOT NULL) AS referenced_columns,
               ARRAY_AGG(n.column_sql_name ORDER BY n.position) AS column_names
        FROM keyed n
        JOIN every_place c
          ON c.table_id = n.table_id AND c.column_name = n.column_name
        LEFT JOIN every_place rc
          ON rc.table_id = n.referenced_table_id AND rc.column_name = n.referenced_column
        GROUP BY n.key_id, n.table_id, n.referenced_table_id
    """


# --- relations with rows of the model ----------------------------------------------------------


def _pg_namespace() -> str:
    relation = (_PG, "pg_namespace")
    fixed = (
        ("pg_catalog", PG_CATALOG_OID),
        ("information_schema", INFORMATION_SCHEMA_OID),
        ("public", PUBLIC_OID),
    )
    domains = domain_sql_name_sql("d.id")
    return _view(
        relation,
        _select(
            relation,
            {"oid": "n.oid", "nspname": "n.name", "nspowner": str(OWNER_OID)},
            "FROM (SELECT DISTINCT o, n FROM ("
            f"SELECT {schema_oid_sql('s.name')} AS o, s.name AS n FROM (SELECT {domains} AS name "
            "FROM domains d WHERE d.id <> '' AND NOT d.retired) s "
            f"UNION ALL SELECT oid, name FROM {_rows(fixed, 'name, oid')} "
            f"UNION ALL SELECT {schema_oid_sql('s.name')}, s.name FROM (SELECT DISTINCT "
            f"{domain_sql_name_sql('rt.domain_id')} AS name FROM registered_tables rt "
            f"WHERE {LISTED_TABLE} UNION SELECT '{_METRICS_SCHEMA}' "
            "FROM metrics WHERE NOT retired) s "
            # The schema of each source enum the statement is told, which is a type's there.
            f"UNION ALL SELECT {schema_oid_sql('s.name')}, s.name FROM (SELECT "
            f"e.enum ->> 'schema' AS name FROM {_SOURCE_ENUMS}) s) a) "
            "AS n(oid, name)",
        ),
    )


def _class_row(values: Mapping[str, str]) -> dict[str, str]:
    """A pg_class row's values, over what every relation here has in common."""
    constants = {
        "reloftype": "0",
        "relowner": str(OWNER_OID),
        "relam": "0",
        "reltablespace": "0",
        "relpages": "0",
        "reltuples": "0",
        "relallvisible": "0",
        "reltoastrelid": "0",
        "relhasindex": "FALSE",
        "relisshared": "FALSE",
        "relpersistence": "'p'",
        "relchecks": "0",
        "relhasrules": "FALSE",
        "relhastriggers": "FALSE",
        "relhassubclass": "FALSE",
        "relrowsecurity": "FALSE",
        "relforcerowsecurity": "FALSE",
        "relispopulated": "TRUE",
        "relreplident": "'d'",
        "relispartition": "FALSE",
        "relrewrite": "0",
        "relfrozenxid": "'0'",
        "relminmxid": "'0'",
    }
    return {**constants, **values}


_ROW_TYPE_OFFSET = 100000


def _system_relations() -> list[tuple]:
    return [
        (
            oid,
            name,
            PG_CATALOG_OID if schema == _PG else INFORMATION_SCHEMA_OID,
            kind,
            len(RELATIONS[(schema, name)]),
        )
        for (schema, name), (oid, kind) in sorted(RELATION_CLASS.items())
    ]


def _pg_class() -> str:
    relation = (_PG, "pg_class")
    tables = _select(
        relation,
        _class_row(
            {
                "oid": "t.relation_oid",
                "relname": "t.table_name",
                "relnamespace": "t.schema_oid",
                "reltype": f"CAST(t.relation_oid AS BIGINT) + {_ROW_TYPE_OFFSET}",
                "relfilenode": "t.relation_oid",
                "relkind": "'r'",
                "relnatts": "COALESCE(n.columns, 0)",
            }
        ),
        "FROM catalog_asked_tables t LEFT JOIN (SELECT c.relation_oid, COUNT(*) AS columns "
        "FROM catalog_columns c GROUP BY c.relation_oid) n ON n.relation_oid = t.relation_oid",
    )
    indexes = _select(
        relation,
        _class_row(
            {
                "oid": "k.key_oid",
                "relname": "k.key_name",
                "relnamespace": "k.schema_oid",
                "reltype": "0",
                "relam": str(_BTREE),
                "relfilenode": "k.key_oid",
                "relkind": "'i'",
                "relnatts": "CARDINALITY(k.columns)",
                "relreplident": "'n'",
            }
        ),
        "FROM catalog_keys k WHERE k.kind IN ('p', 'u')",
    )
    system = _select(
        relation,
        _class_row(
            {
                "oid": "s.oid",
                "relname": "s.name",
                "relnamespace": "s.namespace",
                "reltype": f"s.oid + {_ROW_TYPE_OFFSET}",
                "relfilenode": "s.oid",
                "relkind": "s.kind",
                "relnatts": "s.natts",
            }
        ),
        "FROM "
        + _rows(_system_relations(), "oid, name, namespace, kind, natts").replace(
            "AS _v(", "AS s("
        ),
    )
    system_indexes = _select(
        relation,
        _class_row(
            {
                "oid": "s.oid",
                "relname": "s.name",
                "relnamespace": str(PG_CATALOG_OID),
                "reltype": "0",
                "relam": "403",
                "relfilenode": "s.oid",
                "relkind": "'i'",
                "relnatts": "s.natts",
            }
        ),
        "FROM "
        + _rows([(row[0], row[1], row[3]) for row in SYSTEM_INDEXES], "oid, name, natts").replace(
            "AS _v(", "AS s("
        ),
    )
    return _view(relation, tables, indexes, system, system_indexes)


def _attribute_row(values: Mapping[str, str]) -> dict[str, str]:
    constants = {
        "attcacheoff": "-1",
        "attndims": "0",
        "attcompression": "''",
        "atthasmissing": "FALSE",
        "attidentity": "''",
        "attgenerated": "''",
        "attisdropped": "FALSE",
        "attislocal": "TRUE",
        "attinhcount": "0",
        "attcollation": "0",
    }
    return {**constants, **values}


def _system_attributes() -> list[tuple]:
    rows = []
    for (schema, name), (oid, _kind) in sorted(RELATION_CLASS.items()):
        for attnum, (column, _type, type_oid) in enumerate(RELATIONS[(schema, name)], 1):
            entry = TYPES[type_oid]
            rows.append((oid, column, type_oid, entry[2], attnum, entry[7], entry[8], entry[9]))
    return rows


def _pg_attribute() -> str:
    relation = (_PG, "pg_attribute")
    model = _select(
        relation,
        _attribute_row(
            {
                "attrelid": "c.relation_oid",
                "attname": "c.sql_name",
                "atttypid": "c.type_oid",
                "attlen": "COALESCE(y.typlen, -1)",
                "attnum": "c.attnum",
                "atttypmod": "c.typmod",
                "attbyval": "COALESCE(y.typbyval, FALSE)",
                "attalign": "COALESCE(y.typalign, 'i')",
                "attstorage": "COALESCE(y.typstorage, 'x')",
                "attnotnull": "c.not_null",
                "atthasdef": "EXISTS (SELECT 1 FROM column_defaults d "
                "WHERE d.table_id = c.table_id AND d.column_name = c.column_name)",
            }
        ),
        "FROM catalog_columns c LEFT JOIN pg_catalog.pg_type y ON y.oid = c.type_oid",
    )
    system = _select(
        relation,
        _attribute_row(
            {
                "attrelid": "s.relation",
                "attname": "s.name",
                "atttypid": "s.type_oid",
                "attlen": "s.length",
                "attnum": "s.attnum",
                "atttypmod": "-1",
                "attbyval": "s.byval",
                "attalign": "s.align",
                "attstorage": "s.storage",
                "attnotnull": "FALSE",
                "atthasdef": "FALSE",
            }
        ),
        "FROM "
        + _unnested(
            _system_attributes(),
            (
                ("relation", "_oid"),
                ("name", "_text"),
                ("type_oid", "_oid"),
                ("length", "_int2"),
                ("attnum", "_int2"),
                ("byval", "_bool"),
                ("align", "_text"),
                ("storage", "_text"),
            ),
        ),
    )
    return _view(relation, model, system)


#: A role's column defaults: what its INSERT grant presets, as PostgreSQL stores a default
#: (catalog_privileges._default_expression), on a table the role may write.
def _column_defaults() -> str:
    numeric = "('smallint', 'integer', 'bigint', 'numeric', 'real', 'double precision')"
    value = "p.preset ->> 'value'"
    quoted = f"QUOTE_LITERAL({value})"
    return f"""
        CREATE OR REPLACE VIEW column_defaults AS
        SELECT g.table_id, p.preset ->> 'column' AS column_name,
               CASE p.preset ->> 'source'
                    WHEN 'now' THEN 'now()'
                    WHEN 'session' THEN
                        'current_setting(' || QUOTE_LITERAL(p.preset ->> 'name') || ')'
                    ELSE CASE WHEN c.type_name IN {numeric} AND {value} ~ '^-?[0-9]+(\\.[0-9]+)?$'
                              THEN {value}
                              WHEN c.type_name = 'boolean'
                               AND LOWER({value}) IN ('true', 'false')
                              THEN LOWER({value})
                              ELSE {quoted} || '::' || c.type_name END
               END AS expression,
               c.relation_oid, c.attnum, c.sql_name,
               ROW_NUMBER() OVER (ORDER BY g.table_id, c.attnum) AS place
        FROM table_write_grants g
        CROSS JOIN LATERAL JSONB_ARRAY_ELEMENTS(CAST(g.presets AS JSONB)) AS p(preset)
        JOIN catalog_columns c
          ON c.table_id = g.table_id AND c.column_name = p.preset ->> 'column'
        WHERE g.operation = 'insert' AND g.role_id = {setting("role")}
          AND {setting("can_write")} = 'true'
    """


def _pg_attrdef() -> str:
    relation = (_PG, "pg_attrdef")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": "100000 + d.place",
                "adrelid": "d.relation_oid",
                "adnum": "d.attnum",
                "adbin": "d.expression",
            },
            "FROM column_defaults d",
        ),
    )


def _pg_description() -> str:
    relation = (_PG, "pg_description")
    tables = _select(
        relation,
        {
            "objoid": "t.relation_oid",
            "classoid": str(PG_CLASS_OID),
            "objsubid": "0",
            "description": "d.comment",
        },
        "FROM catalog_asked_tables t JOIN table_details d ON d.id = t.table_id "
        "WHERE d.comment IS NOT NULL",
    )
    columns = _select(
        relation,
        {
            "objoid": "t.relation_oid",
            "classoid": str(PG_CLASS_OID),
            "objsubid": "d.ordinal_position",
            "description": "d.comment",
        },
        "FROM column_details d JOIN catalog_asked_tables t ON t.table_id = d.table_id "
        "WHERE d.comment IS NOT NULL",
    )
    schemas = _select(
        relation,
        {
            "objoid": schema_oid_sql(domain_sql_name_sql("d.id")),
            "classoid": str(_PG_NAMESPACE),
            "objsubid": "0",
            "description": "d.description",
        },
        "FROM domains d WHERE d.id <> '' AND NOT d.retired AND d.description <> ''",
    )
    metrics = _select(
        relation,
        {
            "objoid": metric_oid_sql("m.name"),
            "classoid": str(PG_CLASS_OID),
            "objsubid": "0",
            "description": "COALESCE(m.description, m.ai_context)",
        },
        "FROM metrics m WHERE NOT m.retired AND COALESCE(m.description, m.ai_context) IS NOT NULL",
    )
    shipped = _select(
        relation,
        {"objoid": "s.objoid", "classoid": "s.classoid", "objsubid": "s.objsubid",
         "description": "s.description"},
        "FROM "
        + _unnested(
            DESCRIPTIONS,
            (("objoid", "bigint[]"), ("classoid", "bigint[]"), ("objsubid", "integer[]"),
             ("description", "text[]")),
        ),
    )  # fmt: skip
    return _view(relation, tables, columns, schemas, metrics, shipped)


def _pg_constraint() -> str:
    relation = (_PG, "pg_constraint")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": "k.key_oid",
                "conname": "k.key_name",
                "connamespace": "k.schema_oid",
                "contype": "k.kind",
                "condeferrable": "FALSE",
                "condeferred": "FALSE",
                "convalidated": "TRUE",
                "conrelid": "k.relation_oid",
                "contypid": "0",
                "conindid": "CASE WHEN k.kind = 'f' THEN 0 ELSE k.key_oid END",
                "conparentid": "0",
                "confrelid": "CASE WHEN k.kind = 'f' THEN k.referenced_oid ELSE 0 END",
                "confupdtype": "CASE WHEN k.kind = 'f' THEN 'a' ELSE ' ' END",
                "confdeltype": "CASE WHEN k.kind = 'f' THEN 'a' ELSE ' ' END",
                "confmatchtype": "CASE WHEN k.kind = 'f' THEN 's' ELSE ' ' END",
                "conislocal": "TRUE",
                "coninhcount": "0",
                "connoinherit": "TRUE",
                "conkey": "k.columns",
                "confkey": "k.referenced_columns",
            },
            "FROM catalog_keys k",
        ),
        _select(
            relation,
            {
                "oid": "s.oid",
                "conname": "s.conname",
                "connamespace": str(PG_CATALOG_OID),
                "contype": "s.contype",
                "condeferrable": "FALSE",
                "condeferred": "FALSE",
                "convalidated": "TRUE",
                "conrelid": "s.conrelid",
                "contypid": "0",
                "conindid": "s.conindid",
                "conparentid": "0",
                "confrelid": "0",
                "confupdtype": "' '",
                "confdeltype": "' '",
                "confmatchtype": "' '",
                "conislocal": "TRUE",
                "coninhcount": "0",
                "connoinherit": "TRUE",
                "conkey": "CAST(s.conkey AS SMALLINT[])",
            },
            "FROM "
            + _rows(
                [row[:6] for row in SYSTEM_CONSTRAINTS],
                "oid, conname, contype, conrelid, conindid, conkey",
            ).replace("AS _v(", "AS s("),
        ),
    )


def _pg_index() -> str:
    relation = (_PG, "pg_index")
    zeros = "ARRAY_TO_STRING(ARRAY_FILL(0, ARRAY[CARDINALITY(k.columns)]), ' ')"
    return _view(
        relation,
        _select(
            relation,
            {
                "indexrelid": "k.key_oid",
                "indrelid": "k.relation_oid",
                "indnatts": "CARDINALITY(k.columns)",
                "indnkeyatts": "CARDINALITY(k.columns)",
                "indisunique": "TRUE",
                "indnullsnotdistinct": "FALSE",
                "indisprimary": "k.kind = 'p'",
                "indisexclusion": "FALSE",
                "indimmediate": "TRUE",
                "indisclustered": "FALSE",
                "indisvalid": "TRUE",
                "indcheckxmin": "FALSE",
                "indisready": "TRUE",
                "indislive": "TRUE",
                "indisreplident": "FALSE",
                "indkey": "ARRAY_TO_STRING(k.columns, ' ')",
                "indcollation": zeros,
                "indclass": zeros,
                "indoption": zeros,
            },
            "FROM catalog_keys k WHERE k.kind IN ('p', 'u')",
        ),
        _select(
            relation,
            {
                "indexrelid": "s.indexrelid",
                "indrelid": "s.indrelid",
                "indnatts": "s.indnatts",
                "indnkeyatts": "s.indnkeyatts",
                "indisunique": "s.indisunique",
                "indnullsnotdistinct": "FALSE",
                "indisprimary": "s.indisprimary",
                "indisexclusion": "FALSE",
                "indimmediate": "TRUE",
                "indisclustered": "FALSE",
                "indisvalid": "TRUE",
                "indcheckxmin": "FALSE",
                "indisready": "TRUE",
                "indislive": "TRUE",
                "indisreplident": "FALSE",
                "indkey": "s.indkey",
                "indcollation": "s.indcollation",
                "indclass": "s.indclass",
                "indoption": "s.indoption",
            },
            "FROM "
            + _rows(
                [row[:11] for row in SYSTEM_INDEXES],
                "indexrelid, relname, indrelid, indnatts, indnkeyatts, indisunique, "
                "indisprimary, indkey, indclass, indcollation, indoption",
            ).replace("AS _v(", "AS s("),
        ),
    )


def _function_type(returns: str) -> str:
    """function_catalog._fn_sql_type, over a tracked function's declared type (SQL)."""
    from provisa.pgwire.function_catalog import _FN_TYPE_TO_SQL

    cases = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in _FN_TYPE_TO_SQL.items())
    return f"CASE LOWER(COALESCE({returns}, '')) {cases} ELSE 'character varying' END"


_FUNCTION_OID = f"{FIRST_FUNCTION_OID} + f.id"


def _function_type_oid(declared: str) -> str:
    """The oid of :func:`_function_type`'s type, over a tracked function's declared type (SQL)."""
    from provisa.pgcatalog_core.pg17 import TYPES
    from provisa.pgwire.function_catalog import _FN_TYPE_TO_SQL

    oid_of = {t[-1]: oid for oid, t in TYPES.items() if t[0] == "pg_catalog"}
    cases = " ".join(f"WHEN '{k}' THEN {oid_of[v]}" for k, v in _FN_TYPE_TO_SQL.items())
    return f"CASE LOWER(COALESCE({declared}, '')) {cases} ELSE {oid_of['character varying']} END"


#: Over ``f``, a row of tracked_functions: whether it is a source operation returning the rows of
#: its table (REQ-1986, compiler.operation_function.is_operation_function).
_RETURNS_TABLE_ROWS = (
    "(f.impl_kind = 'source_operation' AND f.kind = 'query' AND COALESCE(f.returns, '') <> '')"
)

#: Over ``f``: whether it is a function SQL calls. A read with its table on is not: its one SQL
#: form is its table (REQ-1986, ONE FIELD, compiler.operation_function.has_table_form).
_SQL_FUNCTION = f"NOT ({_RETURNS_TABLE_ROWS} AND COALESCE(f.exposed_as_table, FALSE))"

#: Joined to ``f``: ``ct``, the catalog_tables row of the table whose rows a source operation's
#: function returns; NULL for every other function.
_RETURNED_TABLE = (
    f"LEFT JOIN registered_tables rt ON {_RETURNS_TABLE_ROWS} AND rt.source_id = f.source_id "
    "AND rt.schema_name || '.' || rt.table_name = f.returns "
    "LEFT JOIN catalog_tables ct ON ct.table_id = rt.id"
)

#: Over ``f``: its arguments, each with its position.
_ARGUMENTS = (
    "JSONB_ARRAY_ELEMENTS(CAST(f.arguments AS JSONB)) WITH ORDINALITY AS a(argument, position)"
)
#: Over ``a``, one of :data:`_ARGUMENTS`: the oid of its type.
_ARGUMENT_TYPE_OID = _function_type_oid("a.argument ->> 'type'")


def _pg_proc() -> str:
    relation = (_PG, "pg_proc")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": _FUNCTION_OID,
                "proname": "f.name",
                "pronamespace": str(PUBLIC_OID),
                "proowner": str(OWNER_OID),
                "prokind": "'f'",
                "prosecdef": "FALSE",
                "proleakproof": "FALSE",
                "proisstrict": "FALSE",
                "proretset": f"f.return_schema IS NOT NULL OR {_RETURNS_TABLE_ROWS}",
                "provolatile": "'v'",
                "proparallel": "'u'",
                "pronargs": "JSONB_ARRAY_LENGTH(CAST(f.arguments AS JSONB))",
                "pronargdefaults": "0",
                # REQ-1986: a source operation's function returns the rows of its table, of the
                # table's row type; every other function's type is not stated.
                "prorettype": f"CASE WHEN {_RETURNS_TABLE_ROWS} THEN "
                f"CAST(ct.relation_oid AS BIGINT) + {_ROW_TYPE_OFFSET} ELSE 0 END",
                "proargtypes": "ARRAY_TO_STRING(ARRAY(SELECT "
                f"{_ARGUMENT_TYPE_OID} FROM {_ARGUMENTS} "
                "ORDER BY a.position), ' ')",
                "proargnames": f"ARRAY(SELECT a.argument ->> 'name' FROM {_ARGUMENTS} "
                "ORDER BY a.position)",
                "prosrc": "f.name",
                SCOPE_COLUMN: "rt.id",
            },
            f"FROM tracked_functions f {_RETURNED_TABLE} WHERE {_SQL_FUNCTION}",
        ),
        _select(
            relation,
            {
                **{column: f"s.{column}" for column, _ in _PROC_COLUMNS},
                "proowner": str(OWNER_OID),
                "prosupport": "CAST(s.prosupport AS OID)",
                "proargtypes": "s.proargtypes",
                SCOPE_COLUMN: "NULL",
            },
            f"FROM {_unnested(_shipped_procs(), _PROC_COLUMNS)}",
        ),
    )


#: The columns of a function PostgreSQL ships (pg17_procs.PROCS), by the array type each is
#: unnested from: an array value is held as its text.
_PROC_COLUMNS = (
    ("oid", "bigint[]"), ("proname", "text[]"), ("pronamespace", "bigint[]"),
    ("prolang", "bigint[]"), ("procost", "real[]"), ("prorows", "real[]"),
    ("provariadic", "bigint[]"), ("prosupport", "bigint[]"), ("prokind", "text[]"),
    ("prosecdef", "boolean[]"), ("proleakproof", "boolean[]"), ("proisstrict", "boolean[]"),
    ("proretset", "boolean[]"), ("provolatile", "text[]"), ("proparallel", "text[]"),
    ("pronargs", "smallint[]"), ("pronargdefaults", "smallint[]"), ("prorettype", "bigint[]"),
    ("proargtypes", "text[]"), ("proallargtypes", "text[]"), ("proargmodes", "text[]"),
    ("proargnames", "text[]"), ("proargdefaults", "text[]"), ("prosrc", "text[]"),
    ("probin", "text[]"), ("prosqlbody", "text[]"),
)  # fmt: skip


def _array_text(values) -> str | None:
    """An array's text form, which a column of its array type reads."""
    if values is None:
        return None
    return (
        "{"
        + ",".join('"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"' for v in values)
        + "}"
    )


def _shipped_procs() -> list[tuple]:
    """Each function PostgreSQL 17 ships, its array columns as their text."""
    rows = []
    for row in PROCS:
        values = list(row)
        values[19] = _array_text(values[19])  # proallargtypes
        values[20] = None if values[20] is None else _array_text(list(values[20]))  # proargmodes
        values[21] = _array_text(values[21])  # proargnames
        rows.append(tuple(values))
    return rows


def _is_routines() -> str:
    relation = (_IS, "routines")
    specific = f"f.name || '_' || CAST({_FUNCTION_OID} AS TEXT)"
    return _view(
        relation,
        _select(
            relation,
            {
                "specific_catalog": _SERVED_NAME,
                "specific_schema": "'public'",
                "specific_name": specific,
                "routine_catalog": _SERVED_NAME,
                "routine_schema": "'public'",
                "routine_name": "f.name",
                "routine_type": "'FUNCTION'",
                # REQ-1986: a source operation's function returns its table's rows, of the
                # table's row type (USER-DEFINED, as PostgreSQL states a SETOF table).
                "data_type": f"CASE WHEN {_RETURNS_TABLE_ROWS} THEN 'USER-DEFINED' "
                "WHEN f.return_schema IS NOT NULL THEN 'record' "
                f"ELSE {_function_type('f.returns')} END",
                "type_udt_catalog": f"CASE WHEN {_RETURNS_TABLE_ROWS} THEN {_SERVED_NAME} END",
                "type_udt_schema": "ct.schema_name",
                "type_udt_name": "ct.table_name",
                "routine_body": "'EXTERNAL'",
                "external_language": "'EXTERNAL'",
                "is_deterministic": "'NO'",
                "sql_data_access": "'MODIFIES'",
                "security_type": "'INVOKER'",
                SCOPE_COLUMN: "rt.id",
            },
            f"FROM tracked_functions f {_RETURNED_TABLE} WHERE {_SQL_FUNCTION}",
        ),
    )


def _is_parameters() -> str:
    relation = (_IS, "parameters")
    return _view(
        relation,
        _select(
            relation,
            {
                "specific_catalog": _SERVED_NAME,
                "specific_schema": "'public'",
                "specific_name": f"f.name || '_' || CAST({_FUNCTION_OID} AS TEXT)",
                "ordinal_position": "a.position",
                "parameter_mode": "'IN'",
                "is_result": "'NO'",
                "parameter_name": "a.argument ->> 'name'",
                "data_type": _function_type("a.argument ->> 'type'"),
            },
            f"FROM tracked_functions f CROSS JOIN LATERAL {_ARGUMENTS} WHERE {_SQL_FUNCTION}",
        ),
    )


_ROLE_COLUMNS = (
    "oid, rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, "
    "rolconnlimit, rolbypassrls"
)


def _roles() -> str:
    """Every role of the model, the asking role, the role that owns every table, and PostgreSQL's
    own: what catalog_populate._populate_pg_roles_and_database lists, numbered by name."""
    system = _rows(
        _PG_SYSTEM_ROLES,
        _ROLE_COLUMNS,
    )
    model = (
        "FALSE AS rolsuper, TRUE AS rolinherit, FALSE AS rolcreaterole, FALSE AS rolcreatedb, "
        "TRUE AS rolcanlogin, FALSE AS rolreplication, -1 AS rolconnlimit, FALSE AS rolbypassrls"
    )
    return f"""
        CREATE OR REPLACE VIEW catalog_roles AS
        SELECT {role_oid_sql("r.id")} AS oid, r.id AS rolname, {model}
        FROM roles r
        UNION ALL
        SELECT {role_oid_sql(setting("role"))}, {setting("role")}, {model}
        WHERE {setting("role")} IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM roles r WHERE r.id = {setting("role")})
        UNION ALL
        SELECT {OWNER_OID}, 'provisa', {model}
        UNION ALL
        SELECT {_ROLE_COLUMNS} FROM {system}
    """


def _pg_roles() -> str:
    relation = (_PG, "pg_roles")
    names = (
        "rolname rolsuper rolinherit rolcreaterole rolcreatedb rolcanlogin rolreplication "
        "rolconnlimit rolbypassrls oid"
    ).split()
    return _view(
        relation,
        _select(
            relation,
            {**{n: f"r.{n}" for n in names}, "rolpassword": _MASKED_PASSWORD},
            "FROM catalog_roles r",
        ),
    )


def _pg_authid() -> str:
    relation = (_PG, "pg_authid")
    names = (
        "oid rolname rolsuper rolinherit rolcreaterole rolcreatedb rolcanlogin rolreplication "
        "rolbypassrls rolconnlimit"
    ).split()
    return _view(relation, _select(relation, {n: f"r.{n}" for n in names}, "FROM catalog_roles r"))


def _login_roles(name: str, password: str) -> str:
    relation = (_PG, name)
    return _view(
        relation,
        _select(
            relation,
            {
                "usename": "r.rolname",
                "usesysid": "r.oid",
                "usecreatedb": "r.rolcreatedb",
                "usesuper": "r.rolsuper",
                "userepl": "r.rolreplication",
                "usebypassrls": "r.rolbypassrls",
                "passwd": password,
            },
            "FROM catalog_roles r WHERE r.rolcanlogin",
        ),
    )


def _pg_group() -> str:
    relation = (_PG, "pg_group")
    return _view(
        relation,
        _select(
            relation,
            {"groname": "r.rolname", "grosysid": "r.oid", "grolist": "'{}'"},
            "FROM catalog_roles r WHERE NOT r.rolcanlogin",
        ),
    )


def _pg_auth_members() -> str:
    relation = (_PG, "pg_auth_members")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": role_oid_sql("(p.role_id || ':' || p.parent_role_id)"),
                "roleid": role_oid_sql("p.parent_role_id"),
                "member": role_oid_sql("p.role_id"),
                "grantor": str(OWNER_OID),
                "admin_option": "FALSE",
                "inherit_option": "TRUE",
                "set_option": "TRUE",
            },
            "FROM roles_parents p",
        ),
        _select(
            relation,
            {
                c: f"_v.{c}"
                for c in (
                    "oid roleid member grantor admin_option inherit_option set_option".split()
                )
            },
            "FROM "
            + _rows(
                PG_SYSTEM_ROLE_MEMBERS,
                "oid, roleid, member, grantor, admin_option, inherit_option, set_option",
            ),
        ),
    )


def _pg_database() -> str:
    relation = (_PG, "pg_database")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": "16384",
                "datname": _SERVED_NAME,
                "datdba": str(OWNER_OID),
                "encoding": "6",
                "datlocprovider": "'c'",
                "datistemplate": "FALSE",
                "datallowconn": "TRUE",
                "dathasloginevt": "FALSE",
                "datconnlimit": "-1",
                "datfrozenxid": "'726'",
                "datminmxid": "'1'",
                "dattablespace": "1663",
                "datcollate": "'en_US.UTF-8'",
                "datctype": "'en_US.UTF-8'",
            },
            "",
        ),
    )


def _pg_settings() -> str:
    relation = (_PG, "pg_settings")
    columns = [c for c, _, _ in RELATIONS[relation]]
    return _view(
        relation,
        _select(
            relation,
            {c: f"s.{c}" for c in columns if c != "enumvals"},
            "FROM "
            + _rows(
                [
                    tuple(None if c == "enumvals" else v for c, v in zip(columns, row))
                    for row in _PG_SETTINGS_ROWS
                ],
                ", ".join(columns),
            ).replace("AS _v(", "AS s("),
        ),
    )


def _pg_tables() -> str:
    relation = (_PG, "pg_tables")
    return _view(
        relation,
        _select(
            relation,
            {
                "schemaname": "t.schema_name",
                "tablename": "t.table_name",
                "tableowner": "'provisa'",
                "hasindexes": "FALSE",
                "hasrules": "FALSE",
                "hastriggers": "FALSE",
                "rowsecurity": "FALSE",
                SCOPE_COLUMN: "t.table_id",
            },
            "FROM catalog_tables t",
        ),
    )


def _pg_indexes() -> str:
    relation = (_PG, "pg_indexes")
    return _view(
        relation,
        _select(
            relation,
            {
                "schemaname": "k.schema_name",
                "tablename": "k.table_name",
                "indexname": "k.key_name",
                "indexdef": "'CREATE UNIQUE INDEX ' || k.key_name || ' ON ' || k.schema_name || "
                "'.' || k.table_name || ' USING btree (' || "
                "ARRAY_TO_STRING(k.column_names, ', ') || ')'",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k WHERE k.kind IN ('p', 'u')",
        ),
    )


def _pg_stat_activity() -> str:
    """The connection asking, the one row a catalog lists (catalog._list_session). A statement that
    names no connection lists none."""
    relation = (_PG, "pg_stat_activity")
    return _view(
        relation,
        _select(
            relation,
            {
                "datid": "16384",
                "datname": _SERVED_NAME,
                "pid": f"CAST({setting('pid')} AS INTEGER)",
                "usesysid": role_oid_sql(setting("role")),
                "usename": setting("role"),
                "application_name": f"COALESCE({setting('application_name')}, '')",
                "client_addr": f"CAST({setting('client_addr')} AS INET)",
                "client_port": f"CAST({setting('client_port')} AS INTEGER)",
                "backend_start": f"CAST({setting('backend_start')} AS TIMESTAMPTZ)",
                "xact_start": "NOW()",
                "query_start": "NOW()",
                "state_change": "NOW()",
                "state": "'active'",
                "query": setting("query"),
                "backend_type": "'client backend'",
            },
            f"WHERE {setting('pid')} IS NOT NULL",
        ),
    )


def _pg_stat_database() -> str:
    """The caller's database, the one row a catalog lists, as Provisa knows it: its count of the
    connection's statements as commits, and no rollbacks or block reads or hits, Provisa holding
    no storage (REQ-2167). What Provisa keeps no count of is NULL. A statement that names no
    connection lists none."""
    relation = (_PG, "pg_stat_database")
    return _view(
        relation,
        _select(
            relation,
            {
                "datid": "16384",
                "datname": _SERVED_NAME,
                "numbackends": "1",
                "xact_commit": f"CAST({setting('queries')} AS BIGINT)",
                "xact_rollback": "0",
                "blks_read": "0",
                "blks_hit": "0",
            },
            f"WHERE {setting('pid')} IS NOT NULL",
        ),
    )


def _pg_stat_user_tables() -> str:
    """Each listed table Provisa has a row estimate of (catalog._row_estimates_told), the estimate
    its n_live_tup; a table with none has no row (REQ-2167). Provisa counts no scans or writes of
    a source's table, so the rest is NULL."""
    relation = (_PG, "pg_stat_user_tables")
    return _view(
        relation,
        _select(
            relation,
            {
                "relid": "t.relation_oid",
                "schemaname": "t.schema_name",
                "relname": "t.table_name",
                "n_live_tup": "CAST(e.value AS BIGINT)",
                SCOPE_COLUMN: "t.table_id",
            },
            "FROM catalog_tables t JOIN JSONB_EACH_TEXT(COALESCE(CAST("
            f"{setting('row_estimates')} AS JSONB), CAST('{{}}' AS JSONB))) AS e(key, value) "
            "ON e.key = CAST(t.relation_oid AS TEXT) WHERE t.table_id IS NOT NULL",
        ),
    )


def _pg_locks() -> str:
    """The advisory locks of the asking connection's org, which pgwire holds itself
    (advisory_locks): what pg_locks shows of them, each granted, outside a transaction of its own.
    A statement that names no connection lists none."""
    relation = (_PG, "pg_locks")
    return _view(
        relation,
        _select(
            relation,
            {
                "locktype": "'advisory'",
                "database": "16384",
                "classid": "CAST(l.lock ->> 'classid' AS BIGINT)",
                "objid": "CAST(l.lock ->> 'objid' AS BIGINT)",
                "objsubid": "CAST(l.lock ->> 'objsubid' AS INTEGER)",
                "pid": "CAST(l.lock ->> 'pid' AS INTEGER)",
                "mode": "l.lock ->> 'mode'",
                "granted": "TRUE",
                "fastpath": "FALSE",
            },
            f"FROM JSONB_ARRAY_ELEMENTS(COALESCE(CAST({setting('locks')} AS JSONB), "
            "CAST('[]' AS JSONB))) AS l(lock)",
        ),
    )


def _is_tables() -> str:
    relation = (_IS, "tables")
    return _view(
        relation,
        _select(
            relation,
            {
                "table_catalog": _SERVED_NAME,
                "table_schema": "t.schema_name",
                "table_name": "t.table_name",
                "table_type": "'BASE TABLE'",
                "is_insertable_into": "'YES'",
                "is_typed": "'NO'",
                SCOPE_COLUMN: "t.table_id",
            },
            "FROM catalog_tables t",
        ),
    )


def _is_columns() -> str:
    relation = (_IS, "columns")
    return _view(
        relation,
        _select(
            relation,
            {
                "table_catalog": _SERVED_NAME,
                "table_schema": "c.schema_name",
                "table_name": "c.table_name",
                "column_name": "c.sql_name",
                "ordinal_position": "c.attnum",
                "column_default": "(SELECT d.expression FROM column_defaults d "
                "WHERE d.table_id = c.table_id AND d.column_name = c.column_name LIMIT 1)",
                "is_nullable": "CASE WHEN c.not_null THEN 'NO' ELSE 'YES' END",
                "data_type": "c.type_name",
                "udt_name": "c.type_name",
                "dtd_identifier": "CAST(c.attnum AS TEXT)",
                "is_self_referencing": "'NO'",
                "is_identity": "'NO'",
                "is_generated": "'NEVER'",
                "is_updatable": "'YES'",
                SCOPE_COLUMN: "c.table_id",
            },
            "FROM catalog_columns c",
        ),
    )


_CONSTRAINT_TYPE = (
    "CASE k.kind WHEN 'p' THEN 'PRIMARY KEY' WHEN 'u' THEN 'UNIQUE' ELSE 'FOREIGN KEY' END"
)


def _is_table_constraints() -> str:
    relation = (_IS, "table_constraints")
    return _view(
        relation,
        _select(
            relation,
            {
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "k.schema_name",
                "constraint_name": "k.key_name",
                "table_catalog": _SERVED_NAME,
                "table_schema": "k.schema_name",
                "table_name": "k.table_name",
                "constraint_type": _CONSTRAINT_TYPE,
                "is_deferrable": "'NO'",
                "initially_deferred": "'NO'",
                "enforced": "'YES'",
                "nulls_distinct": "'YES'",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k",
        ),
    )


def _is_key_column_usage() -> str:
    relation = (_IS, "key_column_usage")
    return _view(
        relation,
        _select(
            relation,
            {
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "k.schema_name",
                "constraint_name": "k.key_name",
                "table_catalog": _SERVED_NAME,
                "table_schema": "k.schema_name",
                "table_name": "k.table_name",
                "column_name": "u.name",
                "ordinal_position": "u.position",
                # A foreign key column's: the place of the column it references in the key it
                # references, which a reader pairs the two by (the key's own order may differ).
                "position_in_unique_constraint": "CASE WHEN k.kind = 'p' THEN u.position "
                "WHEN k.kind = 'f' THEN ARRAY_POSITION(r.columns, k.referenced_columns[u.position]) "
                "END",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k CROSS JOIN LATERAL UNNEST(k.column_names) WITH ORDINALITY "
            "AS u(name, position) "
            "LEFT JOIN LATERAL (SELECT o.columns FROM catalog_keys o "
            "WHERE k.kind = 'f' AND o.table_id = k.referenced_table_id AND o.kind IN ('p', 'u') "
            "AND o.columns @> k.referenced_columns AND o.columns <@ k.referenced_columns "
            "ORDER BY o.key_id LIMIT 1) r ON TRUE",
        ),
    )


def _is_referential_constraints() -> str:
    relation = (_IS, "referential_constraints")
    return _view(
        relation,
        _select(
            relation,
            {
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "k.schema_name",
                "constraint_name": "k.key_name",
                "unique_constraint_catalog": _SERVED_NAME,
                "unique_constraint_schema": "r.schema_name",
                "unique_constraint_name": "r.key_name",
                "match_option": "'NONE'",
                "update_rule": "'NO ACTION'",
                "delete_rule": "'NO ACTION'",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k JOIN catalog_keys r "
            "ON r.table_id = k.referenced_table_id AND r.kind IN ('p', 'u') "
            "AND r.columns @> k.referenced_columns AND r.columns <@ k.referenced_columns "
            "WHERE k.kind = 'f'",
        ),
    )


def _is_constraint_table_usage() -> str:
    relation = (_IS, "constraint_table_usage")
    return _view(
        relation,
        _select(
            relation,
            {
                "table_catalog": _SERVED_NAME,
                "table_schema": "t.schema_name",
                "table_name": "t.table_name",
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "k.schema_name",
                "constraint_name": "k.key_name",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k JOIN catalog_tables t ON t.table_id = k.referenced_table_id",
        ),
    )


def _is_constraint_column_usage() -> str:
    relation = (_IS, "constraint_column_usage")
    return _view(
        relation,
        _select(
            relation,
            {
                "table_catalog": _SERVED_NAME,
                "table_schema": "c.schema_name",
                "table_name": "c.table_name",
                "column_name": "c.sql_name",
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "k.schema_name",
                "constraint_name": "k.key_name",
                SCOPE_COLUMN: "k.table_id",
            },
            "FROM catalog_keys k JOIN catalog_columns c "
            "ON c.table_id = k.referenced_table_id AND c.attnum = ANY("
            "CASE WHEN k.kind = 'f' THEN k.referenced_columns ELSE k.columns END)",
        ),
    )


def _is_check_constraints() -> str:
    relation = (_IS, "check_constraints")
    return _view(
        relation,
        _select(
            relation,
            {
                "constraint_catalog": _SERVED_NAME,
                "constraint_schema": "c.schema_name",
                "constraint_name": f"CAST({schema_oid_sql('c.schema_name')} AS TEXT) || '_' || "
                "CAST(c.relation_oid AS TEXT) || '_' || CAST(c.attnum AS TEXT) || '_not_null'",
                "check_clause": "c.sql_name || ' IS NOT NULL'",
                SCOPE_COLUMN: "c.table_id",
            },
            "FROM catalog_columns c WHERE c.not_null",
        ),
    )


def _is_character_sets() -> str:
    relation = (_IS, "character_sets")
    return _view(
        relation,
        _select(
            relation,
            {
                "character_set_name": "'UTF8'",
                "character_repertoire": "'UCS'",
                "form_of_use": "'UTF8'",
            },
            "",
        ),
    )


def _is_catalog_name() -> str:
    relation = (_IS, "information_schema_catalog_name")
    return _view(relation, _select(relation, {"catalog_name": _SERVED_NAME}, ""))


# --- reference data -----------------------------------------------------------------------------

#: A reference relation, and the condition keeping PostgreSQL's own rows of the server's: a
#: server's relation also lists what is created on it, here the control plane's objects.
_REFERENCE: dict[str, str] = {
    "pg_aggregate": "r.aggfnoid::oid < 16384",
    "pg_am": "r.oid < 16384",
    "pg_amop": "r.oid < 16384",
    "pg_amproc": "r.oid < 16384",
    "pg_cast": "r.oid < 16384",
    "pg_collation": "r.oid < 16384",
    "pg_conversion": "r.oid < 16384",
    "pg_language": "r.oid < 16384",
    "pg_opclass": "r.oid < 16384",
    "pg_operator": "r.oid < 16384",
    "pg_opfamily": "r.oid < 16384",
    "pg_range": "r.rngtypid < 16384",
    "pg_tablespace": "r.oid < 16384",
    "pg_timezone_abbrevs": "TRUE",
    "pg_timezone_names": "TRUE",
    "pg_ts_config": "r.oid < 16384",
    "pg_ts_config_map": "r.mapcfg < 16384",
    "pg_ts_dict": "r.oid < 16384",
    "pg_ts_parser": "r.oid < 16384",
    "pg_ts_template": "r.oid < 16384",
}
#: A column of PostgreSQL 17 a server of another version names otherwise, read by name.
_ACROSS_VERSIONS = {
    ("pg_collation", "colllocale"): "COALESCE(to_jsonb(r) ->> 'colllocale', "
    "to_jsonb(r) ->> 'colliculocale')",
}


def _reference(name: str) -> str:
    relation = (_PG, name)
    values = {
        column: _ACROSS_VERSIONS.get((name, column), f'r."{column}"')
        for column, _, _ in RELATIONS[relation]
    }
    return _view(
        relation,
        _select(relation, values, f"FROM pg_catalog.{name} r WHERE {_REFERENCE[name]}"),
    )


#: raw_array_subscript_handler, which a domain over name subscripts by, as name does.
_NAME_SUBSCRIPT = 6180


def _pg_type() -> str:
    """PostgreSQL's types, and the two PostgreSQL has only with PostGIS (ir_types.SUBTYPES)."""
    relation = (_PG, "pg_type")
    real = {column: f'r."{column}"' for column, _, _ in RELATIONS[relation]}
    own = _select(
        relation,
        {
            **{
                c: f"{v}"
                for c, v in {
                    "typowner": "10",
                    "typlen": "-1",
                    "typbyval": "FALSE",
                    "typtype": "'b'",
                    "typcategory": "'U'",
                    "typispreferred": "FALSE",
                    "typisdefined": "TRUE",
                    "typdelim": "','",
                    "typrelid": "0",
                    "typsubscript": "0",
                    "typelem": "0",
                    "typarray": "0",
                    "typinput": "0",
                    "typoutput": "0",
                    "typreceive": "0",
                    "typsend": "0",
                    "typmodin": "0",
                    "typmodout": "0",
                    "typanalyze": "0",
                    "typalign": "'d'",
                    "typstorage": "'m'",
                    "typnotnull": "FALSE",
                    "typbasetype": "0",
                    "typtypmod": "-1",
                    "typndims": "0",
                    "typcollation": "0",
                }.items()
            },
            "oid": "o.oid",
            "typname": "o.name",
            "typnamespace": str(PUBLIC_OID),
        },
        "FROM (VALUES (8310, 'geometry'), (8311, 'geography')) AS o(oid, name)",
    )
    # information_schema's domains have an oid of each server's own, so a server's are not the
    # ones a catalog column names (RELATIONS): PostgreSQL 17's are listed, as is its shape.
    domains = _select(
        relation,
        {
            "typowner": "10",
            "typlen": "d.typlen",
            "typbyval": "d.typbyval",
            "typtype": "'d'",
            "typcategory": "d.typcategory",
            "typispreferred": "FALSE",
            "typisdefined": "TRUE",
            "typdelim": "','",
            "typrelid": "0",
            "typsubscript": f"CASE d.typbasetype WHEN 19 THEN {_NAME_SUBSCRIPT} ELSE 0 END",
            "typelem": "0",
            "typarray": "0",
            "typinput": "0",
            "typoutput": "0",
            "typreceive": "0",
            "typsend": "0",
            "typmodin": "0",
            "typmodout": "0",
            "typanalyze": "0",
            "typalign": "d.typalign",
            "typstorage": "d.typstorage",
            "typnotnull": "FALSE",
            "typbasetype": "d.typbasetype",
            "typtypmod": "-1",
            "typndims": "0",
            "typcollation": "0",
            "oid": "d.oid",
            "typname": "d.typname",
            "typnamespace": str(INFORMATION_SCHEMA_OID),
        },
        "FROM (VALUES "
        + ", ".join(
            f"({oid}, '{e[1]}', {e[2]}, {str(e[7]).upper()}, '{e[4]}', '{e[8]}', '{e[9]}', {e[6]})"
            for oid, e in sorted(TYPES.items())
            if e[0] == _IS and e[3] == "d"
        )
        + ") AS d(oid, typname, typlen, typbyval, typcategory, typalign, typstorage, typbasetype)",
    )
    server = (
        "FROM pg_catalog.pg_type r JOIN pg_catalog.pg_namespace rn ON rn.oid = r.typnamespace "
        f"WHERE r.oid < 16384 AND rn.nspname <> '{_IS}'"
    )
    return _view(relation, _select(relation, real, server), own, domains, _source_enum_types())


#: The enums the model's sources declare, as the statement is told them (catalog._source_enums):
#: one JSON object each, with its oid, its array's, its schema, name and labels.
_SOURCE_ENUMS = (
    f"JSONB_ARRAY_ELEMENTS(COALESCE(CAST({setting('enums')} AS JSONB), CAST('[]' AS JSONB))) "
    "AS e(enum)"
)


def _source_enum_types() -> str:
    """A source's enum type, as PostgreSQL lists one: of category E, read by enum_in."""
    relation = (_PG, "pg_type")
    return _select(
        relation,
        {
            "oid": "CAST(e.enum ->> 'oid' AS BIGINT)",
            "typname": "e.enum ->> 'name'",
            "typnamespace": schema_oid_sql("e.enum ->> 'schema'"),
            "typowner": str(OWNER_OID),
            "typlen": "4",
            "typbyval": "TRUE",
            "typtype": "'e'",
            "typcategory": "'E'",
            "typispreferred": "FALSE",
            "typisdefined": "TRUE",
            "typdelim": "','",
            "typrelid": "0",
            "typsubscript": "0",
            "typelem": "0",
            "typarray": "CAST(e.enum ->> 'array_oid' AS BIGINT)",
            "typinput": "3506",
            "typoutput": "3507",
            "typreceive": "3532",
            "typsend": "3533",
            "typmodin": "0",
            "typmodout": "0",
            "typanalyze": "0",
            "typalign": "'i'",
            "typstorage": "'p'",
            "typnotnull": "FALSE",
            "typbasetype": "0",
            "typtypmod": "-1",
            "typndims": "0",
            "typcollation": "0",
        },
        f"FROM {_SOURCE_ENUMS}",
    )


def _pg_cursors() -> str:
    """The asking connection's cursors (catalog._cursors_told): those it DECLAREd, and the
    protocol portal whose statement is running, as PostgreSQL lists a portal a Bind created."""
    relation = (_PG, "pg_cursors")
    return _view(
        relation,
        _select(
            relation,
            {
                "name": "c.cursor ->> 'name'",
                "statement": "c.cursor ->> 'statement'",
                "is_holdable": "CAST(c.cursor ->> 'is_holdable' AS BOOLEAN)",
                "is_binary": "CAST(c.cursor ->> 'is_binary' AS BOOLEAN)",
                "is_scrollable": "CAST(c.cursor ->> 'is_scrollable' AS BOOLEAN)",
                "creation_time": "CAST(c.cursor ->> 'creation_time' AS TIMESTAMPTZ)",
            },
            f"FROM JSONB_ARRAY_ELEMENTS(COALESCE(CAST({setting('cursors')} AS JSONB), "
            "CAST('[]' AS JSONB))) AS c(cursor)",
        ),
    )


def _pg_enum() -> str:
    """Each label of a source's enum, in its order. A label's own oid is none the source tells,
    so it is numbered after its type's."""
    relation = (_PG, "pg_enum")
    return _view(
        relation,
        _select(
            relation,
            {
                "oid": "CAST(e.enum ->> 'oid' AS BIGINT) * 1000 + l.n",
                "enumtypid": "CAST(e.enum ->> 'oid' AS BIGINT)",
                "enumsortorder": "l.n",
                "enumlabel": "l.label",
            },
            f"FROM {_SOURCE_ENUMS} CROSS JOIN LATERAL "
            "JSONB_ARRAY_ELEMENTS_TEXT(e.enum -> 'labels') WITH ORDINALITY AS l(label, n)",
        ),
    )


def _conformance(name: str) -> str:
    """The rows PostgreSQL fixes for an information_schema table on SQL conformance."""
    relation = (_IS, name)
    columns = [c for c, _, _ in RELATIONS[relation]]
    return _view(
        relation,
        _select(
            relation,
            {c: f's."{c}"' for c in columns},
            "FROM "
            + _rows(STATIC_ROWS[name], ", ".join(f'"{c}"' for c in columns)).replace(
                "AS _v(", "AS s("
            ),
        ),
    )


# --- every relation -----------------------------------------------------------------------------

_MODEL_VIEWS = {
    (_PG, "pg_namespace"): _pg_namespace,
    (_PG, "pg_class"): _pg_class,
    (_PG, "pg_attribute"): _pg_attribute,
    (_PG, "pg_attrdef"): _pg_attrdef,
    (_PG, "pg_description"): _pg_description,
    (_PG, "pg_constraint"): _pg_constraint,
    (_PG, "pg_index"): _pg_index,
    (_PG, "pg_proc"): _pg_proc,
    (_PG, "pg_roles"): _pg_roles,
    (_PG, "pg_authid"): _pg_authid,
    (_PG, "pg_user"): lambda: _login_roles("pg_user", _MASKED_PASSWORD),
    (_PG, "pg_shadow"): lambda: _login_roles("pg_shadow", "NULL"),
    (_PG, "pg_group"): _pg_group,
    (_PG, "pg_auth_members"): _pg_auth_members,
    (_PG, "pg_database"): _pg_database,
    (_PG, "pg_settings"): _pg_settings,
    (_PG, "pg_tables"): _pg_tables,
    (_PG, "pg_indexes"): _pg_indexes,
    (_PG, "pg_stat_activity"): _pg_stat_activity,
    (_PG, "pg_stat_database"): _pg_stat_database,
    (_PG, "pg_stat_user_tables"): _pg_stat_user_tables,
    (_PG, "pg_locks"): _pg_locks,
    (_PG, "pg_enum"): _pg_enum,
    (_PG, "pg_cursors"): _pg_cursors,
    (_PG, "pg_type"): _pg_type,
    (_IS, "tables"): _is_tables,
    (_IS, "columns"): _is_columns,
    (_IS, "table_constraints"): _is_table_constraints,
    (_IS, "key_column_usage"): _is_key_column_usage,
    (_IS, "referential_constraints"): _is_referential_constraints,
    (_IS, "constraint_table_usage"): _is_constraint_table_usage,
    (_IS, "constraint_column_usage"): _is_constraint_column_usage,
    (_IS, "check_constraints"): _is_check_constraints,
    (_IS, "routines"): _is_routines,
    (_IS, "parameters"): _is_parameters,
    (_IS, "character_sets"): _is_character_sets,
    (_IS, "information_schema_catalog_name"): _is_catalog_name,
}


def _ddl(relation: tuple[str, str]) -> str:
    schema, name = relation
    if relation in _MODEL_VIEWS:
        return _MODEL_VIEWS[relation]()
    if schema == _PG and name in _REFERENCE:
        return _reference(name)
    if schema == _IS and name in STATIC_ROWS:
        return _conformance(name)
    return _empty(relation)


#: The views the relations read, none of them registered, so no statement names one: those that
#: read the views the meta domain lists (column_details, table_keys) after them.
CATALOG_BASE_VIEWS: dict[str, str] = {
    "catalog_tables": _catalog_tables(),
    "catalog_asked_tables": _catalog_asked_tables(),
}
CATALOG_COLUMN_VIEWS: dict[str, str] = {
    "catalog_columns": _catalog_columns(),
}
CATALOG_KEY_VIEWS: dict[str, str] = {
    "catalog_keys": _catalog_keys(),
    "column_defaults": _column_defaults(),
    "catalog_roles": _roles(),
}

#: Each relation's DDL by its registered name: no relation reads another.
CATALOG_VIEWS: dict[str, str] = {
    catalog_view_name(*relation): _ddl(relation) for relation in sorted(RELATIONS)
}
#: is_schemata lists what pg_namespace does.
CATALOG_VIEWS["is_schemata"] = _view(
    (_IS, "schemata"),
    _select(
        (_IS, "schemata"),
        {
            "catalog_name": _SERVED_NAME,
            "schema_name": "n.name",
            "schema_owner": "'provisa'",
        },
        "FROM (SELECT schema_name AS name FROM catalog_tables UNION "
        "SELECT name FROM (VALUES ('pg_catalog'), ('information_schema'), ('public')) AS f(name)) "
        "AS n",
    ),
)

assert SCOPED_BY_COLUMN <= set(CATALOG_VIEWS)


__all__ = [
    "CATALOG_BASE_VIEWS",
    "CATALOG_COLUMN_VIEWS",
    "CATALOG_KEY_VIEWS",
    "CATALOG_VIEWS",
    "LISTED_TABLE",
    "SERVED_COLUMN_NAMES",
    "registered_column_sql_name",
]
