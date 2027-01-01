# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0f6a1c-8d2b-4c57-9b0e-5a7d2f41c9e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2100, REQ-2267: a client's catalog statement reads LIKE as PostgreSQL does, a backslash its
escape character.

A JDBC client looks a table up by a LIKE pattern with ``_`` and ``%`` escaped by a backslash
(``DatabaseMetaData.getSearchStringEscape``): Trino's postgresql connector, attaching a code
source's pgwire sidecar or host, asks ``c.relname LIKE 'get\\_inventory'``. DuckDB's LIKE has no
escape character unless one is written, so the catalog listed no table whose name holds an
underscore, and Trino refused every one of them as not existing (the default demo's
``petstore-api`` ``get_inventory``, release 517's clean-install smoke check)."""

# Requirements: REQ-2100, REQ-2267
from __future__ import annotations

import importlib
from pathlib import Path

import duckdb
import pytest

from provisa.codehost import front

pytestmark = pytest.mark.unit

_NAMES = {
    "get_inventory": {
        "columns": [{"name": "status", "type": "text"}, {"name": "count", "type": "bigint"}],
        "parameters": [],
        "relation": None,
    },
    "getxinventory": {
        "columns": [{"name": "status", "type": "text"}],
        "parameters": [],
        "relation": None,
    },
}

#: pgjdbc's DatabaseMetaData.getTables, as Trino's postgresql connector calls it for one table.
_GET_TABLES = (
    "SELECT NULL AS TABLE_CAT, n.nspname AS TABLE_SCHEM, c.relname AS TABLE_NAME "
    "FROM pg_catalog.pg_namespace n, pg_catalog.pg_class c "
    "WHERE c.relnamespace = n.oid AND n.nspname LIKE 'default' "
    "AND c.relname LIKE 'get\\_inventory' "
    "ORDER BY TABLE_SCHEM, TABLE_NAME"
)


@pytest.fixture
def pgfront(monkeypatch):
    """pgfront as a host or a sidecar loads it: its directory first on the path."""
    monkeypatch.syspath_prepend(str(Path(front.__file__).parent))
    return importlib.import_module("pgfront")


def _rows(pgfront, sql: str) -> list[tuple]:
    catalog = pgfront.Catalog(_NAMES, ("default",))
    session = pgfront.FrontSession(worker=None)
    session.use(catalog)
    result = session.execute_sql(sql)
    return [row for batch in result.reader for row in zip(*(c.to_pylist() for c in batch.columns))]


def test_a_jdbc_lookup_of_a_table_with_an_underscore_finds_it(pgfront, monkeypatch):
    # The catalog's own DuckDB, unbounded here: bounds are the host's, not this statement's.
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    # The escaped underscore matches only itself: getxinventory is not listed.
    assert _rows(pgfront, _GET_TABLES) == [(None, "default", "get_inventory")]


def test_a_written_escape_clause_is_kept(pgfront, monkeypatch):
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    sql = "SELECT relname FROM pg_catalog.pg_class WHERE relname LIKE 'get#_inventory' ESCAPE '#'"
    assert _rows(pgfront, sql) == [("get_inventory",)]
