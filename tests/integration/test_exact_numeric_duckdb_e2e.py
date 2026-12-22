# Copyright (c) 2026 Kenneth Stott
# Canary: 46d24a74-736a-47de-8471-e4532b66dea6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2167: an unsized PostgreSQL numeric is read exactly on the DuckDB route.

DuckDB's PostgreSQL reader takes an unsized numeric as a double: 12345678901234567890.123456 comes
back rounded. Registration records the column as numeric(38, s) with s read from its values, and
the DuckDB backend reads the table through postgres_query, the column cast at its source; the
value comes back as the DECIMAL(38, 6) PostgreSQL holds, exactly. Self-provisioned embedded
Postgres; no docker.
"""

from __future__ import annotations

from tests.bound_statements import Binds, duck
import tempfile
from decimal import Decimal
from types import SimpleNamespace

import pytest
import sqlglot

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

duckdb = pytest.importorskip("duckdb")
pgserver = pytest.importorskip("pixeltable_pgserver")
psycopg2 = pytest.importorskip("psycopg2")

from provisa.core.pg_error import from_engine  # noqa: E402
from provisa.core.sync_pool import SOURCE_POOL_MAX  # noqa: E402
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime  # noqa: E402
from provisa.federation.exact_numeric import WideTable, exact_numeric_reads  # noqa: E402
from provisa.transpiler.bind_style import PYFORMAT  # noqa: E402
from provisa.transpiler.transpile import written  # noqa: E402

from tests.integration.test_duckdb_postgres_sorted_pages_e2e import _libpq  # noqa: E402

_VALUE = Decimal("12345678901234567890.123456")
# The widest value numeric(20,5) holds: a double has no room for its 20 digits.
_DECLARED = Decimal("123456789012345.12345")


@pytest.fixture(scope="session")
def pg():
    server = pgserver.get_server(tempfile.mkdtemp(prefix="provisa_pg_exact_numeric_"))
    uri = server.get_uri()
    conn = psycopg2.connect(uri)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS ledger")
        cur.execute("DROP TABLE IF EXISTS ledger.entries")
        cur.execute("CREATE TABLE ledger.entries(id int PRIMARY KEY, amount numeric)")
        cur.execute("INSERT INTO ledger.entries VALUES (1, %s)", (_VALUE,))
        cur.execute("DROP TABLE IF EXISTS ledger.priced")
        cur.execute("DROP DOMAIN IF EXISTS ledger.amount_dom, ledger.price_dom")
        cur.execute("CREATE DOMAIN ledger.amount_dom AS numeric")
        cur.execute("CREATE DOMAIN ledger.price_dom AS numeric(10,2)")
        cur.execute(
            "CREATE TABLE ledger.priced(id int PRIMARY KEY, amount ledger.amount_dom, "
            "price ledger.price_dom)"
        )
        cur.execute("INSERT INTO ledger.priced VALUES (1, 0.1, 2.5), (2, 10, 12.25)")
        cur.execute("DROP TABLE IF EXISTS ledger.ratios")
        cur.execute("CREATE TABLE ledger.ratios(id int PRIMARY KEY, ratio numeric)")
        cur.execute("INSERT INTO ledger.ratios VALUES (1, 0.25), (2, 0.5), (3, NULL)")
        cur.execute("DROP TABLE IF EXISTS ledger.declared")
        cur.execute("CREATE TABLE ledger.declared(id int PRIMARY KEY, amount numeric)")
        cur.execute("INSERT INTO ledger.declared VALUES (1, %s), (2, 0.5)", (_DECLARED,))
    yield SimpleNamespace(uri=uri, conn=conn)
    conn.close()


class _Pool(Binds):
    """The PostgreSQL source: a statement reaches it written from its tree in the PostgreSQL
    driver's dialect and bind style (REQ-913)."""

    def __init__(self, conn) -> None:
        super().__init__("postgresql")
        self._conn = conn

    def has(self, _source_id) -> bool:
        return True

    async def execute(self, _source_id, statement):
        with self._conn.cursor() as cur:
            cur.execute(*statement.args(PYFORMAT))
            return SimpleNamespace(rows=cur.fetchall())


def _attached(pg, table_name: str, tmp_path):
    """The DuckDB engine with ``ledger.<table_name>`` attached, and the table's name there."""
    p = _libpq(pg.uri)
    src = SimpleNamespace(
        id="pgsrc",
        catalog="pgsrc",
        type=SimpleNamespace(value="postgresql"),
        host=p["host"],
        port=p["port"],
        database=p["database"],
        username=p["username"],
        password=None,
        schema_name="ledger",
        table_name=table_name,
        path=None,
        max_live_concurrency=None,
        pool_max=SOURCE_POOL_MAX,  # REQ-1909: every Source carries its pool_max (model default)
    )
    rt = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{tmp_path / 'store.duckdb'}")
    rt.attach_source(src)
    return rt, tuple(part.strip('"') for part in rt._phys_name(src).split("."))


async def test_an_unsized_numeric_reads_back_exactly_on_duckdb(pg, tmp_path):
    from provisa.api.admin.introspect import _sized_numeric

    # Registration: the column's scale is read from its values.
    typing = await _sized_numeric(
        _Pool(pg.conn), "pgsrc", "ledger", "entries", "amount", platform="postgresql"
    )
    assert typing.data_type == "numeric(38,6)"

    rt, (catalog, schema, table) = _attached(pg, "entries", tmp_path)
    sql = f'SELECT "e"."amount" FROM "{catalog}"."{schema}"."{table}" AS "e" WHERE "e"."id" = 1'

    # The attached scan alone: the value a double holds, not the one PostgreSQL holds.
    (scanned,) = (await rt.run(duck(sql))).rows
    assert Decimal(str(scanned[0])) != _VALUE

    wide = {
        (catalog, schema, table): WideTable(
            ("id", "amount"), {"amount": typing.data_type}, "pgsrc.ledger.entries"
        )
    }
    # The read is changed on the statement's DuckDB tree, in place (REQ-913), and written once.
    exact_sql = written(
        exact_numeric_reads(sqlglot.parse_one(sql, read="duckdb"), wide, rt.remote_table), "duckdb"
    )
    (exact,) = (await rt.run(duck(exact_sql))).rows
    assert exact[0] == _VALUE
    (exact_sync,) = rt.run_sync(duck(exact_sql)).rows
    assert exact_sync[0] == _VALUE


async def test_a_domain_over_a_numeric_is_filtered_and_totalled_as_the_numeric(pg, tmp_path):
    """REQ-826: DuckDB's PostgreSQL reader takes a domain as text, so a comparison with a number
    was refused; registered as its base type, it is cast to that at its source."""
    from provisa.api.admin.introspect import native_column_typings
    from provisa.federation.exact_numeric import wide_numeric_tables

    typings = await native_column_typings("pgsrc", "postgresql", "ledger", "priced", _Pool(pg.conn))
    assert typings is not None
    types = {name: typing.data_type for name, typing in typings}
    assert types == {"id": "integer", "amount": "numeric(38,1)", "price": "numeric(10,2)"}

    rt, (catalog, schema, table) = _attached(pg, "priced", tmp_path)
    columns = [
        {"column_name": n, "data_type": t.data_type, "native_type": t.native_type}
        for n, t in typings
    ]
    registered = {
        "source_id": "pgsrc",
        "schema_name": schema,
        "table_name": table,
        "columns": columns,
    }
    wide = wide_numeric_tables(
        SimpleNamespace(
            schema_build_cache={"tables": [registered]},
            source_types={"pgsrc": "postgresql"},
            catalog_for=lambda _source_id: catalog,
        )
    )
    sql = (
        f'SELECT count(*), sum("p"."price") FROM "{catalog}"."{schema}"."{table}" AS "p" '
        'WHERE "p"."amount" > 9 AND "p"."price" > 9'
    )
    exact_sql = written(
        exact_numeric_reads(sqlglot.parse_one(sql, read="duckdb"), wide, rt.remote_table), "duckdb"
    )
    assert (await rt.run(duck(exact_sql))).rows == [(1, Decimal("12.25"))]


async def test_a_value_with_more_decimals_than_were_measured_is_never_rounded(pg, tmp_path):
    """REQ-826, REQ-1961: a size registration measured says nothing of a value written later. One
    it does not keep is refused naming the column, where it is shown, compared or totalled;
    a row that does fit, and a statement that does not read the column, are answered."""
    from provisa.api.admin.introspect import native_column_typings
    from provisa.federation.exact_numeric import wide_numeric_tables

    typings = await native_column_typings("pgsrc", "postgresql", "ledger", "ratios", _Pool(pg.conn))
    assert typings is not None
    assert {n: t.data_type for n, t in typings} == {"id": "integer", "ratio": "numeric(38,2)"}
    rt, (catalog, schema, table) = _attached(pg, "ratios", tmp_path)
    registered = {
        "source_id": "pgsrc",
        "schema_name": schema,
        "table_name": table,
        "columns": [
            {"column_name": n, "data_type": t.data_type, "native_type": t.native_type}
            for n, t in typings
        ],
    }
    wide = wide_numeric_tables(
        SimpleNamespace(
            schema_build_cache={"tables": [registered]},
            source_types={"pgsrc": "postgresql"},
            catalog_for=lambda _source_id: catalog,
        )
    )

    async def answer(selected: str, where: str = "TRUE"):
        """The rows DuckDB answers, or the (SQLSTATE, message) it refuses with."""
        sql = f'SELECT {selected} FROM "{catalog}"."{schema}"."{table}" AS "r" WHERE {where}'
        tree = exact_numeric_reads(sqlglot.parse_one(sql, read="duckdb"), wide, rt.remote_table)
        try:
            return (await rt.run(duck(written(tree, "duckdb")))).rows
        except duckdb.Error as error:
            refused = from_engine(error)
            if refused is None:
                raise
            return refused.sqlstate, str(refused)

    shown = ('"r"."ratio"', '"r"."id" = 4')
    reads = {"shown": shown, "filtered": ('"r"."id"', '"r"."ratio" > 0.144')}
    reads["total"] = ('sum("r"."ratio")', "TRUE")
    assert await answer(*reads["total"]) == [(Decimal("0.75"),)]

    with pg.conn.cursor() as cur:
        cur.execute("INSERT INTO ledger.ratios VALUES (4, 0.1449)")
    refusal = (
        "22003",
        f"column 'ratio' of pgsrc.{schema}.{table} holds a value its registered type "
        "numeric(38,2) does not hold: register the column as numeric(p,s), s the most decimals "
        "and p - s the most digits before the point a value of it can have",
    )
    answers = {name: await answer(*read) for name, read in reads.items()}
    assert answers == dict.fromkeys(reads, refusal)
    assert await answer('"r"."ratio"', '"r"."id" <= 3') == [
        (Decimal("0.25"),),
        (Decimal("0.50"),),
        (None,),
    ]
    assert await answer("count(*)") == [(4,)]
    assert await answer("1") == [(1,)] * 4
    assert await answer('max("r"."id")') == [(4,)]

    # Trailing zeros are no more decimals: the value is one the registered type holds.
    with pg.conn.cursor() as cur:
        cur.execute("UPDATE ledger.ratios SET ratio = 0.1400 WHERE id = 4")
    assert await answer(*shown) == [(Decimal("0.14"),)]


async def test_a_size_declared_over_an_unsized_numeric_is_read_exactly(pg, tmp_path):
    """REQ-826, REQ-1961: a person who gives an unsized numeric a size of their own (numeric(20,5),
    not the measured numeric(38,5)) still has it read exactly on DuckDB, cast at its source, and a
    value the size does not hold -- too many decimals, or too many digits before the point -- is
    refused naming the column, the table and what to do, never rounded and never refused by
    PostgreSQL's own error."""
    from provisa.api.admin.introspect import native_column_typings
    from provisa.core.models import Column
    from provisa.core.repositories.table import _nested_attributes
    from provisa.federation.exact_numeric import wide_numeric_tables

    typings = dict(
        await native_column_typings("pgsrc", "postgresql", "ledger", "declared", _Pool(pg.conn))
        or []
    )
    measured = typings["amount"]
    assert (measured.data_type, measured.native_type) == ("numeric(38,5)", "numeric")
    # The person's size, saved over the stored registration as the model store saves it.
    stored = (
        measured.data_type,
        measured.array_depth,
        measured.element_type,
        measured.native_type,
        measured.native_platform,
    )
    declared = _nested_attributes(
        Column(name="amount", data_type="numeric(20,5)", visible_to=[]), "numeric(20,5)", stored
    )
    rt, (catalog, schema, table) = _attached(pg, "declared", tmp_path)
    registered = {
        "source_id": "pgsrc",
        "schema_name": schema,
        "table_name": table,
        "columns": [
            {"column_name": "id", "data_type": "integer", "native_type": None},
            {
                "column_name": "amount",
                "data_type": "numeric(20,5)",
                "native_type": declared["native_type"],
            },
        ],
    }
    wide = wide_numeric_tables(
        SimpleNamespace(
            schema_build_cache={"tables": [registered]},
            source_types={"pgsrc": "postgresql"},
            catalog_for=lambda _source_id: catalog,
        )
    )

    async def answer(selected: str, where: str = "TRUE"):
        """The rows DuckDB answers, or the (SQLSTATE, message) it refuses with."""
        sql = f'SELECT {selected} FROM "{catalog}"."{schema}"."{table}" AS "r" WHERE {where}'
        tree = exact_numeric_reads(sqlglot.parse_one(sql, read="duckdb"), wide, rt.remote_table)
        try:
            return (await rt.run(duck(written(tree, "duckdb")))).rows
        except duckdb.Error as error:
            refused = from_engine(error)
            if refused is None:
                raise
            return refused.sqlstate, str(refused)

    assert await answer('"r"."amount"', '"r"."id" = 1') == [(_DECLARED,)]
    assert await answer('sum("r"."amount")') == [(_DECLARED + Decimal("0.5"),)]

    refusal = (
        "22003",
        f"column 'amount' of pgsrc.{schema}.{table} holds a value its registered type "
        "numeric(20,5) does not hold: register the column as numeric(p,s), s the most decimals "
        "and p - s the most digits before the point a value of it can have",
    )
    with pg.conn.cursor() as cur:
        cur.execute("INSERT INTO ledger.declared VALUES (3, 0.123456)")
    assert await answer('"r"."amount"', '"r"."id" = 3') == refusal
    assert await answer('sum("r"."amount")') == refusal
    with pg.conn.cursor() as cur:
        cur.execute("UPDATE ledger.declared SET amount = 1000000000000000 WHERE id = 3")
    assert await answer('"r"."amount"', '"r"."id" = 3') == refusal
    # Rows that fit, and a statement that does not read the column, are answered.
    assert sorted(await answer('"r"."amount"', '"r"."id" <= 2')) == [
        (Decimal("0.5"),),
        (_DECLARED,),
    ]
    assert await answer("count(*)") == [(3,)]
