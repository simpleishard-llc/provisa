# Copyright (c) 2026 Kenneth Stott
# Canary: a0813a87-bc47-4052-989c-cbcd41b61948
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-826, A COPY KEEPS A DECIMAL'S SIZE: a replica column holds a decimal with the precision and
scale its registered type declares, on every engine and every way a replica is built. A size an
engine cannot hold is never rounded without saying so, and a replica built with another size is
rebuilt, not kept."""

from __future__ import annotations

from decimal import Decimal

import duckdb
import pytest
from sqlalchemy.dialects import registry
from sqlalchemy.schema import CreateTable

from provisa.core.models import Column, Source, SourceType, Table
from provisa.federation.data_replicator import EngineCaps, data_replicator
from provisa.federation.materialize_broker import get_broker
from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_source import CursorSource
from provisa.federation.replica_target import DuckDBStoreTarget
from provisa.federation.residency import resolve_landing_args

SIZES = ["numeric(20,5)", "numeric(38,18)", "numeric(10,0)"]
PLATFORMS = ["duckdb", "trino", "postgres", "snowflake", "databricks", "bigquery", "clickhouse"]


@pytest.fixture(autouse=True)
def _region(monkeypatch):
    from provisa.core import process_region

    process_region.bind_launch({}, requested=None)


def _landing_columns(data_type: str, platform: str) -> list[tuple[str, str]]:
    source = Source(
        id="pg", type=SourceType.postgresql, host="h", port=5432, database="d", username="u"
    )
    table = Table(
        source_id="pg",
        domain_id="d",
        schema_name="s",
        table_name="orders",
        columns=[Column(name="ratio", data_type=data_type, visible_to=["*"])],
    )
    return resolve_landing_args(source, table, platform=platform).columns


# -- the landed column ----------------------------------------------------------------------------


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("size", SIZES)
def test_the_landed_column_declares_the_registered_size(size, platform):
    assert _landing_columns(size, platform) == [("ratio", size)]


def test_a_decimal_with_no_size_lands_with_none():
    assert _landing_columns("numeric", "duckdb") == [("ratio", "numeric")]


@pytest.mark.parametrize("size", SIZES)
def test_the_reconcile_wants_the_columns_a_build_lands(size):
    """Convergence compares the definition the worklist gives with the one a build recorded: the
    two spell a column alike, or every replica would be rebuilt on every model build."""
    from types import SimpleNamespace

    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.replica_routing import _worklist
    from tests.unit.test_reconcile_landed import _rcol, _rtbl, _src

    registered = _rtbl("api", "orders", [_rcol("ratio", size)])
    engine = SimpleNamespace(engine=build_duckdb_engine(), name="duckdb").engine
    work = _worklist(engine, [(_src("api", "grpc_remote"), registered)])
    assert work[0][3] == _landing_columns(size, "duckdb")


# -- each store's DDL -----------------------------------------------------------------------------


def _core(dialect: str, size: str) -> str:
    from provisa.federation.materialize_exec import build_table

    table = build_table("r", "t", [("ratio", size)], dialect_name=dialect)
    return str(CreateTable(table).compile(dialect=registry.load(dialect)()))


def _duckdb(size: str) -> str:
    from provisa.federation.store_connection import _create_ddl

    return _create_ddl("c", "r", "t", [("ratio", size)])


def _postgres(size: str) -> str:
    from provisa.federation.pg_runtime import PgFederationRuntime

    return PgFederationRuntime._create_table_ddl(
        object.__new__(PgFederationRuntime), "r", "t", [("ratio", size)], []
    )


def _snowflake(size: str) -> str:
    from provisa.federation.snowflake_store import create_ddl

    return create_ddl(("d", "r", "t"), [("ratio", size)])


def _databricks(size: str) -> str:
    from provisa.federation.databricks_store import _create_ddl

    return _create_ddl("d", "r", "t", [("ratio", size)])


def _bigquery(size: str) -> str:
    from provisa.federation.bigquery_store import create_ddl

    return create_ddl(("d", "r", "t"), [("ratio", size)], None)


def _clickhouse(size: str) -> str:
    from provisa.federation.clickhouse_store import create_ddl

    return create_ddl(("r", "t"), [("ratio", size)])


def _fabric(size: str) -> str:
    from provisa.federation.replica_target_warehouse import MssqlWarehouseStoreTarget

    return MssqlWarehouseStoreTarget(
        None, schema="r", table="t", columns=[("ratio", size)], transactional=True
    )._ddl("t")


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    "ddl",
    [_duckdb, _postgres, _snowflake, _databricks, _bigquery, _clickhouse, _fabric]
    + [
        pytest.param(lambda s, d=d: _core(d, s), id=d)
        for d in ("postgresql", "mysql", "oracle", "mssql", "redshift", "singlestoredb", "hana")
    ],
)
def test_every_store_creates_the_column_at_the_declared_size(ddl, size):
    precision, scale = size.removeprefix("numeric(").removesuffix(")").split(",")
    assert f"({precision},{scale})" in ddl(size).replace(", ", ",")


# -- a round trip through the embedded DuckDB store --------------------------------------------------

TABLE = "pg__s__orders"


class _ReadsStore:
    caps = EngineCaps(False, frozenset())

    async def copy(self, prior_hash):
        raise AssertionError("this engine copies nothing")

    async def after_swap(self):
        return None


async def _replicate(path: str, size: str, values: list[Decimal]):
    columns = _landing_columns(size, "duckdb")
    schema = replica_schema("o1")

    async def batches(_batch_rows):
        yield [{"ratio": v} for v in values]

    async def progress(_rows):
        return None

    target = DuckDBStoreTarget(get_broker(path), schema=schema, table=TABLE, columns=columns)
    await data_replicator(CursorSource(batches, columns), target, _ReadsStore(), batch_rows=10).run(
        progress
    )
    with duckdb.connect(path, read_only=True) as con:
        return con.execute(f'SELECT ratio, typeof(ratio) FROM "{schema}"."{TABLE}"').fetchall()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "values"),
    [
        ("numeric(20,5)", ["0.12345", "19.99999", "-123456789012345.67891"]),
        ("numeric(38,18)", ["0.000000000000000001", "12345678901234567890.123456789012345678"]),
        ("numeric(10,0)", ["9999999999", "-1"]),
    ],
)
async def test_a_round_trip_through_duckdb_keeps_every_digit(tmp_path, size, values):
    wanted = [Decimal(v) for v in values]
    landed = await _replicate(str(tmp_path / "m.duckdb"), size, wanted)
    assert [v for v, _type in landed] == wanted
    assert {t for _v, t in landed} == {size.upper().replace("NUMERIC", "DECIMAL")}
