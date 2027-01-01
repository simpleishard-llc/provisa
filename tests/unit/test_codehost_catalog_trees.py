# Copyright (c) 2026 Kenneth Stott
# Canary: ad024a1b-29c6-4eeb-8954-53eced3c0b91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the code host's catalog and bounds statements are trees until the DuckDB API takes
their text. A client's catalog statement is parsed once, by the session, and the catalog reads
that tree; the catalog's cast rewrite reads the cast's type node, not its rendering; the DuckDB
SET and CREATE SCHEMA statements are built as nodes. What DuckDB is sent is unchanged."""

# Requirements: REQ-913, REQ-2100
from __future__ import annotations

import importlib
from pathlib import Path

import duckdb
import pytest
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from provisa.codehost import front, pgcatalog, residual
from provisa.pgcatalog_core import statements

_NAMES = {
    "orders": {
        "columns": [{"name": "id", "type": "bigint"}, {"name": "status", "type": "text"}],
        "parameters": [],
        "relation": None,
    }
}


@pytest.fixture
def pgfront(monkeypatch):
    """pgfront as a host or a sidecar loads it: its directory first on the path."""
    monkeypatch.syspath_prepend(str(Path(front.__file__).parent))
    return importlib.import_module("pgfront")


def test_a_clients_catalog_statement_is_parsed_once(pgfront, monkeypatch):
    # The catalog's own DuckDB, unbounded here: bounds are the host's, not this statement's.
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    catalog = pgfront.Catalog(_NAMES, ("public",))
    session = pgfront.FrontSession(worker=None)
    session.use(catalog)
    sql = "SELECT relname, 'orders'::regclass = oid AS same FROM pg_catalog.pg_class"
    parsed: list[str] = []
    real_parse, real_parse_into = Dialect.parse, Dialect.parse_into

    def parse(self, text, **opts):
        parsed.append(text)
        return real_parse(self, text, **opts)

    def parse_into(self, into, text, **opts):
        parsed.append(text)
        return real_parse_into(self, into, text, **opts)

    monkeypatch.setattr(Dialect, "parse", parse)
    monkeypatch.setattr(Dialect, "parse_into", parse_into)
    result = session.execute_sql(sql)
    rows = [row for batch in result.reader for row in zip(*(c.to_pylist() for c in batch.columns))]
    assert parsed.count(sql) == 1
    assert rows == [("orders", True)]


@pytest.mark.parametrize(
    "sql, sent",
    [
        ("SELECT 'orders'::regclass", "SELECT PGC_REGCLASS('orders')"),
        ("SELECT 'public.orders'::pg_catalog.regclass", "SELECT PGC_REGCLASS('public.orders')"),
        (
            "SELECT c.oid::regclass FROM pg_class c",
            "SELECT PGC_RELNAME(c.oid) FROM pgc.pg_class AS c",
        ),
        (
            "SELECT atttypid::regtype, atttypid::pg_catalog.regtype FROM pg_attribute",
            "SELECT PGC_TYPNAME(atttypid), PGC_TYPNAME(atttypid) "
            "FROM pgc.pg_attribute AS pg_attribute",
        ),
        (
            "SELECT x::oid, x::regproc, x::regnamespace, x::xid, x::tid FROM pg_type",
            "SELECT CAST(x AS BIGINT), CAST(x AS BIGINT), CAST(x AS BIGINT), CAST(x AS BIGINT), "
            "CAST(x AS BIGINT) FROM pgc.pg_type AS pg_type",
        ),
        (
            "SELECT relname::name, relname::bpchar, relname::pg_catalog.name, relname::bpchar(3) "
            "FROM pg_class",
            "SELECT CAST(relname AS TEXT), CAST(relname AS TEXT), CAST(relname AS TEXT), "
            "CAST(relname AS TEXT(3)) FROM pgc.pg_class AS pg_class",
        ),
        (
            "SELECT relname::text, relname::varchar(10), x::pg_catalog.oid FROM pg_class",
            "SELECT CAST(relname AS TEXT), CAST(relname AS TEXT(10)), CAST(x AS pg_catalog.oid) "
            "FROM pgc.pg_class AS pg_class",
        ),
        (
            'SELECT x::"regclass", x::REGTYPE, x::name[] FROM pg_class',
            "SELECT PGC_RELNAME(x), PGC_TYPNAME(x), CAST(x AS NAME[]) FROM pgc.pg_class AS pg_class",
        ),
    ],
)
def test_a_catalog_casts_rewrite_sends_duckdb_what_it_did(sql, sent):
    # Each statement's text as the catalog wrote it before its casts were read by their type node.
    assert pgcatalog.rewrite(statements.parse(sql), ("public",)).sql("duckdb") == sent


def test_the_catalogs_schemas_are_made_from_a_tree():
    db = duckdb.connect()
    pgcatalog.build(db, _NAMES, ("public",))
    listed = db.execute("SELECT schema_name FROM information_schema.schemata").fetchall()
    schemas = {name for (name,) in listed}
    assert {"pgc", "pgis"} <= schemas


def test_the_bounds_set_on_a_running_instance_are_written_as_they_were():
    assert residual._setting("memory_limit", exp.Literal.string("512MiB")) == (
        "SET memory_limit = '512MiB'"
    )
    assert residual._setting("threads", exp.Literal.number(4)) == "SET threads = 4"
    assert residual._setting("max_temp_directory_size", exp.Literal.string("2048MiB")) == (
        "SET max_temp_directory_size = '2048MiB'"
    )
    # DuckDB takes each as the setting it names.
    db = duckdb.connect()
    db.execute(residual._setting("threads", exp.Literal.number(3)))
    assert db.execute("SELECT current_setting('threads')").fetchone() == (3,)
