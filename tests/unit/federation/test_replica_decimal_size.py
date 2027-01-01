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
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest
from sqlalchemy import Integer
from sqlalchemy.dialects import oracle, registry
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.schema import CreateTable

from provisa.core.models import Column, Source, SourceType, Table
from provisa.federation import replica_decimals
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


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_decimal_with_no_size_lands_as_a_double_but_on_postgresql(platform):
    held = "numeric" if platform == "postgres" else "double"
    assert _landing_columns("numeric", platform) == [("ratio", held)]


@pytest.mark.parametrize("size", [*SIZES, "numeric"])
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


@pytest.mark.parametrize(("platform", "held"), [("duckdb", "vector"), ("snowflake", "text")])
def test_the_reconcile_wants_the_embedding_column_a_build_lands(platform, held):
    """An embedding column lands as the store holds one, whatever its registered type: typed by
    that type alone, the worklist never gave what a build recorded, so each build was asked for
    again as soon as it landed."""
    from types import SimpleNamespace

    from provisa.federation.replica_routing import _worklist
    from provisa.federation.residency import resolve_landing_args
    from tests.unit.test_native_nested_column_readers import _col
    from tests.unit.test_reconcile_landed import _rcol, _rtbl, _src

    source = _src("api", "grpc_remote")
    registered = _rtbl("api", "docs", [{**_rcol("vec", "float[]"), "embedding": True}])
    work = _worklist(SimpleNamespace(dialect=platform), [(source, registered)])
    table = SimpleNamespace(
        source_id="api",
        schema_name="default",
        table_name="docs",
        change_signal=None,
        watermark_column=None,
        probe_type=None,
        landing_filter=None,
        live=None,
        columns=[_col("vec", "float[]")],
    )
    table.columns[0].embedding = True
    built = resolve_landing_args(source, table, platform=platform).columns
    assert work[0][3] == built == [("vec", held)]


# -- each store's DDL -----------------------------------------------------------------------------


def _core(dialect: str, size: str) -> str:
    from provisa.federation.materialize_exec import build_table

    table = build_table("r", "t", [("ratio", size)], dialect_name=dialect)
    return str(CreateTable(table).compile(dialect=_dialect(dialect)))


def _dialect(name: str):
    if name != "hana":
        return registry.load(name)()
    # The HANA dialect is in the saphana extra, which the unit environment does not carry. The
    # store's size limit goes by the dialect's name, and NUMERIC(p, s) is written as standard SQL.
    named = DefaultDialect()
    named.name = name
    return named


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

    async def copy(self, prior_hash, *, keep_if_empty):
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


# -- what is staged on the way --------------------------------------------------------------------------


def test_a_staged_decimal_has_the_size_of_the_column_it_lands_in():
    from provisa.federation.databricks_store import _rows_to_arrow
    from provisa.federation.replica_target_warehouse import (
        BigQueryStoreTarget,
        DatabricksStoreTarget,
        SnowflakeStoreTarget,
    )

    columns = [("a", "numeric(20,5)"), ("b", "numeric(38,18)"), ("c", "numeric")]
    exact = [pa.decimal128(20, 5), pa.decimal128(38, 18), pa.decimal128(38, 9)]
    names = {"schema": "r", "table": "t", "columns": columns, "pk_columns": []}

    assert SnowflakeStoreTarget(None, database="d", **names)._arrow.types == exact
    assert DatabricksStoreTarget(None, catalog="d", **names)._arrow.types == exact
    row = {"a": "0.12345", "b": "0.000000000000000001", "c": "1.5"}
    staged = _rows_to_arrow(columns, [row])
    assert staged.schema.types == exact
    assert staged.to_pylist() == [{name: Decimal(text) for name, text in row.items()}]
    # BigQuery holds more than 9 digits after the point in a BIGNUMERIC, a 256-bit decimal.
    big = BigQueryStoreTarget(
        None, project="p", dataset="r", table="t", columns=columns, pk_columns=[]
    )
    assert big._arrow.types == [pa.decimal128(20, 5), pa.decimal256(38, 18), pa.decimal128(38, 9)]


def test_a_bigquery_load_names_the_size_apart_from_the_type():
    from provisa.federation.bigquery_store import schema_field

    small, big = schema_field("a", "numeric(20,5)"), schema_field("b", "numeric(38,18)")
    assert (small.field_type, small.precision, small.scale) == ("NUMERIC", 20, 5)
    assert (big.field_type, big.precision, big.scale) == ("BIGNUMERIC", 38, 18)
    assert schema_field("c", "numeric").field_type == "NUMERIC"


# -- a size the store cannot hold -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_decimal_wider_than_the_store_keeps_its_scale_and_never_rounds(tmp_path):
    """DuckDB's decimal ends at 38 digits: numeric(50,10) keeps its 10 after the point, and a
    value with more digits than are left before it fails the build instead of changing."""
    path = str(tmp_path / "m.duckdb")
    fits = Decimal("1234567890123456789012345678.0123456789")
    assert await _replicate(path, "numeric(50,10)", [fits]) == [(fits, "DECIMAL(38,10)")]
    with pytest.raises(duckdb.Error):
        await _replicate(path, "numeric(50,10)", [Decimal("1e30")])


@pytest.mark.parametrize(
    "ddl", [_duckdb, _snowflake, _databricks, _bigquery, _fabric, lambda s: _core("mysql", s)]
)
def test_a_scale_the_store_cannot_hold_is_refused_by_name(ddl):
    from provisa.federation.replica_decimals import DecimalNotHeld

    with pytest.raises(DecimalNotHeld, match=r"numeric\(60,40\) cannot be replicated into"):
        ddl("numeric(60,40)")


@pytest.mark.parametrize("ddl", [_postgres, _clickhouse])
def test_a_store_with_room_holds_it_whole(ddl):
    assert "(60,40)" in ddl("numeric(60,40)").replace(", ", ",")


# -- a replica already standing at another size ------------------------------------------------------------


def _standing_duckdb(path: str, ddl: str) -> None:
    with duckdb.connect(path) as con:
        con.execute("CREATE SCHEMA r")
        con.execute(f"CREATE TABLE r.t ({ddl})")
        con.execute("INSERT INTO r.t VALUES (0.123)")


def _duckdb_table(path: str) -> list:
    with duckdb.connect(path, read_only=True) as con:
        return con.execute("SELECT ratio, typeof(ratio) FROM r.t").fetchall()


@pytest.mark.parametrize("ensure", ["reconcile", "ensure_row_cache_table"])
def test_a_decimal_standing_for_one_with_no_size_is_recreated_once_as_a_double(tmp_path, ensure):
    path = str(tmp_path / "m.duckdb")
    _standing_duckdb(path, '"ratio" DECIMAL(18,3)')
    broker, columns = get_broker(path), _landing_columns("numeric", "duckdb")
    getattr(broker, ensure)("r", "t", columns)
    assert _duckdb_table(path) == []
    with duckdb.connect(path) as con:
        con.execute("INSERT INTO r.t VALUES (0.12345)")
    getattr(broker, ensure)("r", "t", columns)
    assert _duckdb_table(path) == [(0.12345, "DOUBLE")]


WIDE_AND_FINE = ["123456789012345678901234567890.5", "0.0000000000123"]


def test_rows_of_a_decimal_with_no_size_landed_as_a_batch_are_the_nearest_doubles(tmp_path):
    """DuckDB reads a column of Decimals at one scale, which drops the digits of the finest."""
    path = str(tmp_path / "m.duckdb")
    columns = _landing_columns("numeric", "duckdb")
    rows = [{"ratio": Decimal(v)} for v in WIDE_AND_FINE]
    get_broker(path).land("r", "t", columns, rows, change_signal="ttl", watermark_column=None)
    assert [value for value, _kind in _duckdb_table(path)] == [float(v) for v in WIDE_AND_FINE]


def test_changes_to_a_decimal_with_no_size_are_applied_as_the_nearest_doubles(tmp_path):
    path = str(tmp_path / "m.duckdb")
    columns = _landing_columns("numeric", "duckdb")
    events = [SimpleNamespace(operation="insert", row={"ratio": Decimal(v)}) for v in WIDE_AND_FINE]
    broker = get_broker(path)
    for _again in range(2):  # the second finds each key it wrote
        broker.apply_cdc("r", "t", columns, ["ratio"], events)
    assert sorted(value for value, _kind in _duckdb_table(path)) == sorted(
        float(v) for v in WIDE_AND_FINE
    )


def test_a_driver_batch_of_decimals_is_read_as_the_nearest_doubles():
    from provisa.federation.runtime_support import cast_arrow_column

    values = [Decimal(n).scaleb(-scale) for scale in (5, 17, 25) for n in range(1, 10**17, 10**14)]
    cast = cast_arrow_column(pa.array(values, pa.decimal128(38, 25)), pa.float64(), "ratio")
    assert cast.to_pylist() == [float(v) for v in values]


@pytest.mark.parametrize("text", ["0.12345", "1234567890123456.5", "NaN"])
def test_a_double_column_takes_a_decimal_and_a_numbers_text(text):
    from provisa.core.ir_arrow import arrow_schema, rows_to_batch
    from provisa.federation.clickhouse_store import native_column

    columns = [("ratio", "double")]
    batch = rows_to_batch(
        [{"ratio": Decimal(text)}, {"ratio": text}, {"ratio": None}], columns, arrow_schema(columns)
    )
    want = [float(text), float(text), None]
    assert str(batch.column(0).to_pylist()) == str(want)
    assert str(native_column([Decimal(text), None], "double")) == str([float(text), None])


@pytest.mark.parametrize("ensure", ["reconcile", "ensure_row_cache_table"])
def test_a_rounded_duckdb_replica_is_recreated_once(tmp_path, ensure):
    path = str(tmp_path / "m.duckdb")
    _standing_duckdb(path, '"ratio" DECIMAL(18,3)')
    broker, columns = get_broker(path), [("ratio", "numeric(20,5)")]
    getattr(broker, ensure)("r", "t", columns)
    assert _duckdb_table(path) == []  # the rounded rows are gone with the column that held them
    with duckdb.connect(path) as con:
        con.execute("INSERT INTO r.t VALUES (0.12345)")
    getattr(broker, ensure)("r", "t", columns)
    assert _duckdb_table(path) == [(Decimal("0.12345"), "DECIMAL(20,5)")]


def test_a_row_cache_recreated_for_its_size_forgets_the_filters_fetched_into_it(tmp_path):
    path = str(tmp_path / "m.duckdb")
    _standing_duckdb(path, '"ratio" DECIMAL(18,3)')
    with duckdb.connect(path) as con:
        con.execute("CREATE TABLE r.t__filters (filter_hash VARCHAR)")
    broker = get_broker(path)
    broker.ensure_row_cache_table("r", "t", [("ratio", "numeric(20,5)")])
    assert broker.tables("r") == ["t"]


@pytest.mark.parametrize(
    ("kinds", "kept"),
    [
        ([("ratio", "DECIMAL(20,5)")], True),
        ([("ratio", "DECIMAL(18,3)")], False),
        ([("other", "DECIMAL(20,5)")], False),
        (None, False),
    ],
)
def test_the_listed_store_keeps_only_a_table_at_the_declared_size(kinds, kept):
    from provisa.federation.store_connection import holds_columns

    assert holds_columns(kinds, [("ratio", "numeric(20,5)")]) is kept


class _Cursor:
    """A DBAPI cursor over a store holding one table ``ratio`` at ``size``."""

    description = [("column_name",)]

    def __init__(self, size) -> None:
        self.size, self.sql, self._rows = size, [], []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if "numeric_precision" in sql.lower():
            self._rows = [("ratio", *self.size)]
        elif "column_name" in sql.lower() and "key_column_usage" not in sql:
            self._rows = [("ratio",)]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows

    def close(self):
        return None


def _snowflake_outcome(size, columns):
    from provisa.federation.snowflake_store import reconcile_snowflake_native

    return reconcile_snowflake_native(_Cursor(size), parts=("d", "r", "t"), columns=columns)


def _databricks_outcome(size, columns):
    from provisa.federation.databricks_store import reconcile_databricks_native

    return reconcile_databricks_native(
        _Cursor(size), catalog="d", schema="r", table="t", columns=columns
    )


def _fabric_outcome(size, columns):
    from types import SimpleNamespace

    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    runtime = object.__new__(MssqlWarehouseRuntime)
    runtime._conn = SimpleNamespace(cursor=lambda: _Cursor(size), commit=lambda: None)
    return runtime._reconcile("r", "t", columns)


def _bigquery_outcome(size, columns):
    from types import SimpleNamespace

    from provisa.federation.bigquery_store import reconcile_bigquery_native

    field = SimpleNamespace(
        name="ratio", field_type="NUMERIC", precision=size[0], scale=size[1] or None
    )
    client = SimpleNamespace(
        create_dataset=lambda *a, **k: None,
        get_table=lambda _name: SimpleNamespace(schema=[field]),
        query=lambda *a, **k: SimpleNamespace(result=lambda: []),
    )
    return reconcile_bigquery_native(client, parts=("d", "r", "t"), columns=columns)


def _clickhouse_outcome(size, columns):
    from types import SimpleNamespace

    from provisa.federation.clickhouse_store import reconcile_clickhouse_native

    def query(sql):
        kind = f"Nullable(Decimal({size[0]}, {size[1]}))"
        return ([("ratio", kind)] if "type" in sql else [("ratio",)]), None

    backend = SimpleNamespace(command=lambda _sql: None, query=query)
    return reconcile_clickhouse_native(backend, parts=("r", "t"), columns=columns)


@pytest.mark.parametrize(
    "outcome",
    [
        _snowflake_outcome,
        _databricks_outcome,
        _fabric_outcome,
        _bigquery_outcome,
        _clickhouse_outcome,
    ],
)
def test_a_warehouse_replica_at_another_size_is_recreated(outcome):
    assert outcome((38, 9), [("ratio", "numeric(38,18)")]) == "recreated"
    assert outcome((20, 5), [("ratio", "numeric(20,5)")]) == "kept"
    assert outcome((10, 0), [("ratio", "numeric(10,0)")]) == "kept"
    # One with no declared size is a double, so a decimal standing there is re-created.
    assert outcome((38, 9), [("ratio", "double")]) == "recreated"


@pytest.mark.parametrize(
    ("standing", "kept"), [((20, 5), True), ((18, 3), False), ((None, None), False)]
)
def test_a_postgres_replica_at_another_size_is_recreated(standing, kept):
    from provisa.federation.pg_runtime import PgFederationRuntime

    runtime = object.__new__(PgFederationRuntime)
    changed = runtime._resized(_Cursor(standing), "r", "t", [("ratio", "numeric(20,5)")])
    assert changed == ([] if kept else ["ratio"])


@pytest.mark.parametrize(
    ("kind", "declared", "changed"),
    [
        ("NUMERIC(20, 5)", "numeric(20,5)", []),
        ("NUMERIC(18, 3)", "numeric(20,5)", ["ratio"]),
        ("INTEGER", "numeric(20,5)", ["ratio"]),
        ("INTEGER", "numeric(10,0)", []),
        ("NUMERIC", "numeric", []),
        ("NUMERIC(38, 9)", "double", ["ratio"]),
        ("NUMERIC", "double", ["ratio"]),
        ("DOUBLE PRECISION", "double", []),
    ],
)
def test_a_server_store_replica_at_another_size_is_found(kind, declared, changed):
    from sqlalchemy import create_engine

    from provisa.federation.replica_decimals import reflected_resized

    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql(f"CREATE TABLE t (ratio {kind})")
        assert reflected_resized(conn, None, "t", [("ratio", declared)]) == changed


@pytest.mark.asyncio
async def test_the_store_writer_recreates_a_replica_at_another_size(tmp_path):
    from sqlalchemy import create_engine

    from provisa.federation import store_writer

    dsn = f"sqlite:///{tmp_path}/s.db"
    with create_engine(dsn).begin() as conn:
        conn.exec_driver_sql("CREATE TABLE t (ratio NUMERIC(18, 3))")
    wanted = {"schema": "", "table": "t", "columns": [("ratio", "numeric(20,5)")]}
    assert await store_writer.reconcile_table(dsn, **wanted) == "recreated"
    assert await store_writer.reconcile_table(dsn, **wanted) == "kept"


def test_a_row_cache_in_a_server_store_is_dropped_at_another_size():
    from sqlalchemy import create_engine, inspect

    from provisa.federation.query_residency import _drop_resized_cache

    columns = [("ratio", "numeric(20,5)")]
    with create_engine("sqlite://").begin() as conn:
        _drop_resized_cache(conn, "", "t", columns)  # nothing is there yet
        conn.exec_driver_sql("CREATE TABLE t (ratio NUMERIC(20, 5))")
        _drop_resized_cache(conn, "", "t", columns)
        assert inspect(conn).get_table_names() == ["t"]
        conn.exec_driver_sql("DROP TABLE t")
        conn.exec_driver_sql("CREATE TABLE t (ratio NUMERIC(18, 3))")
        conn.exec_driver_sql("CREATE TABLE t__filters (filter_hash TEXT)")
        _drop_resized_cache(conn, "", "t", columns)
        assert inspect(conn).get_table_names() == []


@pytest.mark.asyncio
async def test_trino_rebuilds_a_replica_its_reconcile_recreated(monkeypatch):
    """The rows went with the rounded table: its record must stop calling it built, or a replica
    that never expires is read empty for good."""
    from types import SimpleNamespace

    from provisa.federation.backend import TrinoBackend
    from provisa.federation.engine import build_trino_engine

    backend = TrinoBackend(build_trino_engine())
    monkeypatch.setattr(type(backend.engine), "materialize_store", lambda _self: "postgresql:///x")
    columns = [("ratio", "numeric(20,5)")]
    source = SimpleNamespace(id="pg")
    rebuilt = []

    async def _work(_engine, _state):
        return [(source, "s", t, columns, [], None) for t in ("kept", "rounded")]

    async def _reconcile(_dsn, *, table, **_kw):
        return "recreated" if table.endswith("rounded") else "kept"

    async def _rebuild(_state, key):
        rebuilt.append(key)

    async def _none_recorded(_state):
        return {}

    monkeypatch.setattr("provisa.federation.replica_routing.landing_worklist", _work)
    monkeypatch.setattr("provisa.federation.replica_routing.standing_replicas", _none_recorded)
    monkeypatch.setattr("provisa.federation.store_writer.reconcile_table", _reconcile)
    monkeypatch.setattr("provisa.federation.native_backend.rebuild_emptied", _rebuild)
    await backend.reconcile_landed_tables(SimpleNamespace(org_id="acme"))
    assert rebuilt == [("pg", "s", "rounded")]


def test_the_same_rows_under_another_definition_are_not_unchanged(monkeypatch):
    """A build whose rows match the last one's keeps the standing table: only when that table was
    built from the same definition, or the rounded column would be recorded as current."""
    from types import SimpleNamespace

    from provisa.federation import replica_builds

    monkeypatch.setattr(replica_builds, "store_identity", lambda _state: "here")
    record = SimpleNamespace(
        exists_in=lambda store: store == "here", definition_hash="sized", content_hash="rows"
    )
    assert replica_builds._prior_hash(None, record, "sized") == "rows"
    assert replica_builds._prior_hash(None, record, "another") is None
    assert replica_builds._prior_hash(None, None, "sized") is None


def test_rows_landed_one_batch_at_a_time_keep_every_digit(tmp_path):
    """A land by a change signal writes the same columns a whole build does."""
    path = str(tmp_path / "m.duckdb")
    rows = [{"ratio": Decimal("1.5")}, {"ratio": Decimal("0.12345")}]
    columns = _landing_columns("numeric(20,5)", "duckdb")
    get_broker(path).land("r", "t", columns, rows, change_signal="ttl", watermark_column=None)
    assert [value for value, _kind in _duckdb_table(path)] == [Decimal("1.5"), Decimal("0.12345")]


@pytest.mark.parametrize(
    ("reported", "changed"),
    [
        (oracle.NUMBER(20, 5), []),
        (oracle.NUMBER(18, 3), ["ratio"]),
        (Integer(), ["ratio"]),  # what Oracle reports for a decimal created with no size
    ],
)
def test_a_size_oracle_reports_is_read_as_a_decimal(monkeypatch, reported, changed):
    """Oracle's NUMBER is both a Numeric and an Integer to SQLAlchemy: one at its declared size is
    kept, never re-created at each reconcile."""
    inspector = SimpleNamespace(
        get_columns=lambda table, schema: [{"name": "ratio", "type": reported}]
    )
    monkeypatch.setattr("sqlalchemy.inspect", lambda conn: inspector)
    conn = SimpleNamespace(dialect=SimpleNamespace(name="oracle"))
    columns = [("ratio", "numeric(20,5)")]
    assert replica_decimals.reflected_resized(conn, "r", "t", columns) == changed
