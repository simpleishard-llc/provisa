# Copyright (c) 2026 Kenneth Stott
# Canary: 794b78da-b1c0-4ef6-9e34-651fa90cc0d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every org schema's control-plane columns against the types provisa/core/schema.sql gives them,
for scripts/deploy-cloud.sh's preflight.

V1 has no migrations: schema.sql creates each table IF NOT EXISTS, so a column whose type schema.sql
changed keeps its old type in every org schema laid out before the change, and the pushed code
fails on it at run time. On 2026-12-18 the 518 patch deploy found model_names.table_id still
INTEGER (schema.sql: BIGINT) in an org schema with six views built on it, after it had already
rebuilt and pushed everything. The deploy now asks first, and refuses naming each column and the
views that hold it; it never alters the database itself (a column a view reads cannot change type
until the view is dropped, which is the maintainer's decision, not the deploy's).

  sql SCHEMA_SQL   print the psql script deploy-cloud.sh runs against the control plane: one
                   read-only transaction whose rows are the mismatches, one a line, each starting
                   with MISMATCH_PREFIX and naming the schema, table, column, the live type,
                   schema.sql's type and every view that depends on the column (directly or
                   through another view)

The types are compared as PostgreSQL's format_type() names them; a type schema.sql uses that this
script cannot name that way is refused by name, never guessed.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The package root installs core/statement_text before any parse (REQ-039, REQ-203): a comment in
# schema.sql never writes the metadata of the tree it is read into.
import provisa  # noqa: E402,F401
import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.errors import ErrorLevel  # noqa: E402

#: What starts each mismatch row of the script's output.
MISMATCH_PREFIX = "schema mismatch: "

#: schema.sql's type spellings (sqlglot's PostgreSQL rendering), as format_type() names them.
_FORMAT_TYPE = {
    "BIGINT": "bigint",
    "BIGSERIAL": "bigint",
    "BOOLEAN": "boolean",
    "BYTEA": "bytea",
    "DATE": "date",
    "DOUBLE PRECISION": "double precision",
    "INT": "integer",
    "JSON": "json",
    "JSONB": "jsonb",
    "REAL": "real",
    "SERIAL": "integer",
    "SMALLINT": "smallint",
    "TEXT": "text",
    "TIMESTAMP": "timestamp without time zone",
    "TIMESTAMPTZ": "timestamp with time zone",
    "UUID": "uuid",
    # pgvector's type, created in public (on the control plane's search_path).
    "PUBLIC.VECTOR": "vector",
}

_DO_BODY = re.compile(r"\$\$(.*?)\$\$", re.S)
_ADD_COLUMN = re.compile(
    r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?\w+\s+ADD\s+COLUMN\b[^;]*;", re.I | re.S
)


def _format_type(table: str, column: str, kind: exp.DataType) -> str:
    rendered = kind.sql("postgres").upper()
    array = ""
    while rendered.endswith("[]"):
        rendered, array = rendered[:-2], array + "[]"
    name = _FORMAT_TYPE.get(rendered)
    if name is None:
        raise SystemExit(
            f"schema.sql {table}.{column}: type {kind.sql('postgres')} has no format_type() name "
            "in scripts/deploy_schema_types.py; add it there"
        )
    return name + array


def _column(table: str, definition: exp.ColumnDef) -> tuple[str, str]:
    kind = definition.args.get("kind")
    if kind is None:
        raise SystemExit(f"schema.sql {table}.{definition.name}: a column with no type")
    return definition.name, _format_type(table, definition.name, kind)


def _alter(statement: exp.Alter, tables: dict[str, dict[str, str]]) -> None:
    table = statement.this.name
    columns = tables.get(table)
    if columns is None:
        return
    for action in statement.args.get("actions") or []:
        if isinstance(action, exp.ColumnDef):
            # ADD COLUMN IF NOT EXISTS: a column the CREATE (or an earlier ADD) gave keeps its type.
            name, kind = _column(table, action)
            columns.setdefault(name, kind)
        elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() == "COLUMN":
            for dropped in action.args.get("tables") or []:
                columns.pop(dropped.name, None)


def expected_columns(schema_sql: str) -> dict[str, dict[str, str]]:
    """Each table schema.sql leaves in an org schema laid out from it, its columns and their
    format_type() names, in statement order: CREATE TABLE, then ADD COLUMN (top level and inside
    DO blocks), DROP COLUMN and DROP TABLE."""
    tables: dict[str, dict[str, str]] = {}
    for statement in sqlglot.parse(schema_sql, read="postgres", error_level=ErrorLevel.IGNORE):
        if statement is None:
            continue
        if isinstance(statement, exp.Create) and (statement.kind or "").upper() == "TABLE":
            schema = statement.this
            if not isinstance(schema, exp.Schema):
                continue
            table = schema.this.name
            columns = tables.setdefault(table, {})
            for definition in schema.expressions:
                if isinstance(definition, exp.ColumnDef):
                    name, kind = _column(table, definition)
                    columns.setdefault(name, kind)
        elif isinstance(statement, exp.Alter) and (statement.kind or "").upper() == "TABLE":
            _alter(statement, tables)
        elif isinstance(statement, exp.Drop) and (statement.kind or "").upper() == "TABLE":
            for dropped in statement.find_all(exp.Table):
                tables.pop(dropped.name, None)
        elif isinstance(statement, exp.Command) and statement.this.upper() == "DO":
            body = _DO_BODY.search(statement.sql("postgres"))
            if body is None:
                continue
            for add in _ADD_COLUMN.findall(body.group(1)):
                parsed = sqlglot.parse_one(add, read="postgres")
                if isinstance(parsed, exp.Alter):
                    _alter(parsed, tables)
    return tables


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def mismatch_query(schema_sql: str) -> str:
    """One SELECT, read-only: a row per org schema column whose type is not schema.sql's, with
    the views that depend on it (directly or through another view)."""
    rows = ",\n    ".join(
        f"({_literal(table)}, {_literal(column)}, {_literal(kind)})"
        for table, columns in sorted(expected_columns(schema_sql).items())
        for column, kind in sorted(columns.items())
    )
    return f"""WITH RECURSIVE expected(tbl, col, typ) AS (
  VALUES
    {rows}
),
mismatch AS (
  SELECT c.oid AS rel, a.attnum, n.nspname, c.relname, a.attname,
         format_type(a.atttypid, a.atttypmod) AS live, e.typ
    FROM expected e
    JOIN pg_catalog.pg_class c ON c.relname = e.tbl AND c.relkind IN ('r', 'p')
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname LIKE 'org\\_%'
    JOIN pg_catalog.pg_attribute a
      ON a.attrelid = c.oid AND a.attname = e.col AND a.attnum > 0 AND NOT a.attisdropped
   WHERE format_type(a.atttypid, a.atttypmod) <> e.typ
),
dependents(rel, attnum, view) AS (
  SELECT m.rel, m.attnum, r.ev_class
    FROM mismatch m
    JOIN pg_catalog.pg_depend d
      ON d.classid = 'pg_catalog.pg_rewrite'::regclass
     AND d.refclassid = 'pg_catalog.pg_class'::regclass
     AND d.refobjid = m.rel AND d.refobjsubid = m.attnum
    JOIN pg_catalog.pg_rewrite r ON r.oid = d.objid AND r.ev_class <> m.rel
  UNION
  SELECT p.rel, p.attnum, r.ev_class
    FROM dependents p
    JOIN pg_catalog.pg_depend d
      ON d.classid = 'pg_catalog.pg_rewrite'::regclass
     AND d.refclassid = 'pg_catalog.pg_class'::regclass
     AND d.refobjid = p.view
    JOIN pg_catalog.pg_rewrite r ON r.oid = d.objid AND r.ev_class <> p.view
)
SELECT {_literal(MISMATCH_PREFIX)} || format('%I.%I.%I is %s, schema.sql says %s; views on it: %s',
         m.nspname, m.relname, m.attname, m.live, m.typ,
         (SELECT coalesce(string_agg(DISTINCT format('%I.%I', vn.nspname, v.relname), ', '),
                          'none')
            FROM dependents p
            JOIN pg_catalog.pg_class v ON v.oid = p.view
            JOIN pg_catalog.pg_namespace vn ON vn.oid = v.relnamespace
           WHERE p.rel = m.rel AND p.attnum = m.attnum))
  FROM mismatch m
 ORDER BY m.nspname, m.relname, m.attname"""


def psql_script(schema_sql: str) -> str:
    """The query as deploy-cloud.sh's run_sql runs it: quiet, rows only, in a READ ONLY
    transaction, so nothing it runs can change the control plane."""
    return (
        "\\set QUIET on\n"
        "\\pset pager off\n"
        "\\pset tuples_only on\n"
        "\\pset format unaligned\n"
        "BEGIN TRANSACTION READ ONLY;\n"
        f"{mismatch_query(schema_sql)};\n"
        "COMMIT;\n"
    )


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "sql":
        print(f"usage: {Path(argv[0]).name} sql SCHEMA_SQL", file=sys.stderr)
        return 2
    # sqlglot reports each DO block and function body it keeps as a raw command; expected_columns
    # reads the DO blocks' ADD COLUMNs itself and no function body declares a column.
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    sys.stdout.write(psql_script(Path(argv[2]).read_text()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
