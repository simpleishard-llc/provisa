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

The CHECK constraints too. CREATE TABLE IF NOT EXISTS leaves a table's checks as they were when it
was made: on 2026-12-24 the 521 release's demo-context task failed on
reference_citations_citer_kind_check, which the live control DB still held without schema.sql's
'term', so a glossary term of the default org could not cite a document. What a check should be is
read from a layout, not from schema.sql's text, which PostgreSQL rewrites (IN becomes = ANY (ARRAY
...)): the product's own layout (init_registry_schema for public, init_schema over schema.sql for an
org schema) is run on a throwaway embedded PostgreSQL, and each check pg_get_constraintdef gives
there is what every org schema's and public's must be. Each difference is a row starting with
CHECK_PREFIX that names it and the exact ALTER TABLE that brings it to schema.sql. Not reported,
in an org schema, what the start puts right itself: a check that differs which schema.sql drops and
adds again (DROP CONSTRAINT IF EXISTS, then ADD), a missing one it adds (ADD CONSTRAINT), one it
drops; nor, anywhere, a missing check on a column the table does not have yet, which the start adds
with its column. public's checks are the platform registry's metadata (schema_admin.py) of the
checkout that runs this.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The package root installs core/statement_text before any parse (REQ-039, REQ-203): a comment in
# schema.sql never writes the metadata of the tree it is read into.
import provisa  # noqa: E402,F401
import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.errors import ErrorLevel  # noqa: E402

#: What starts each mismatch row of the script's output.
MISMATCH_PREFIX = "schema mismatch: "

#: What starts each row of a CHECK constraint that is not schema.sql's.
CHECK_PREFIX = "check mismatch: "

#: The org whose schema the throwaway layout makes (laid_out_checks): its checks are every org
#: schema's.
_LAYOUT_ORG = "default"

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


@dataclass(frozen=True)
class Check:
    """One CHECK constraint as a layout leaves it: ``scope`` is ``public`` (the platform registry)
    or ``org`` (every org schema), ``definition`` is pg_get_constraintdef's and ``columns`` the
    columns it reads."""

    scope: str
    table: str
    name: str
    definition: str
    columns: tuple[str, ...]


#: The checks of one schema, by pg_get_constraintdef, with the columns each reads.
_CHECKS_OF = """
SELECT c.relname, k.conname, pg_catalog.pg_get_constraintdef(k.oid),
       coalesce((SELECT array_agg(a.attname::text ORDER BY a.attname)
                   FROM pg_catalog.pg_attribute a
                  WHERE a.attrelid = c.oid AND a.attnum = ANY (k.conkey)), '{}')
  FROM pg_catalog.pg_constraint k
  JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE k.contype = 'c' AND n.nspname = %s
 ORDER BY c.relname, k.conname
"""


def read_checks(conn: Any, schema: str, scope: str) -> list[Check]:
    """The checks of ``schema`` on the psycopg connection ``conn``, as ``scope``'s."""
    return [
        Check(scope, table, name, definition, tuple(columns))
        for table, name, definition, columns in conn.execute(_CHECKS_OF, (schema,)).fetchall()
    ]


async def _lay_out(url: str, schema_sql: str) -> None:
    """The product's layout of a control plane at ``url``: the platform registry in public and
    org ``_LAYOUT_ORG``'s schema from ``schema_sql``, as a deployment's start lays them out."""
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.db import init_schema
    from provisa.core.schema_admin import init_registry_schema

    engine = create_engine_from_url(url)
    try:
        await init_registry_schema(Database(engine, name="admin"), _LAYOUT_ORG)
        await init_schema(Database(engine, name="layout"), schema_sql, org_id=_LAYOUT_ORG)
    finally:
        engine.dispose()


def laid_out_checks(schema_sql: str) -> list[Check]:
    """Every check the product's layout gives public and an org schema, read from that layout on a
    throwaway embedded PostgreSQL (pgserver, as the desktop profile's ephemeral control plane),
    stopped and removed afterwards."""
    import psycopg

    from provisa.core import control_plane_pg
    from provisa.core.environments import org_schema
    from provisa.transpiler.metadata_settings import CLIENT_ROLE

    datadir = Path(tempfile.mkdtemp(prefix="provisa-checks-"))
    pgdata = datadir / "control-pg"
    try:
        host, port, password = control_plane_pg.start(str(pgdata))
        dsn = f"postgresql://provisa:{password}@/provisa?host={host}&port={port}"
        with psycopg.connect(dsn, autocommit=True) as conn:
            # REQ-2190: the role a client's catalog SQL runs as is the cluster's, as a
            # deployment's control plane has it (tests/pg_control_plane.py build_template).
            conn.execute(
                f"DO $$ BEGIN CREATE ROLE {CLIENT_ROLE} NOLOGIN NOINHERIT; "  # type: ignore[arg-type]
                "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
            )
        asyncio.run(
            _lay_out(
                f"postgresql+psycopg://provisa:{password}@/provisa?host={host}&port={port}",
                schema_sql,
            )
        )
        with psycopg.connect(dsn) as conn:
            return [
                *read_checks(conn, "public", "public"),
                *read_checks(conn, org_schema(_LAYOUT_ORG), "org"),
            ]
    finally:
        control_plane_pg.stop(str(pgdata))
        shutil.rmtree(datadir)


_DROPPED = re.compile(r"DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+(\w+)", re.I)
_ADDED = re.compile(r"ADD\s+CONSTRAINT\s+(\w+)", re.I)


@dataclass(frozen=True)
class StartFixes:
    """What schema.sql does to an org schema's existing constraints at every start, by name:
    ``dropped`` (DROP CONSTRAINT IF EXISTS), ``added`` (ADD CONSTRAINT, made when it is missing)
    and ``redone`` (both: whatever the live control DB holds of it, the start makes it
    schema.sql's)."""

    dropped: frozenset[str]
    added: frozenset[str]

    @property
    def redone(self) -> frozenset[str]:
        return self.dropped & self.added


def start_fixes(schema_sql: str) -> StartFixes:
    """The constraints schema.sql drops or adds at every start (:class:`StartFixes`)."""
    return StartFixes(
        frozenset(_DROPPED.findall(schema_sql)), frozenset(_ADDED.findall(schema_sql))
    )


def _names(names: Iterable[str]) -> str:
    return ", ".join(_literal(name) for name in sorted(names)) or "NULL"


def _array(items: Iterable[str]) -> str:
    return "ARRAY[" + ", ".join(_literal(item) for item in items) + "]::text[]"


def check_query(checks: list[Check], fixes: StartFixes) -> str:
    """One SELECT, read-only: a row per check of public or an org schema that is not the layout's
    (``checks``) -- one that differs, one missing, one the layout has not -- each naming the exact
    ALTER TABLE that brings it to schema.sql. ``fixes``: what the start puts right in an org schema
    itself, left out (a check it redoes that differs, one it adds that is missing, one it drops)."""
    if not checks:
        raise SystemExit("the layout has no CHECK constraint to compare: it did not run")
    rows = ",\n    ".join(
        f"({_literal(c.scope)}, {_literal(c.table)}, {_literal(c.name)}, {_literal(c.definition)},"
        f" {_array(c.columns)})"
        for c in checks
    )
    prefix = _literal(CHECK_PREFIX)
    return f"""WITH expected(scope, tbl, con, def, cols) AS (
  VALUES
    {rows}
),
tables AS (
  SELECT c.oid AS rel, n.nspname, c.relname,
         CASE WHEN n.nspname = 'public' THEN 'public' ELSE 'org' END AS scope
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
   WHERE c.relkind IN ('r', 'p') AND (n.nspname = 'public' OR n.nspname LIKE 'org\\_%')
),
live AS (
  SELECT t.rel, t.nspname, t.relname, t.scope, k.conname,
         pg_catalog.pg_get_constraintdef(k.oid) AS def
    FROM tables t
    JOIN pg_catalog.pg_constraint k ON k.conrelid = t.rel AND k.contype = 'c'
)
SELECT {prefix} || format('%I.%I: %I is %s, schema.sql has %s; to bring it to schema.sql: '
         'ALTER TABLE %I.%I DROP CONSTRAINT %I, ADD CONSTRAINT %I %s;',
         l.nspname, l.relname, l.conname, l.def, e.def,
         l.nspname, l.relname, l.conname, l.conname, e.def)
  FROM live l
  JOIN expected e ON e.scope = l.scope AND e.tbl = l.relname AND e.con = l.conname
 WHERE l.def <> e.def
   AND NOT (l.scope = 'org' AND l.conname IN ({_names(fixes.redone)}))
UNION ALL
SELECT {prefix} || format('%I.%I: %I is missing, schema.sql has %s; to bring it to schema.sql: '
         'ALTER TABLE %I.%I ADD CONSTRAINT %I %s;',
         t.nspname, t.relname, e.con, e.def, t.nspname, t.relname, e.con, e.def)
  FROM tables t
  JOIN expected e ON e.scope = t.scope AND e.tbl = t.relname
 WHERE NOT EXISTS (SELECT 1 FROM live l WHERE l.rel = t.rel AND l.conname = e.con)
   AND NOT (t.scope = 'org' AND e.con IN ({_names(fixes.added)}))
   AND NOT EXISTS (
         SELECT 1 FROM unnest(e.cols) AS col(name)
          WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                             WHERE a.attrelid = t.rel AND a.attname = col.name
                               AND a.attnum > 0 AND NOT a.attisdropped))
UNION ALL
SELECT {prefix} || format('%I.%I: %I is %s, schema.sql has no such check; '
         'to bring it to schema.sql: ALTER TABLE %I.%I DROP CONSTRAINT %I;',
         l.nspname, l.relname, l.conname, l.def, l.nspname, l.relname, l.conname)
  FROM live l
 WHERE EXISTS (SELECT 1 FROM expected e WHERE e.scope = l.scope AND e.tbl = l.relname)
   AND NOT EXISTS (SELECT 1 FROM expected e
                    WHERE e.scope = l.scope AND e.tbl = l.relname AND e.con = l.conname)
   AND NOT (l.scope = 'org' AND l.conname IN ({_names(fixes.dropped)}))
 ORDER BY 1"""


def psql_script(schema_sql: str, checks: list[Check]) -> str:
    """Both queries as deploy-cloud.sh's run_sql runs them: quiet, rows only, in one READ ONLY
    transaction, so nothing they run can change the control plane. ``checks``: the layout's
    (:func:`laid_out_checks`)."""
    return (
        "\\set QUIET on\n"
        "\\pset pager off\n"
        "\\pset tuples_only on\n"
        "\\pset format unaligned\n"
        "BEGIN TRANSACTION READ ONLY;\n"
        f"{mismatch_query(schema_sql)};\n"
        f"{check_query(checks, start_fixes(schema_sql))};\n"
        "COMMIT;\n"
    )


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "sql":
        print(f"usage: {Path(argv[0]).name} sql SCHEMA_SQL", file=sys.stderr)
        return 2
    # sqlglot reports each DO block and function body it keeps as a raw command; expected_columns
    # reads the DO blocks' ADD COLUMNs itself and no function body declares a column.
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    schema_sql = Path(argv[2]).read_text()
    sys.stdout.write(psql_script(schema_sql, laid_out_checks(schema_sql)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
