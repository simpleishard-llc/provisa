# Copyright (c) 2026 Kenneth Stott
# Canary: 2ec70192-9554-4fab-97cb-64648d0a5621
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every copy holds a decimal as a replica does (REQ-826, A COPY KEEPS A DECIMAL'S SIZE): the rows
a live read lands for the engine, each reader kind alike; a materialized view's own table, however
it is built; and the DuckDB store's row landing, which keeps a NaN a NaN. Where a view's copy
cannot hold a column a statement reads exactly, the view does not stand in for the statement."""

# Requirements: REQ-826, REQ-849, REQ-882, REQ-970

from __future__ import annotations

import json
import math
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import sqlglot

from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.mv.models import JoinPattern, MVDefinition, MVStatus, TableIdentity
from provisa.transpiler.bind_style import QMARK
from provisa.transpiler.router import Route
from tests.helpers import engine_plan
from tests.bound_statements import handed

_FINE = Decimal("0.12345")
_WIDE = Decimal("123456789012345.12345")  # past DuckDB's own DECIMAL(18,3)
_ROWS = [{"id": "a", "fine": _FINE, "wide": _WIDE}]
_LANDED = [("id", "text"), ("fine", "double"), ("wide", "numeric(20,5)")]


def _column(name: str, data_type: str, kind: str | None = None) -> dict:
    return {
        "column_name": name,
        "data_type": data_type,
        "embedding": False,
        "native_type": None,
        "native_filter_type": kind,
        "native_filter_required": False,
        "path": None,
    }


def _table(template: str | None = None, *parameters: dict) -> dict:
    return {
        "id": 7,
        "source_id": "src",
        "schema_name": "main",
        "table_name": "amounts",
        "query_template": template,
        "change_signal": None,
        "columns": [
            _column("id", "text"),
            _column("fine", "numeric"),
            _column("wide", "numeric(20,5)"),
            *parameters,
        ],
    }


def _state(**fields) -> SimpleNamespace:
    return SimpleNamespace(federation_engine=SimpleNamespace(dialect="duckdb"), **fields)


def _registered(**fields):
    source = SimpleNamespace(id="src", **fields)
    return patch(
        "provisa.federation.registry_view.registered_sources", AsyncMock(return_value=[source])
    )


async def _mongodb():
    from provisa.mongodb.pipeline_table import read

    template = json.dumps({"collection": "amounts", "pipeline": [{"$match": {}}]})
    with (
        _registered(database="db"),
        patch("provisa.mongodb.native_query.check", MagicMock()),
        patch("provisa.mongodb.native_query.bind", return_value=[]),
        patch("provisa.mongodb.fetch.MongoConnection.from_source", return_value=object()),
        patch("provisa.mongodb.fetch.aggregate_row_batches", return_value=iter([_ROWS])),
    ):
        return await read(_state(), _table(template), None)


async def _cosmosdb():
    from provisa.cosmosdb.table import read

    with (
        _registered(),
        patch("provisa.cosmosdb.table.plan", return_value=("amounts", "SELECT * FROM c", [], None)),
        patch("provisa.cosmosdb.fetch.CosmosConnection.from_source", return_value=object()),
        patch("provisa.cosmosdb.fetch.iter_query_batches", return_value=iter([_ROWS])),
    ):
        return await read(_state(), _table(), None)


async def _elasticsearch():
    from provisa.elasticsearch.native_table import read

    with (
        _registered(),
        patch("provisa.elasticsearch.fetch.ESConnection.from_source", return_value=object()),
        patch("provisa.elasticsearch.native_table.row_batches", return_value=iter([_ROWS])),
    ):
        return await read(_state(), _table("{}"), None)


async def _qdrant():
    from provisa.qdrant.table import read

    request = dict.fromkeys(("collection", "query", "using", "filter", "limit", "score_threshold"))
    with (
        _registered(),
        patch("provisa.qdrant.table.plan", AsyncMock(return_value=request)),
        patch("provisa.qdrant.fetch.QdrantConnection.from_source", return_value=object()),
        patch("provisa.qdrant.fetch.search", return_value=_ROWS),
    ):
        return await read(_state(), _table("{}"), None)


async def _code():
    import pyarrow as pa

    from provisa.codesource.arrow_rows import IR_KEY
    from provisa.codesource.table import read

    # A worker's decimals travel as their text, marked as numeric.
    sent = pa.schema(
        [
            pa.field("id", pa.utf8()),
            *(pa.field(n, pa.utf8(), metadata={IR_KEY: b"numeric"}) for n in ("fine", "wide")),
        ]
    )
    stream = pa.BufferOutputStream()
    with pa.ipc.new_stream(stream, sent) as writer:
        rows = [{name: str(value) for name, value in row.items()} for row in _ROWS]
        writer.write_table(pa.Table.from_pylist(rows, schema=sent))
    ipc = stream.getvalue().to_pybytes()

    export = SimpleNamespace(name="amounts", kind="table", loader=False, takes=None, relation=None)
    worker = SimpleNamespace(batches_each=lambda *_a, **_kw: iter([ipc]))
    prepared = SimpleNamespace(manifest=SimpleNamespace(exports=[export]), worker=lambda: worker)
    with (
        _registered(type=SimpleNamespace(value="python"), mapping={}),
        patch("provisa.codesource.source.prepare", AsyncMock(return_value=prepared)),
        patch("provisa.codesource.source.context_for", AsyncMock(return_value=None)),
        patch("provisa.codesource.table.export_of", return_value="amounts"),
        patch("provisa.codesource.table.call_arguments", return_value=([], [])),
        patch("provisa.codesource.table.landed_context", return_value={}),
        patch("provisa.codesource.table.row_schema", return_value=sent),
        patch("provisa.codesource.table.schema_text", return_value=""),
    ):
        return await read(_state(), _table(), None)


async def _jdbc():
    from provisa.jdbc_source.table import read

    batches = iter([[tuple(_ROWS[0].values())], []])
    stream = SimpleNamespace(
        fetch=AsyncMock(side_effect=lambda _size: next(batches)), close=AsyncMock()
    )
    driver = SimpleNamespace(bind_style=QMARK, open_stream=AsyncMock(return_value=stream))
    state = _state(
        source_pools=handed(SimpleNamespace(get={"src": driver}.get)),
        source_dialects={"src": "postgres"},
    )
    tree = sqlglot.parse_one("SELECT * FROM amounts", read="postgres")
    return await read(state, _table(), None, tree)


async def _live_only():
    from provisa.federation.live_only import Part, read

    result = SimpleNamespace(column_names=list(_ROWS[0]), rows=[tuple(_ROWS[0].values())])
    driver = SimpleNamespace(
        reason=AsyncMock(return_value=None), execute=AsyncMock(return_value=result)
    )
    tree = sqlglot.parse_one("SELECT id, fine, wide FROM amounts", read="postgres")
    return await read(
        _state(source_pools=handed(SimpleNamespace(get={"src": driver}.get))), Part(_table(), tree)
    )


_READERS = [_mongodb, _cosmosdb, _elasticsearch, _qdrant, _code, _jdbc, _live_only]


def _stored(path, columns, rows) -> list[tuple]:
    """``rows`` landed in an embedded DuckDB store and read back."""
    import duckdb

    from provisa.federation.store_connection import land_duckdb_native

    with duckdb.connect() as con:
        con.execute(f"ATTACH '{path / 'store.duckdb'}' AS mat_store")
        land_duckdb_native(
            con, catalog="mat_store", schema="mat", table="t", columns=columns, rows=rows
        )
        return con.execute("SELECT * FROM mat_store.mat.t").fetchall()


@pytest.mark.parametrize("read", _READERS, ids=lambda r: r.__name__.strip("_"))
async def test_a_live_reads_rows_land_with_every_digit(read, tmp_path):
    answer = await read()
    assert answer.columns == _LANDED
    assert _stored(tmp_path, answer.columns, answer.rows) == [("a", 0.12345, _WIDE)]


async def test_a_joins_searches_carry_their_decimal_parameter_with_every_digit(tmp_path):
    from provisa.qdrant.table import read_each

    parameter = _column("_nf_near", "numeric(20,5)", "query_arg")
    table = _table("{}", parameter)
    with (
        _registered(),
        patch("provisa.qdrant.table._query_column", return_value=(None, parameter)),
        patch("provisa.qdrant.table._given", side_effect=lambda _table, given: given),
        patch("provisa.qdrant.table._query_vectors", AsyncMock(return_value=[[1.0]])),
        patch("provisa.qdrant.table._bound_request", return_value={}),
        patch("provisa.qdrant.fetch.QdrantConnection.from_source", return_value=object()),
        patch("provisa.qdrant.fetch.search_each", return_value=[_ROWS]),
    ):
        answer = await read_each(
            _state(), table, [{"near": _WIDE}], {"near_to": ("near", "numeric(20,5)")}
        )
    assert answer.columns == [*_LANDED, ("near_to", "numeric(20,5)")]
    assert _stored(tmp_path, answer.columns, answer.rows) == [("a", 0.12345, _WIDE, _WIDE)]


# -- the DuckDB store's row landing ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["double", "float"])
def test_a_nan_lands_as_a_nan_and_a_missing_value_as_null(kind, tmp_path):
    values = [1.5, float("nan"), None, float("inf"), float("-inf")]
    rows = [{"v": v} for v in values]
    stored = [v for (v,) in _stored(tmp_path, [("v", kind)], rows)]
    assert stored[0] == 1.5 and math.isnan(stored[1]) and stored[2] is None
    assert stored[3:] == [math.inf, -math.inf]


def test_a_decimal_nan_in_a_double_column_lands_as_a_nan(tmp_path):
    [(stored,)] = _stored(tmp_path, [("v", "double")], [{"v": Decimal("NaN")}])
    assert stored is not None and math.isnan(stored)


def test_a_nan_a_decimal_column_cannot_hold_is_refused_not_stored_as_null(tmp_path):
    import duckdb

    with pytest.raises(duckdb.ConversionException):
        _stored(tmp_path, [("v", "numeric(20,5)")], [{"v": float("nan")}])


def test_a_decimal_finer_than_the_first_thousands_keeps_its_digits(tmp_path):
    """DuckDB reads a column of Decimals at the scale it finds in a sample of them."""
    rows = [{"v": Decimal("1")}] * 5003 + [{"v": _FINE}] + [{"v": Decimal("2")}] * 5000
    stored = _stored(tmp_path, [("v", "numeric(20,5)")], rows)
    assert stored[5003] == (_FINE,)


# -- a materialized view's own table ---------------------------------------------------------------


class _ShapeEngine:
    """An engine that answers a zero-row shape from DuckDB's own types."""

    dialect = "duckdb"

    def __init__(self, types: list[str]) -> None:
        self.types = types


@pytest.fixture
def built_direct(monkeypatch):
    """``_direct_columns`` of a build whose source driver reports ``reported`` and whose engine
    gives the same definition ``engine_types``."""
    from provisa.mv import governed_build, store_shape

    async def columns(
        reported: list[str] | None, engine_types: list[str], dialect: str = "duckdb"
    ) -> list[tuple[str, str]]:
        names = [f"c{i}" for i in range(len(engine_types))]
        asked: list[str] = []

        async def run(_engine, _tree, reason):
            asked.append(reason)
            return SimpleNamespace(column_names=names, column_types=engine_types)

        monkeypatch.setattr("provisa.federation.execution_auth.run_as_system", run)
        monkeypatch.setattr(
            governed_build,
            "view_shape_sql",
            AsyncMock(return_value=sqlglot.parse_one("SELECT 1", read="postgres")),
        )
        assert store_shape.output_columns  # the one typed shape both paths read
        engine = _ShapeEngine(engine_types)
        engine.dialect = dialect
        # engine.engine: output_columns reads the connected engine's dialect through it.
        engine.engine = engine  # type: ignore[attr-defined]
        view = MVDefinition(
            id="v", source_tables=[], target_catalog="mat", target_schema="mv", sql="SELECT 1"
        )
        plan = engine_plan("SELECT 1", route=Route.DIRECT, dialect="postgres")
        result = SimpleNamespace(column_names=names, column_types=reported)
        return await governed_build._direct_columns(SimpleNamespace(), view, plan, result, engine)

    return columns


async def test_a_direct_build_keeps_the_size_its_source_reports(built_direct):
    assert await built_direct(["int4", "numeric(20,5)"], ["INTEGER", "DECIMAL(20,5)"]) == [
        ("c0", "integer"),
        ("c1", "numeric(20,5)"),
    ]


async def test_a_decimal_reported_with_no_size_takes_the_engines(built_direct):
    """PostgreSQL's driver names every numeric alike: the engine, which typed the definition,
    says which holds a size; one it holds as a double is a double."""
    assert await built_direct(["numeric", "numeric"], ["DECIMAL(38,5)", "DOUBLE"]) == [
        ("c0", "numeric(38,5)"),
        ("c1", "double"),
    ]


async def test_a_source_that_reports_no_types_keeps_the_engines_sizes(built_direct):
    assert await built_direct(None, ["DECIMAL(20,5)"]) == [("c0", "numeric(20,5)")]


async def test_on_postgres_a_decimal_of_no_size_stays_one(built_direct):
    assert await built_direct(["numeric"], ["numeric"], "postgres") == [("c0", "numeric")]


async def test_a_views_store_columns_keep_the_engines_sizes(monkeypatch):
    from provisa.mv.store_shape import output_columns

    shape = SimpleNamespace(column_names=["a", "b"], column_types=["DECIMAL(20,5)", "DOUBLE"])
    monkeypatch.setattr(
        "provisa.federation.execution_auth.run_as_system", AsyncMock(return_value=shape)
    )
    engine = SimpleNamespace(dialect="duckdb", engine=SimpleNamespace(dialect="duckdb"))
    tree = sqlglot.parse_one("SELECT 1", read="postgres")
    assert await output_columns(engine, tree, reason="t") == [
        ("a", "numeric(20,5)"),
        ("b", "double"),
    ]


def test_an_arrow_decimal_names_its_size():
    import pyarrow as pa

    from provisa.federation.runtime_support import arrow_type_name

    assert arrow_type_name(pa.decimal128(20, 5)) == "DECIMAL(20,5)"


# -- a view standing in for a statement ------------------------------------------------------------

_ORDERS = '"pg"."public"."orders"'
_CUSTOMERS = '"pg"."public"."customers"'


def _read_of(*columns: str, where: str = "") -> str:
    return (
        f'SELECT {", ".join(columns)} FROM {_ORDERS} AS "o" '
        f'LEFT JOIN {_CUSTOMERS} AS "c" ON "o"."customer_id" = "c"."id"{where}'
    )


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    for i, name in enumerate(("orders", "customers")):
        ctx.tables[name] = TableMeta(
            table_id=i,
            field_name=name,
            type_name=name.title(),
            source_id="sales-pg",
            catalog_name="pg",
            schema_name="public",
            table_name=name,
            domain_id="sales",
        )
    return ctx


def _join_view() -> MVDefinition:
    return MVDefinition(
        id="orders_customers",
        source_tables=["orders", "customers"],
        inputs=[TableIdentity("sales-pg", "public", t) for t in ("orders", "customers")],
        target_catalog="mat",
        target_schema="mv",
        target_table="orders_customers",
        join_pattern=JoinPattern(
            left_table="orders",
            left_column="customer_id",
            right_table="customers",
            right_column="id",
            join_type="left",
        ),
        status=MVStatus.FRESH,
        last_refresh_at=1.0,
    )


def _rollup() -> MVDefinition:
    return MVDefinition(
        id="orders_by_region",
        source_tables=["orders"],
        target_catalog="mat",
        target_schema="mv",
        target_table="orders_by_region",
        sql=(
            'SELECT "region", COUNT(*) AS "n", SUM("amount") AS "total", '
            f'SUM("price") AS "priced", MAX("weight") AS "heaviest" FROM {_ORDERS} GROUP BY "region"'
        ),
        status=MVStatus.FRESH,
        last_refresh_at=1.0,
    )


def _model(dialect: str = "duckdb", **fields) -> SimpleNamespace:
    """The registered columns: ``amount`` a decimal of no size, ``price`` sized, ``weight`` a
    float."""
    orders = [
        _column("id", "integer"),
        _column("customer_id", "integer"),
        _column("region", "text"),
        _column("amount", "numeric"),
        _column("price", "numeric(20,5)"),
        _column("weight", "double"),
    ]
    customers = [_column("id", "integer"), _column("name", "text"), _column("rate", "numeric")]
    return SimpleNamespace(
        tables=[{"id": 0, "columns": orders}, {"id": 1, "columns": customers}],
        federation_engine=SimpleNamespace(dialect=dialect, **fields),
    )


def _hit(sql: str, view: MVDefinition, state: SimpleNamespace):
    """What the optimize stage answers ``sql`` from, with ``view`` the one fresh view."""
    from provisa.pgwire._pipeline import _view_answering

    state.mv_registry = SimpleNamespace(get_fresh=lambda: [view])
    tree = sqlglot.parse_one(sql, read="postgres")
    return _view_answering(tree, _ctx(), state, is_mutation=False)


@pytest.mark.parametrize(
    "sql",
    [
        _read_of('"o"."id"', '"o"."amount"'),
        _read_of('"o"."id"', '"c"."rate"'),
        _read_of('"o"."id"', where=' WHERE "o"."amount" > 0.1234'),
        _read_of('"o"."id"', '"o"."amount" * 2 AS "twice"'),
    ],
)
def test_a_join_view_is_not_read_for_a_column_its_copy_does_not_hold_exactly(sql):
    assert _hit(sql, _join_view(), _model()) is None
    # An engine that holds a decimal of no size exactly reads the view.
    assert _hit(sql, _join_view(), _model("postgres")) is not None


def test_a_join_view_still_answers_what_its_copy_holds_exactly():
    hit = _hit(_read_of('"o"."id"', '"o"."price"', '"c"."name"'), _join_view(), _model())
    assert hit is not None and hit.match == "full" and not hit.floats


def test_an_aggregate_view_is_judged_by_the_columns_the_statement_reads():
    def answered(total: str):
        sql = f'SELECT "region", {total} AS "x" FROM {_ORDERS} GROUP BY "region"'
        return _hit(sql, _rollup(), _model())

    assert answered('SUM("amount")') is None
    priced = answered('SUM("price")')
    assert priced is not None and not priced.floats
    heaviest = answered('MAX("weight")')
    assert heaviest is not None and heaviest.floats == {"heaviest"}


@pytest.mark.parametrize(("kind", "values"), [("DECIMAL(20,5)", (0.12345, 0.00002)),
                                              ("INTEGER", (1, 2))])  # fmt: skip
def test_an_average_read_from_a_views_totals_keeps_their_digits(kind, values):
    """A view's total and count answer an average; DuckDB holds a decimal cast with no size at
    three digits, and divides whole numbers of no cast as whole numbers."""
    import duckdb

    from provisa.transpiler.transpile import transpile_to_duckdb

    view = _rollup()
    view.sql = (
        f'SELECT "region", SUM("price") AS "priced", COUNT("price") AS "n" '
        f'FROM {_ORDERS} GROUP BY "region"'
    )
    sql = f'SELECT "region", AVG("price") AS "x" FROM {_ORDERS} GROUP BY "region"'
    hit = _hit(sql, view, _model())
    assert hit is not None
    with duckdb.connect() as con:
        for catalog, schema in (("pg", "public"), ("mat", "mv")):
            con.execute(f"ATTACH ':memory:' AS {catalog}")
            con.execute(f"CREATE SCHEMA {catalog}.{schema}")
        con.execute(f"CREATE TABLE {_ORDERS} (region VARCHAR, price {kind})")
        for value in values:
            con.execute(f"INSERT INTO {_ORDERS} VALUES ('e', {value})")
        con.execute(f"CREATE TABLE mat.mv.orders_by_region AS {view.sql}")
        read = transpile_to_duckdb(hit.tree.sql(dialect="postgres"), generated=True)
        [(_region, average)] = con.execute(read).fetchall()
    assert float(average) == pytest.approx(sum(values) / 2, abs=1e-12)


@pytest.mark.parametrize(("special", "answers"), [(0, True), (2, False)])
async def test_a_float_the_view_holds_is_judged_by_its_stored_values_once_a_refresh(
    monkeypatch, special, answers
):
    from provisa.mv.exactness import holds_special

    asked: list[str] = []

    async def run(_engine, tree, _reason):
        asked.append(tree.sql(dialect="postgres"))
        return SimpleNamespace(rows=[(special,)])

    monkeypatch.setattr("provisa.federation.execution_auth.run_as_system", run)
    view, state = _join_view(), _model()
    hit = _hit(_read_of('"o"."id"', '"o"."weight"'), view, state)
    assert hit is not None and hit.floats == {"weight"}
    assert await holds_special(hit, state) is not answers
    assert await holds_special(hit, state) is not answers
    assert len(asked) == 1 and '"orders_customers"' in asked[0]
    view.last_refresh_at = 2.0
    await holds_special(hit, state)
    assert len(asked) == 2
