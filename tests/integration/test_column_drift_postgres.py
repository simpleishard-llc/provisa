# Copyright (c) 2026 Kenneth Stott
# Canary: 3796d30c-fc37-4a9d-9c82-ecebeb1ac7a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320 (EVERY COLUMN) on a real PostgreSQL source: a column of each type registered as the
source lists it has not drifted when listed again; altered at the source, it is found by name, and
no other is. Self-provisioned embedded PostgreSQL; no docker."""

# Requirements: REQ-2320

from __future__ import annotations

import tempfile
from types import SimpleNamespace

import pytest

from provisa.api import column_drift
from provisa.api.admin.introspect import native_column_typings
from provisa.api.column_drift import Drift
from provisa.core.ir_types import base_type, subtype_named
from provisa.core.listed_types import Listed
from tests.integration.test_exact_numeric_duckdb_e2e import _Pool

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

pgserver = pytest.importorskip("pixeltable_pgserver")
psycopg2 = pytest.importorskip("psycopg2")

_TYPES = {
    "id": "integer",
    "wide": "bigint",
    "small": "smallint",
    "flag": "boolean",
    "said": "text",
    "short": "varchar(20)",
    "fixed": "char(4)",
    "price": "numeric(10,2)",
    "unsized": "numeric",
    "ratio": "double precision",
    "single_f": "real",
    "day": "date",
    "at": "timestamp",
    "at_tz": "timestamptz",
    "clock": "time",
    "span": "interval",
    "uid": "uuid",
    "raw": "bytea",
    "doc": "jsonb",
    "addr": "inet",
    "cost": "money",
    "tags": "text[]",
}


@pytest.fixture
def pg():
    server = pgserver.get_server(tempfile.mkdtemp(prefix="provisa_pg_column_drift_"))
    conn = psycopg2.connect(server.get_uri())
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA shop")
        cur.execute(
            f"CREATE TABLE shop.orders ({', '.join(f'{n} {t}' for n, t in _TYPES.items())})"
        )
        cur.execute("INSERT INTO shop.orders (id, unsized) VALUES (1, 0.25)")
    yield conn
    conn.close()


async def _registered(conn) -> dict:
    """The table as registration stores what its source lists: a subtype as its base, with the
    source's own type."""
    typings = await native_column_typings("s", "postgresql", "shop", "orders", _Pool(conn))
    assert typings is not None
    return {
        "source_id": "s",
        "schema_name": "shop",
        "table_name": "orders",
        "columns": [
            {
                "column_name": name,
                **vars(typing),
                "data_type": base_type(typing.data_type),
                "subtype": subtype_named(typing.data_type),
                "listed_type": typing.native_type or typing.data_type,
            }
            for name, typing in typings
        ],
    }


def _listing(conn):
    async def listing(source_id, schema, table):
        typings = await native_column_typings(source_id, "postgresql", schema, table, _Pool(conn))
        return [
            SimpleNamespace(name=name, listed_by=None, **vars(typing))
            for name, typing in typings or []
        ]

    return listing


async def _drifts(table, listing, held=None) -> dict:
    recorded = {
        ("s", "shop", "orders", c["column_name"]): Listed(c["listed_type"])
        for c in table["columns"]
    }
    return (
        await column_drift.found([table], listing, held or {}, recorded, {"s": "postgresql"})
    ).drifts


async def test_only_an_altered_column_has_drifted(pg):
    table = await _registered(pg)
    assert [c["column_name"] for c in table["columns"]] == list(_TYPES)
    listing = _listing(pg)
    assert await _drifts(table, listing) == {}

    with pg.cursor() as cur:
        # A value of another scale: the size measured is another, the column's type is not.
        cur.execute("INSERT INTO shop.orders (id, unsized) VALUES (2, 0.12345)")
    assert await _drifts(table, listing) == {}

    with pg.cursor() as cur:
        cur.execute("ALTER TABLE shop.orders ALTER COLUMN wide TYPE text USING wide::text")
        cur.execute("ALTER TABLE shop.orders ALTER COLUMN at TYPE date")
        cur.execute("ALTER TABLE shop.orders ALTER COLUMN tags TYPE text USING tags::text")
        cur.execute("ALTER TABLE shop.orders ALTER COLUMN price TYPE numeric(12,4)")
        cur.execute("ALTER TABLE shop.orders ALTER COLUMN short TYPE varchar(40)")
    found = await _drifts(table, listing)
    assert found == {
        ("s", "shop", "orders", "wide"): Drift("bigint", "text"),
        ("s", "shop", "orders", "at"): Drift(_recorded(table, "at"), "date"),
        ("s", "shop", "orders", "tags"): Drift("text[]", "text"),
        ("s", "shop", "orders", "price"): Drift("numeric(10,2)", "numeric(12,4)"),
        ("s", "shop", "orders", "short"): Drift("character varying(20)", "character varying(40)"),
    }
    column_drift.apply([table], found)
    marked = {c["column_name"] for c in table["columns"] if "drifted_to" in c}
    assert marked == {"wide", "at", "tags", "price", "short"}

    again = await _registered(pg)  # registered again at its present types
    assert await _drifts(again, listing, found) == {}


def _recorded(table: dict, name: str) -> str:
    [column] = [c for c in table["columns"] if c["column_name"] == name]
    return column["listed_type"]
