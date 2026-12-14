# Copyright (c) 2026 Kenneth Stott
# Canary: badbdb7d-6a17-48cf-9135-36cfaaaa9441
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""pgwire catalog and type conformance: Provisa against a real PostgreSQL (REQ-2167).

Run in the pgwire conformance job (.github/workflows/conformance-pgwire.yml), with psycopg against
both servers. Three parts, each written as data -- a difference is a finding, never an exit status:

1. Catalog shape. For every pg_catalog and information_schema relation real PostgreSQL has that
   Provisa serves, the columns Provisa's RowDescription gives for ``SELECT * FROM <rel> LIMIT 0``
   against pg_attribute (name, order, type OID, typmod), a domain column as its base type and
   typmod, as PostgreSQL's own RowDescription describes it (printtup.c getBaseTypeAndTypmod). For every overload of every pg_catalog
   function, the call PostgreSQL requires (pgwire_function_probe.py) through Provisa: whether it
   is served, and its result type against what PostgreSQL returns for the same call. An overload
   PostgreSQL itself cannot call, and an index function not served, are skipped by design.
2. Coverage. The relations and functions real PostgreSQL has that Provisa does not serve, and the
   catalog relations Provisa serves that PostgreSQL does not have.
3. Type conversions. For each column of the fixture table (one value of each type, read through
   the source Provisa registers over it) and for the casts tools commonly issue, the type OID,
   typmod and the text and binary encodings Provisa sends, against what PostgreSQL sends for the
   same statement.

The fixture lives in the real PostgreSQL at ``conformance.types_fixture``; Provisa's model presents
it under exactly that name (domain ``conformance`` as the schema, the table under its own name), so
the same statement runs unchanged on both servers.

Usage:
  pgwire_catalog_types.py seed   --pg <dsn>
  pgwire_catalog_types.py config --out <provisa.yaml> --pg-port <port>
  pgwire_catalog_types.py assignments --extra-access <access.yaml> --user <job user>
  pgwire_catalog_types.py probe  --pg <dsn> --provisa <dsn> --out-json <f> --out-md <f>
  pgwire_catalog_types.py combine --pgspec <f> [--catalog <f>] --out <f>

Each part's every case is passed, skipped by design or failed (REQ-2167, amended 2026-10-28):
``combine`` writes the run's artifact, the parts with their counts summed at the top.
"""

# Requirements: REQ-2167

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import pq

import by_design
import pgwire_function_probe as function_probe

if TYPE_CHECKING:
    from provisa.transpiler.bind_style import BindStyle, BoundStatement

FIXTURE_SCHEMA = "conformance"
FIXTURE_TABLE = "types_fixture"

# (column, PostgreSQL type, literal) -- one value of each type a source column can carry.
FIXTURE: list[tuple[str, str, str]] = [
    ("c_bool", "boolean", "true"),
    ("c_int2", "smallint", "32767"),
    ("c_int4", "integer", "2147483647"),
    ("c_int8", "bigint", "9223372036854775807"),
    ("c_float4", "real", "3.14"),
    ("c_float8", "double precision", "2.718281828459045"),
    ("c_numeric", "numeric", "12345.6789"),
    ("c_numeric_10_2", "numeric(10,2)", "12345.67"),
    ("c_text", "text", "'hello pgwire'"),
    ("c_varchar", "character varying", "'varchar value'"),
    ("c_varchar_20", "character varying(20)", "'bounded'"),
    ("c_bpchar_5", "character(5)", "'ab'"),
    ("c_bytea", "bytea", "'\\xdeadbeef'"),
    ("c_date", "date", "'2024-06-15'"),
    ("c_time", "time without time zone", "'12:30:45.123456'"),
    ("c_timetz", "time with time zone", "'12:30:45+02'"),
    ("c_timestamp", "timestamp without time zone", "'2024-06-15 12:30:45.123456'"),
    ("c_timestamptz", "timestamp with time zone", "'2024-06-15 12:30:45.123456+00'"),
    ("c_interval", "interval", "'1 day 02:03:04'"),
    ("c_uuid", "uuid", "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"),
    ("c_json", "json", '\'{"key": "value", "n": 1}\''),
    ("c_jsonb", "jsonb", '\'{"key": "value", "n": 1}\''),
    ("c_inet", "inet", "'192.168.0.1/24'"),
    ("c_cidr", "cidr", "'10.0.0.0/8'"),
    ("c_macaddr", "macaddr", "'08:00:2b:01:02:03'"),
    ("c_int4_array", "integer[]", "'{1,2,3}'"),
    ("c_text_array", "text[]", "'{a,b,c}'"),
    ("c_float8_array", "double precision[]", "'{1.5,2.5}'"),
    ("c_oid", "oid", "12345"),
    ("c_money", "money", "'12.34'"),
    ("c_xml", "xml", "'<a>1</a>'"),
    ("c_point", "point", "'(1,2)'"),
]

# Expressions tools issue as they connect and introspect (JDBC, DBeaver, psql, BI tools), each
# run as ``SELECT <expr> AS v`` on both servers.
CASTS: list[str] = [
    "1::int2",
    "1::int4",
    "1::int8",
    "1.5::float4",
    "1.5::float8",
    "'12345.6789'::numeric",
    "'12345.6789'::numeric(10,2)",
    "'x'::text",
    "'x'::varchar",
    "'x'::varchar(10)",
    "'x'::char(3)",
    "'x'::bpchar",
    "'x'::name",
    "true",
    "'t'::boolean",
    "'2024-06-15'::date",
    "'12:30:45'::time",
    "'2024-06-15 12:30:45'::timestamp",
    "'2024-06-15 12:30:45+00'::timestamptz",
    "'1 day'::interval",
    "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid",
    "'{\"a\": 1}'::json",
    "'{\"a\": 1}'::jsonb",
    "'\\xdeadbeef'::bytea",
    "ARRAY[1,2,3]",
    "ARRAY['a','b']",
    "'{1,2}'::int4[]",
    "'{a,b}'::text[]",
    "1::oid",
    "23::regtype",
    "'int4'::regtype",
    "23::regtype::text",
    "'pg_catalog.pg_class'::regclass",
    "'pg_catalog.pg_class'::regclass::oid",
    "'pg_catalog'::regnamespace",
    "1::text",
    "1::varchar",
    "1::bigint::text",
    "'1'::int4",
    "NULL",
    "NULL::int4",
    "NULL::text",
    "NULL::timestamptz",
    "'192.168.0.1'::inet",
    "current_schema()",
    "current_database()",
    "current_user",
    "session_user",
    "pg_catalog.format_type(23, NULL)",
    "pg_catalog.format_type(1043, 24)",
    "pg_catalog.pg_get_userbyid(10)",
    "pg_catalog.has_schema_privilege('pg_catalog', 'USAGE')",
    "pg_catalog.pg_encoding_to_char(6)",
    "pg_catalog.obj_description(0)",
    "pg_catalog.col_description(0, 0)",
    "pg_catalog.pg_table_is_visible(0)",
    "pg_catalog.array_to_string(ARRAY[1,2], ',')",
    "pg_catalog.quote_ident('x')",
    "pg_catalog.set_config('application_name', 'conformance', false)",
    "pg_catalog.current_setting('server_version_num')",
    "pg_catalog.current_setting('standard_conforming_strings')",
]

_REL_KINDS = "('r','v','m','f','p')"


# --- connections ------------------------------------------------------------------------------


class Server:
    """A raw libpq connection that reconnects when the server dropped it."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.conn = psycopg.connect(dsn, autocommit=True)

    def _ensure(self) -> None:
        if self.conn.closed or self.conn.pgconn.status != pq.ConnStatus.OK:
            try:
                self.conn.close()
            finally:
                self.conn = psycopg.connect(self.dsn, autocommit=True)

    def run(
        self,
        sql: str,
        result_format: int = 0,
        params: list[tuple[int, bytes | None, int]] | None = None,
    ) -> dict[str, Any]:
        """One statement over the extended protocol: its fields, first row, or its error.
        ``params`` are its bind parameters, each (type OID, value, format code)."""
        params = params or []
        try:
            self._ensure()
            res = self.conn.pgconn.exec_params(
                sql.encode(),
                [value for _, value, _ in params],
                param_types=[oid for oid, _, _ in params],
                param_formats=[fmt for _, _, fmt in params],
                result_format=result_format,
            )
        except psycopg.Error as exc:
            return {"ok": False, "error": f"connection: {exc}".strip()}
        if res.status not in (pq.ExecStatus.TUPLES_OK, pq.ExecStatus.COMMAND_OK):
            msg = (res.error_message or b"").decode(errors="replace").strip()
            state = res.error_field(pq.DiagnosticField.SQLSTATE)
            return {
                "ok": False,
                "error": msg[:400],
                "sqlstate": state.decode() if state else "",
                "primary": msg.split("\n", 1)[0],
            }
        fields = [
            {
                "name": (res.fname(i) or b"").decode(),
                "type_oid": res.ftype(i),
                "typmod": res.fmod(i),
                "format": res.fformat(i),
            }
            for i in range(res.nfields)
        ]
        row = None
        if res.ntuples:
            row = [res.get_value(0, i) for i in range(res.nfields)]
        return {"ok": True, "fields": fields, "row": row}

    def rows(self, sql: str) -> list[tuple]:
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()


def _encode(value: bytes | None) -> str | None:
    return None if value is None else value.hex()


def _text(value: bytes | None) -> str | None:
    return None if value is None else value.decode(errors="replace")


# --- seed -------------------------------------------------------------------------------------


def seed(pg_dsn: str) -> None:
    cols = ", ".join(f"{name} {typ}" for name, typ, _ in FIXTURE)
    vals = ", ".join(lit for _, _, lit in FIXTURE)
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {FIXTURE_SCHEMA}")
        conn.execute(f"DROP TABLE IF EXISTS {FIXTURE_SCHEMA}.{FIXTURE_TABLE}")
        conn.execute(f"CREATE TABLE {FIXTURE_SCHEMA}.{FIXTURE_TABLE} ({cols})")
        conn.execute(f"INSERT INTO {FIXTURE_SCHEMA}.{FIXTURE_TABLE} VALUES ({vals})")
        # What the function probe's calls need that PostgreSQL ships none of.
        conn.execute(f"DROP TYPE IF EXISTS {function_probe.PROBE_ENUM}")
        conn.execute(f"CREATE TYPE {function_probe.PROBE_ENUM} AS ENUM ('a', 'b')")
        conn.execute(f"DROP SEQUENCE IF EXISTS {function_probe.PROBE_SEQUENCE}")
        conn.execute(f"CREATE SEQUENCE {function_probe.PROBE_SEQUENCE}")
        conn.execute(f"DROP TABLE IF EXISTS {function_probe.PROBE_IDENTITY}")
        conn.execute(
            f"CREATE TABLE {function_probe.PROBE_IDENTITY} "
            "(id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, note text)"
        )
    print(f"seeded {FIXTURE_SCHEMA}.{FIXTURE_TABLE}: {len(FIXTURE)} columns, one row")


def registered_typing(pg_type: str) -> dict[str, Any]:
    """How a PostgreSQL source column of ``pg_type`` registers, decided as registration decides
    it (provisa/api/admin/introspect.py ``_pg_column_typing``): an array by ``column_typing``
    (JSON with its depth, element type and native spelling, REQ-1965), a character type as text
    keeping its native type (``character_typing``, REQ-1961), a sized decimal or a
    timestamp declaring its precision keeping it (REQ-1961), a subtype as itself (REQ-2171: money
    is not sampled as an unsized numeric), any other scalar by ``to_ir``. The column fields,
    ``data_type`` first."""
    from provisa.core.ir_types import character_typing, column_typing, subtype_of, to_ir
    from provisa.core.numeric_type import numeric_size_of
    from provisa.core.temporal_type import sized_time, sized_timestamp

    subtype = subtype_of(pg_type, "postgresql")
    if subtype is not None:
        return {"data_type": subtype}
    typing = character_typing(pg_type, "postgresql") or column_typing(pg_type, "postgresql")
    if typing.native_type:
        return {
            "data_type": typing.data_type,
            "array_depth": typing.array_depth,
            "element_type": typing.element_type,
            "native_type": typing.native_type,
            "native_platform": typing.native_platform,
        }
    if numeric_size_of(typing.data_type) is not None:
        return {"data_type": typing.data_type}
    sized = sized_timestamp(pg_type) or sized_time(pg_type)
    if sized is not None:
        return {"data_type": sized}  # a timestamp or time keeps its declared precision (REQ-1961)
    return {"data_type": to_ir(pg_type)}


class _SourcePool:
    """The job's PostgreSQL as registration's source pool reads it (``execute`` of one source)."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def dialect_for(self, source_id: str) -> str:
        """The source's dialect, as ``SourcePool.dialect_for`` gives it: PostgreSQL."""
        return "postgres"

    def bind_style(self, source_id: str) -> BindStyle:
        """psycopg's bind style, as the pooled PostgreSQL driver declares it (REQ-913)."""
        from provisa.transpiler.bind_style import PYFORMAT

        return PYFORMAT

    async def execute(self, source_id: str, sql: BoundStatement) -> Any:  # REQ-913
        from types import SimpleNamespace

        with psycopg.connect(self.dsn, autocommit=True) as conn:
            if sql.values:
                cursor = conn.execute(sql.text, sql.parameters)
            else:
                cursor = conn.execute(sql.text)
            return SimpleNamespace(rows=cursor.fetchall())


def _sized_numeric(pg_dsn: str, column: str, table: str = FIXTURE_TABLE) -> dict[str, Any]:
    """An unsized numeric column as registration records it: ``numeric(38, s)``, ``s`` read from
    the table's values by registration's own sampling (REQ-2167), with the bare ``numeric`` the
    source declares as its native type (REQ-826: the size was measured, not declared)."""
    import asyncio

    from provisa.api.admin.introspect import _sized_numeric as sample

    typing = asyncio.run(
        sample(
            _SourcePool(pg_dsn),
            "conformance-pg",
            FIXTURE_SCHEMA,
            table,
            column,
            platform="postgresql",
        )
    )
    return {
        "data_type": typing.data_type,
        "native_type": typing.native_type,
        "native_platform": typing.native_platform,
    }


def registered_columns(
    columns: Iterable[tuple[str, str]], sized: Callable[[str], dict[str, Any]]
) -> list[tuple[str, str, dict[str, Any]]]:
    """``columns``, each (column, pg type), as ``[(column, pg type, registered column fields)]``,
    ``sized`` giving an unsized numeric column's. Every column registers (REQ-2171: a type that
    fits no IR type is text)."""
    registered: list[tuple[str, str, dict[str, Any]]] = []
    for name, typ in columns:
        typing = registered_typing(typ)
        if typing["data_type"] == "numeric":
            typing = sized(name)
        registered.append((name, typ, typing))
    return registered


def registrable_columns(pg_dsn: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The fixture's columns as ``registered_columns`` gives them."""
    columns = [(name, typ) for name, typ, _ in FIXTURE]
    return registered_columns(columns, lambda column: _sized_numeric(pg_dsn, column))


#: The user the Cypher TCK's Bolt sessions sign in as (.github/workflows/conformance-cypher.yml).
TCK_SESSION_USER = "tck-session"


def provisa_config(pg_port: int, pg_dsn: str) -> dict[str, Any]:
    """The model the conformance instance boots with, on the engine the job names in
    ``$PROVISA_ENGINE`` (the DuckDB engine unless it names one).

    The basic provider with SCRAM: pgwire proves the job user's password, and the user acts as
    ``org_admin``. One domain, ``conformance``, which pgwire presents as the schema; one
    PostgreSQL source over the job's real PostgreSQL; one table, ``types_fixture``, registered from
    that source's ``conformance`` schema under its own name and alias, every registrable column
    typed as registration types a PostgreSQL column (``registered_type``) and visible to
    ``org_admin``. So ``conformance.types_fixture`` names the same relation on both servers. A
    column whose type registration refuses is left out of the model and named in the report.
    pgspec needs nothing here: every table it touches it creates itself as a session temporary
    table."""
    registered = registrable_columns(pg_dsn)
    engine = os.environ.get("PROVISA_ENGINE") or "duckdb"
    # ClickHouse's PostgreSQL database engine mounts one schema, public unless the source's hint
    # says otherwise (ClickHousePostgresConnector); no other engine reads it for this source.
    clickhouse = engine in ("clickhouse", "clickhouse-server")
    hints = {"federation_hints": {"schema": FIXTURE_SCHEMA}} if clickhouse else {}
    return {
        "federation_engine": engine,
        "auth": {
            # Password auth with SCRAM-SHA-256 (REQ-1394), so pgspec's auth tests prove a password
            # rather than meet trust mode. The instance's org_admin, seated by first-run setup
            # (scripts/seed_org_admin.py, REQ-1264), creates the job's one user (CONFORMANCE_USER)
            # once the server is up; that user is org_admin by default.
            "provider": "basic",
            "scram": True,
            "jwt_secret": "${env:CONFORMANCE_JWT_SECRET}",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": "org_admin"}],
            # No rule: the control plane holds the assignments, so a sign-in acts only as a role
            # it holds (REQ-120, REQ-1263). A user acting as a role of its own is assigned it: the
            # Cypher TCK's session user tck_empty (.github/workflows/conformance-cypher.yml), a
            # job user the roles of its extra access (job_assignments).
            "role_mapping": [],
            # The role a pgwire login acts as when its user names none.
            "default_role": "org_admin",
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [
            {"id": FIXTURE_SCHEMA, "description": "pgwire conformance fixtures"},
            {"id": "tck_empty", "description": "No tables: the openCypher TCK's empty graph"},
        ],
        "roles": [
            {
                # The openCypher TCK's empty graph (REQ-2167, amended 2026-10-27): a role that
                # reaches no model domain, so a session's graph is its own alone.
                "id": "tck_empty",
                "description": "Reaches no model domain: the openCypher TCK's empty graph",
                "capabilities": ["query_development", "full_results", "command_execution"],
                # A domain of its own, which holds no table.
                "domain_access": ["tck_empty"],
            }
        ],
        "sources": [
            {
                "id": "conformance-pg",
                "type": "postgresql",
                "host": "${env:CONFORMANCE_PG_HOST}",
                "port": pg_port,
                "database": "${env:CONFORMANCE_PG_DATABASE}",
                "username": "${env:CONFORMANCE_PG_USER}",
                "password": "${env:CONFORMANCE_PG_PASSWORD}",
                **hints,
            }
        ],
        "tables": [
            {
                "source_id": "conformance-pg",
                "schema": FIXTURE_SCHEMA,
                "table": FIXTURE_TABLE,
                "alias": FIXTURE_TABLE,
                "domain_id": FIXTURE_SCHEMA,
                "columns": [
                    {
                        "name": name,
                        # A column is registered with its type (REQ-1426), as registration
                        # types a PostgreSQL source's column.
                        **typing,
                        "visible_to": ["org_admin"],
                    }
                    for name, _typ, typing in registered
                ],
            },
            {
                # The table lastval's probe inserts into (function_probe.BEFORE): its id is
                # generated, its note org_admin writes.
                "source_id": "conformance-pg",
                "schema": function_probe.PROBE_IDENTITY_SCHEMA,
                "table": function_probe.PROBE_IDENTITY_TABLE,
                "alias": function_probe.PROBE_IDENTITY_TABLE,
                "domain_id": FIXTURE_SCHEMA,
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": ["org_admin"],
                    },
                    {"name": "note", "data_type": "varchar", "visible_to": ["org_admin"]},
                ],
                "write_grants": [{"role": "org_admin", "operation": "insert", "columns": ["note"]}],
            },
        ],
    }


_ACCESS_FIELDS = {"domains", "roles", "assignments"}
#: Fields a job may add beside them: the SPARQL job's glossary terms, the predicates of its datasets.
_ACCESS_OPTIONAL = {"glossary_terms"}


def _access(path: Path) -> dict:
    import yaml

    access = yaml.safe_load(path.read_text())
    if set(access) - _ACCESS_OPTIONAL != _ACCESS_FIELDS:
        raise SystemExit(
            f"{path}: has {sorted(access)}, where a job's access is {sorted(_ACCESS_FIELDS)}"
        )
    return access


def job_assignments(extra_access: Path, users: list[str]) -> dict[str, list[dict]]:
    """The role assignments of a job's extra access, by user (``{username: [{role_id,
    domain_id}]}``), each given to its user once the user is created (POST
    /admin/users/{id}/assignments). An assignment naming a user the job does not create is refused
    by name: no one would hold it."""
    assignments = _access(extra_access)["assignments"]
    strangers = sorted(set(assignments) - set(users))
    if strangers:
        raise SystemExit(
            f"{extra_access}: assigns roles to {strangers}, users the job does not create"
        )
    return assignments


def write_config(
    path: Path,
    pg_port: int,
    pg_dsn: str,
    extra_tables: Path | None = None,
    extra_relationships: Path | None = None,
    extra_access: Path | None = None,
) -> None:
    """The model, with a job's own fixture tables (``extra_tables``, a YAML list of model table
    entries a job seeded into the same PostgreSQL, e.g. scripts/conformance/flightsql/fixtures.py)
    registered beside ``types_fixture``, the relationships between them (``extra_relationships``,
    a YAML list of model relationship entries, e.g. scripts/conformance/bolt/fixtures.py), and the
    domains and roles its users act by (``extra_access``, a YAML mapping of ``domains``, ``roles``
    and ``assignments``, e.g. scripts/conformance/bolt/fixtures.py, and optionally ``glossary_terms``,
    e.g. scripts/conformance/sparql_w3c_fixtures.py). The assignments are not the
    model's: each user is given its own once created (job_assignments)."""
    import yaml

    config = provisa_config(pg_port, pg_dsn)
    if extra_tables is not None:
        config["tables"].extend(yaml.safe_load(extra_tables.read_text()))
    if extra_relationships is not None:
        config["relationships"] = yaml.safe_load(extra_relationships.read_text())
    if extra_access is not None:
        access = _access(extra_access)
        config["domains"].extend(access["domains"])
        config["roles"].extend(access["roles"])
        if access.get("glossary_terms"):
            config["glossary_terms"] = access["glossary_terms"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    print(f"wrote {path}")


# --- part 1 and 2: catalog shape and coverage -------------------------------------------------


def _type_names(pg: Server) -> dict[int, str]:
    return {oid: name for oid, name in pg.rows("SELECT oid::int8, typname::text FROM pg_type")}


def _pg_relations(pg: Server) -> dict[str, list[dict]]:
    rels = pg.rows(
        "SELECT n.nspname::text, c.relname::text, a.attname::text, a.attnum::int, "
        "information_schema._pg_truetypid(a.*, t.*)::int8, "
        "information_schema._pg_truetypmod(a.*, t.*)::int "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "JOIN pg_type t ON t.oid = a.atttypid "
        f"WHERE n.nspname IN ('pg_catalog', 'information_schema') AND c.relkind IN {_REL_KINDS} "
        "ORDER BY 1, 2, 4"
    )
    out: dict[str, list[dict]] = {}
    for nsp, rel, att, _num, typ, mod in rels:
        out.setdefault(f"{nsp}.{rel}", []).append({"name": att, "type_oid": typ, "typmod": mod})
    return out


def _served_only_relations(pg_rels: dict[str, list[dict]]) -> list[str]:
    """Catalog relations Provisa's pgwire catalog declares that PostgreSQL does not have."""
    from provisa.pgwire.catalog_data import _TABLE_MAP

    return sorted(f"{s}.{r}" for s, r in _TABLE_MAP if f"{s}.{r}" not in pg_rels)


def _compare_columns(expected: list[dict], got: list[dict], names: dict[int, str]) -> list[str]:
    diffs: list[str] = []
    exp_names = [c["name"] for c in expected]
    got_names = [c["name"] for c in got]
    missing = [n for n in exp_names if n not in got_names]
    extra = [n for n in got_names if n not in exp_names]
    if missing:
        diffs.append("missing columns: " + ", ".join(missing))
    if extra:
        diffs.append("extra columns: " + ", ".join(extra))
    common_exp = [n for n in exp_names if n in got_names]
    common_got = [n for n in got_names if n in exp_names]
    if common_exp != common_got:
        diffs.append("column order differs")
    by_name = {c["name"]: c for c in got}
    for col in expected:
        g = by_name.get(col["name"])
        if g is None:
            continue
        if g["type_oid"] != col["type_oid"]:
            diffs.append(
                f"{col['name']}: type {names.get(g['type_oid'], g['type_oid'])} "
                f"(oid {g['type_oid']}), PostgreSQL "
                f"{names.get(col['type_oid'], col['type_oid'])} (oid {col['type_oid']})"
            )
        elif g["typmod"] != col["typmod"]:
            diffs.append(f"{col['name']}: typmod {g['typmod']}, PostgreSQL {col['typmod']}")
    return diffs


def catalog_relations(pg: Server, provisa: Server, names: dict[int, str]) -> dict[str, Any]:
    pg_rels = _pg_relations(pg)
    matching: list[str] = []
    differing: dict[str, list[str]] = {}
    not_served: dict[str, str] = {}
    for rel, expected in pg_rels.items():
        got = provisa.run(f"SELECT * FROM {rel} LIMIT 0")
        if not got["ok"]:
            not_served[rel] = got["error"]
            continue
        diffs = _compare_columns(expected, got["fields"], names)
        if diffs:
            differing[rel] = diffs
        else:
            matching.append(rel)
    # REQ-2167 (amended 2026-10-28): each relation is a case -- passed (its columns match),
    # skipped by design (a group of by_design/pgwire.yaml names it) or failed (it differs, or is
    # not served).
    unmet = [
        {"feature": "catalog relation", "scenario": rel, "reason": "; ".join(diffs)}
        for rel, diffs in differing.items()
    ] + [
        {"feature": "catalog relation", "scenario": rel, "reason": f"not served: {error}"}
        for rel, error in not_served.items()
    ]
    failures, excluded = by_design.classify(unmet, by_design.groups("pgwire"))
    return {
        **by_design.outcomes(len(matching), excluded, failures),
        "postgres_relations": len(pg_rels),
        "served": len(matching) + len(differing),
        "matching": sorted(matching),
        "differing": dict(sorted(differing.items())),
        "not_served": dict(sorted(not_served.items())),
        "served_not_in_postgres": _served_only_relations(pg_rels),
    }


def pg_functions(pg: Server) -> list[function_probe.Function]:
    """Every overload pg_proc lists in pg_catalog (REQ-2167, PG_CATALOG FUNCTIONS ARE GAPS)."""
    rows = pg.rows(
        "SELECT p.proname::text, pg_get_function_identity_arguments(p.oid)::text, "
        "p.prokind::text, p.provariadic NOT IN (0, '\"any\"'::regtype), "
        "COALESCE(a.aggkind::text, 'n'), COALESCE(a.aggnumdirectargs::int, 0), "
        "format_type(p.prorettype, NULL), p.provolatile::text, "
        "ARRAY(SELECT format_type(t, NULL) FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY u(t, i) "
        "      ORDER BY i)::text[] "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "LEFT JOIN pg_aggregate a ON a.aggfnoid = p.oid "
        "WHERE n.nspname = 'pg_catalog' "
        "ORDER BY 1, 2"
    )
    return [
        function_probe.Function(
            name=name,
            overload=overload,
            kind=kind,
            variadic=variadic,
            aggkind=aggkind,
            direct=direct,
            rettype=rettype,
            volatility=volatility,
            argtypes=tuple(argtypes),
        )
        for name, overload, kind, variadic, aggkind, direct, rettype, volatility, argtypes in rows
    ]


def same_refusal(want: dict[str, Any], got: dict[str, Any]) -> bool:
    """Whether Provisa refused a call with the error PostgreSQL refused it with."""
    return not got["ok"] and all(want.get(k) == got.get(k) for k in ("sqlstate", "primary"))


def _engine_counts(
    failures: list[dict[str, Any]],
    matching: int,
    by_design_cases: int,
    differing: dict[str, str],
    not_served: dict[str, str],
) -> dict[str, int]:
    """One engine's functions, in the keys a floor reads (REQ-2171, RESULTS ARE BY ENGINE). The
    run compares result types: an overload that matches is ``same_type``, a refusal by name its own
    count, and ``differs`` the rest: ``differs_type`` a result type, ``differs_engine_error`` an
    error that names no refusal. ``not_compared`` is a failure PostgreSQL refused itself, here."""
    scenarios = [f["scenario"] for f in failures]
    errors = [not_served[s] for s in scenarios if s in not_served]
    refused = sum(1 for error in errors if function_probe.refused_by_name(error))
    differs_type = sum(1 for s in scenarios if s in differing)
    differs_error = len(errors) - refused
    return {
        "same_type": matching,
        "refused_by_name": refused,
        "differs": differs_type + differs_error,
        "differs_type": differs_type,
        "differs_engine_error": differs_error,
        "by_design": by_design_cases,
        "not_compared": len(scenarios) - len(errors) - differs_type,
    }


def called(server: Server, fn: function_probe.Function, sql: str) -> dict[str, Any]:
    """``sql``, the call of ``fn``, run after what it needs its session to have done
    (function_probe.BEFORE); that statement's error is the call's answer when it fails."""
    before = function_probe.BEFORE.get(fn.signature)
    if before is not None:
        done = server.run(before)
        if not done["ok"]:
            return {**done, "error": f"{before}: {done['error']}"}
    return server.run(sql)


def catalog_functions(
    pg: Server, provisa: Server, names: dict[int, str], engine: str = "duckdb"
) -> dict[str, Any]:
    """Each overload is a case: passed when it is served with PostgreSQL's result type; skipped by
    design in Internal functions when PostgreSQL itself proves it cannot call it (REQ-2167, amended
    2026-10-29, INTERNAL FUNCTIONS, by_design.FUNCTION_GROUPS); failed otherwise, which is a result
    type that differs, a function not served, or a refusal of this server's state (``refused_here``,
    no proof PostgreSQL cannot call it) that Provisa does not answer with the same error. A Provisa
    server is in that state, so that error is its answer (REQ-2171): it passes on its SQLSTATE and
    message. A call the validator refuses for reading or acting on its server (REQ-001, V007, read
    by function_probe.not_served, as the function measure reads it) is skipped by design whatever
    PostgreSQL answers, its refusal of this server's state included: it is so on every engine.
    What stays failed is taken by family."""
    declared = function_probe.families()
    fns = pg_functions(pg)
    matching: list[str] = []
    differing: dict[str, str] = {}
    not_served: dict[str, str] = {}
    not_callable: dict[str, str] = {}
    refused_here: dict[str, str] = {}
    server_functions: dict[str, str] = {}
    for fn in fns:
        sql = function_probe.call(fn)
        if sql is None:
            not_callable[fn.signature] = function_probe.NO_CALL
            continue
        want = called(pg, fn, sql)
        if not want["ok"] or not want["fields"]:
            why = f"PostgreSQL refuses the call: {want.get('error') or 'no result column'}"
            if function_probe.proves_internal(why):
                not_callable[fn.signature] = why
                continue
            got = None if want["ok"] else called(provisa, fn, sql)
            if (
                got is not None
                and not got["ok"]
                and function_probe.not_served(fn.name, got["error"])
            ):
                server_functions[fn.signature] = f"{got['error']} ({why})"
            elif got is None or not same_refusal(want, got):
                refused_here[fn.signature] = why
            else:
                matching.append(fn.signature)
            continue
        got = called(provisa, fn, sql)
        if not got["ok"]:
            refusals = (
                server_functions if function_probe.not_served(fn.name, got["error"]) else not_served
            )
            refusals[fn.signature] = got["error"]
            continue
        expected = want["fields"][0]["type_oid"]
        oid = got["fields"][0]["type_oid"] if got["fields"] else None
        if oid != expected:
            differing[fn.signature] = (
                f"returns {names.get(oid, oid)} (oid {oid}), PostgreSQL "
                f"{names.get(expected, expected)} (oid {expected})"
            )
        else:
            matching.append(fn.signature)
    reasons = {
        **differing,
        **{signature: f"not served: {error}" for signature, error in not_served.items()},
        **{signature: f"no call reaches it: {why}" for signature, why in not_callable.items()},
        **refused_here,
        **{
            signature: f"{by_design.SERVER_FUNCTION_REASON}{error}"
            for signature, error in server_functions.items()
        },
    }
    unmet = [
        {
            "feature": "catalog function",
            "scenario": fn.signature,
            "reason": reasons[fn.signature],
            "name": fn.name,
            "overload": fn.overload,
            "family": function_probe.family(fn, declared),
        }
        for fn in fns
        if fn.signature in reasons
    ]
    failures, excluded = by_design.classify(unmet, by_design.function_groups("pgwire"))
    by_family: dict[str, list[str]] = {}
    for failure in failures:
        by_family.setdefault(failure["family"], []).append(failure["scenario"])
    outcomes = by_design.outcomes(len(matching), excluded, failures)
    return {
        **outcomes,
        "engine": engine,
        "by_engine": {
            engine: _engine_counts(
                failures, len(matching), outcomes["by_design"], differing, not_served
            )
        },
        "postgres_functions": len(fns),
        "served": len(matching) + len(differing),
        "matching": len(matching),
        "differing": dict(sorted(differing.items())),
        "not_served": dict(sorted(not_served.items())),
        "not_callable": dict(sorted(not_callable.items())),
        "refused_here": dict(sorted(refused_here.items())),
        "server_functions": dict(sorted(server_functions.items())),
        "failures_by_family": {
            family: {"count": len(functions), "functions": functions}
            for family, functions in sorted(by_family.items())
        },
    }


# --- part 3: type conversions -----------------------------------------------------------------


def _compare_statement(pg: Server, provisa: Server, sql: str, names: dict[int, str]) -> dict:
    entry: dict[str, Any] = {"statement": sql}
    diffs: list[str] = []
    for fmt, label in ((0, "text"), (1, "binary")):
        want = pg.run(sql, result_format=fmt)
        got = provisa.run(sql, result_format=fmt)
        if not want["ok"]:
            entry[f"postgres_{label}_error"] = want["error"]
            continue
        if not got["ok"]:
            diffs.append(f"{label}: Provisa error: {got['error']}")
            continue
        if not got["fields"]:
            diffs.append(f"{label}: Provisa sent no RowDescription column")
            continue
        w, g = want["fields"][0], got["fields"][0]
        wv = want["row"][0] if want["row"] else None
        gv = got["row"][0] if got["row"] else None
        if fmt == 0:
            entry["postgres_type"] = names.get(w["type_oid"], w["type_oid"])
            entry["provisa_type"] = names.get(g["type_oid"], g["type_oid"])
            if g["type_oid"] != w["type_oid"]:
                diffs.append(
                    f"type oid {g['type_oid']} ({entry['provisa_type']}), PostgreSQL "
                    f"{w['type_oid']} ({entry['postgres_type']})"
                )
            if g["typmod"] != w["typmod"]:
                diffs.append(f"typmod {g['typmod']}, PostgreSQL {w['typmod']}")
            if gv != wv:
                diffs.append(f"text {_text(gv)!r}, PostgreSQL {_text(wv)!r}")
        else:
            if g["format"] != 1:
                diffs.append(f"binary requested, Provisa sent format {g['format']}")
            elif gv != wv:
                diffs.append(f"binary {_encode(gv)}, PostgreSQL {_encode(wv)}")
    entry["differences"] = diffs
    return entry


def type_conversions(pg: Server, provisa: Server, names: dict[int, str]) -> dict[str, Any]:
    for server in (pg, provisa):
        server.run("SET TimeZone TO 'UTC'")
        server.run("SET DateStyle TO 'ISO, MDY'")
        server.run("SET IntervalStyle TO 'postgres'")
        server.run("SET extra_float_digits TO 1")
    model_type = {col: typing["data_type"] for col, _, typing in registrable_columns(pg.dsn)}
    fixture = []
    for col, typ, _ in FIXTURE:
        sql = f"SELECT {col} FROM {FIXTURE_SCHEMA}.{FIXTURE_TABLE}"
        fixture.append(
            _compare_statement(pg, provisa, sql, names)
            | {"column": col, "declared": typ, "registered_as": model_type[col]}
        )
    casts = [_compare_statement(pg, provisa, f"SELECT {expr} AS v", names) for expr in CASTS]
    return conversion_outcomes(fixture, casts)


def conversion_outcomes(fixture: list[dict], casts: list[dict]) -> dict[str, Any]:
    """The statements compared, each in one outcome (REQ-2167, amended 2026-10-28): passed (no
    difference), by design (every difference one a by-design group of by_design/pgwire.yaml
    names: the statement is its case, ``type conversion::<statement>``, and its differences its
    reason), or failed."""
    rows = fixture + casts
    differing = [
        {
            "feature": "type conversion",
            "scenario": r["statement"],
            "reason": "; ".join(r["differences"]),
        }
        for r in rows
        if r["differences"]
    ]
    remaining, excluded = by_design.classify(differing, by_design.groups("pgwire"))
    failed = {f["scenario"] for f in remaining}
    for r in rows:
        r["outcome"] = (
            "passed"
            if not r["differences"]
            else "failed"
            if r["statement"] in failed
            else "by_design"
        )
    return {
        **by_design.outcomes(sum(1 for r in rows if r["outcome"] == "passed"), excluded, remaining),
        "fixture_columns": fixture,
        "casts": casts,
        "compared": len(rows),
        "matching": sum(1 for r in rows if r["outcome"] == "passed"),
        "differing": len(failed),
    }


# --- report -----------------------------------------------------------------------------------


def _md_list(items: dict[str, Any] | list[str], limit: int = 400) -> list[str]:
    lines: list[str] = []
    entries = list(items.items()) if isinstance(items, dict) else [(i, None) for i in items]
    for key, val in entries[:limit]:
        if isinstance(val, list):
            lines.append(f"- `{key}`: " + "; ".join(val).replace("|", "\\|"))
        elif val:
            lines.append(f"- `{key}`: " + str(val).splitlines()[0][:200].replace("|", "\\|"))
        else:
            lines.append(f"- `{key}`")
    if len(entries) > limit:
        lines.append(f"- ... {len(entries) - limit} more in conformance-pgwire.json")
    return lines


def _details(title: str, body: list[str]) -> list[str]:
    return ["<details><summary>" + title + "</summary>", "", *body, "", "</details>", ""]


def markdown(report: dict[str, Any]) -> str:
    rel = report["catalog_relations"]
    fn = report["catalog_functions"]
    ty = report["type_conversions"]
    engine, on_engine = next(iter(fn["by_engine"].items()))
    out = [
        f"## pgwire catalog and types (PostgreSQL {report['postgres_version']})",
        "",
        "| part | cases | passed | skipped by design | documented limit | failed | pass rate |",
        "|---|---:|---:|---:|---:|---:|---:|",
        *(
            f"| {label} | {part['total']} | {part['passed']} | {part['by_design']} "
            f"| {part['documented_limit']} | {part['failed']} | "
            + ("n/a" if part["pass_rate"] is None else f"{part['pass_rate']:.1%}")
            + " |"
            for label, part in (
                ("catalog relations", rel),
                ("type conversions", ty),
            )
        ),
        "",
        "Pass rate: passed over passed and failed. A relation failed differs from PostgreSQL's "
        "or is not served.",
        "",
        f"## Catalog functions on {engine} (PostgreSQL {report['postgres_version']})",
        "",
        "| engine | same result type | refused by name | differs: result type "
        "| differs: engine error | skipped by design | not compared |",
        "|---|---:|---:|---:|---:|---:|---:|",
        f"| {engine} | {on_engine['same_type']} | {on_engine['refused_by_name']} "
        f"| {on_engine['differs_type']} | {on_engine['differs_engine_error']} "
        f"| {on_engine['by_design']} | {on_engine['not_compared']} |",
        "",
        "This run compares result types on one engine, and its counts are that engine's. "
        "Conformance (functions) gives every overload's result on each engine.",
        "",
        f"## pgwire catalog shape (PostgreSQL {report['postgres_version']})",
        "",
        "| | PostgreSQL | served by Provisa | matching | differing |",
        "|---|---:|---:|---:|---:|",
        f"| relations | {rel['postgres_relations']} | {rel['served']} | {len(rel['matching'])} "
        f"| {len(rel['differing'])} |",
        f"| functions | {fn['postgres_functions']} | {fn['served']} | {fn['matching']} "
        f"| {len(fn['differing'])} |",
        "",
        "Functions compared: every pg_catalog overload. One PostgreSQL itself cannot call is "
        f"skipped by design ({len(fn['not_callable'])} of those).",
        "",
    ]
    out += _details(f"Relations that differ ({len(rel['differing'])})", _md_list(rel["differing"]))
    out += _details(
        f"Functions whose result type differs ({len(fn['differing'])})", _md_list(fn["differing"])
    )
    out += [f"## pgwire catalog coverage (PostgreSQL {report['postgres_version']})", ""]
    out += _details(
        f"Relations PostgreSQL has that Provisa does not serve ({len(rel['not_served'])})",
        _md_list(rel["not_served"]),
    )
    out += _details(
        f"Functions PostgreSQL has that Provisa does not serve ({len(fn['not_served'])})",
        _md_list(list(fn["not_served"]), limit=3000),
    )
    if fn["by_design_groups"]:
        out += _details(
            f"Functions skipped by design ({fn['by_design']})",
            by_design.table(fn["by_design_groups"], requirement=True),
        )
    out += _details(
        f"Functions PostgreSQL itself cannot call ({len(fn['not_callable'])})",
        _md_list(list(fn["not_callable"]), limit=3000),
    )
    out += _details(
        f"Functions this PostgreSQL refuses for its own state ({len(fn['refused_here'])})",
        _md_list(fn["refused_here"]),
    )
    out += _details(
        f"Functions refused or differing on {engine}, by family",
        [
            "| Family | Overloads |",
            "| --- | ---: |",
            *(f"| {k} | {v['count']} |" for k, v in fn["failures_by_family"].items()),
        ],
    )
    out += _details(
        "Catalog relations Provisa serves that PostgreSQL does not have "
        f"({len(rel['served_not_in_postgres'])})",
        _md_list(rel["served_not_in_postgres"]),
    )
    out += [
        f"## pgwire type conversions (PostgreSQL {report['postgres_version']})",
        "",
        f"{ty['compared']} statements compared (fixture columns and tool casts): "
        f"{ty['passed']} passed (identical in type OID, typmod, text and binary encoding); "
        f"{ty['by_design']} skipped by design; {ty['failed']} failed.",
        "",
    ]
    if ty["by_design_groups"]:
        out += _details(
            f"Conversions skipped by design ({ty['by_design']})",
            by_design.table(ty["by_design_groups"], requirement=True),
        )
    out += [
        "| statement | PostgreSQL type | Provisa type | differences |",
        "|---|---|---|---|",
    ]
    for row in ty["fixture_columns"] + ty["casts"]:
        if row["outcome"] != "failed":
            continue
        diffs = "; ".join(row["differences"]).replace("|", "\\|").replace("\n", " ")[:600]
        out.append(
            f"| `{row['statement']}` | {row.get('postgres_type', '')} "
            f"| {row.get('provisa_type', '')} | {diffs} |"
        )
    out.append("")
    return "\n".join(out)


def probe(
    pg_dsn: str, provisa_dsn: str, out_json: Path, out_md: Path, engine: str = "duckdb"
) -> None:
    pg = Server(pg_dsn)
    provisa = Server(provisa_dsn)
    names = _type_names(pg)
    started = time.monotonic()
    report: dict[str, Any] = {
        "postgres_version": pg.rows("SHOW server_version")[0][0],
        "catalog_relations": catalog_relations(pg, provisa, names),
        "catalog_functions": catalog_functions(pg, provisa, names, engine),
        "type_conversions": type_conversions(pg, provisa, names),
    }
    report["seconds"] = round(time.monotonic() - started, 1)
    out_json.write_text(json.dumps(report, indent=2, default=str) + "\n")
    out_md.write_text(markdown(report) + "\n")
    print(markdown(report))


#: The parts of the pgwire run, each a set of cases with its own four counts.
PARTS = ("pgspec", "catalog_relations", "catalog_functions", "type_conversions")


FUNCTIONS = "catalog_functions"


def _totals(parts: list[dict[str, Any]]) -> dict[str, Any]:
    groups = [g for part in parts for g in part["by_design_groups"]]
    failures = [f for part in parts for f in part["failures"]]
    return by_design.outcomes(sum(part["passed"] for part in parts), groups, failures)


def combined(pgspec: dict, catalog: dict | None) -> dict[str, Any]:
    """The pgwire run's artifact: pgspec's summary and the catalog and type comparison's parts,
    and their four counts summed at the top, in the shape every conformance report has (REQ-2167,
    amended 2026-11-23). ``catalog`` is None when the comparison did not complete: its parts are
    null and counted nowhere."""
    doc: dict[str, Any] = {
        "surface": "pgwire",
        "pgspec": pgspec,
        **{part: (catalog or {}).get(part) for part in PARTS[1:]},
        "postgres_version": (catalog or {}).get("postgres_version"),
    }
    parts = [doc[part] for part in PARTS if doc[part] is not None]
    keys = ("total", "passed", "by_design", "documented_limit", "failed", "ran", "pass_rate")
    totals = _totals(parts)
    others = _totals([doc[part] for part in PARTS if part != FUNCTIONS and doc[part] is not None])
    functions = doc[FUNCTIONS] or {}
    # The groups and failures stay in their parts; the top gives the counts. Functions have no
    # overall count (REQ-2171, RESULTS ARE BY ENGINE): ``outside_functions`` is the run without
    # them, what the page reports, and ``functions_by_engine`` is theirs. The top's own seven keys
    # still sum every part because the landing floor reads ``failed``: they go when it moves.
    return {
        "surface": "pgwire",
        **{k: totals[k] for k in keys},
        "outside_functions": {k: others[k] for k in keys},
        "functions_by_engine": functions.get("by_engine", {}),
        **{k: v for k, v in doc.items() if k != "surface"},
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("seed")
    s.add_argument("--pg", required=True)
    c = sub.add_parser("config")
    c.add_argument("--out", required=True, type=Path)
    c.add_argument("--pg-port", required=True, type=int)
    c.add_argument("--pg", required=True, help="the job's PostgreSQL: unsized numerics' scale")
    c.add_argument("--extra-tables", type=Path, help="a job's own seeded fixture tables (YAML)")
    c.add_argument("--extra-relationships", type=Path, help="the relationships between them (YAML)")
    c.add_argument(
        "--extra-access", type=Path, help="a job's domains, roles and assignments (YAML)"
    )
    a = sub.add_parser("assignments", help="a job user's assignments, one JSON body per line")
    a.add_argument("--extra-access", required=True, type=Path)
    a.add_argument("--user", required=True, help="the job user, the one user the job creates")
    p = sub.add_parser("probe")
    p.add_argument("--pg", required=True)
    p.add_argument("--provisa", required=True)
    p.add_argument("--out-json", required=True, type=Path)
    p.add_argument("--out-md", required=True, type=Path)
    p.add_argument("--engine", default="duckdb", help="the engine the instance serves")
    m = sub.add_parser("combine")
    m.add_argument("--pgspec", required=True, type=Path)
    m.add_argument("--catalog", type=Path, help="the probe's JSON; absent if it did not complete")
    m.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv[1:])
    if args.command == "seed":
        seed(args.pg)
    elif args.command == "config":
        write_config(
            args.out,
            args.pg_port,
            args.pg,
            args.extra_tables,
            args.extra_relationships,
            args.extra_access,
        )
    elif args.command == "assignments":
        for assignment in job_assignments(args.extra_access, [args.user]).get(args.user, []):
            print(json.dumps(assignment))
    elif args.command == "combine":
        catalog = (
            json.loads(args.catalog.read_text()) if args.catalog and args.catalog.exists() else None
        )
        doc = combined(json.loads(args.pgspec.read_text()), catalog)
        args.out.write_text(json.dumps(doc, indent=2, default=str) + "\n")
        print(f"pgwire: {by_design.counts_line(doc['outside_functions'])}")
    else:
        probe(args.pg, args.provisa, args.out_json, args.out_md, args.engine)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
