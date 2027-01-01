# Copyright (c) 2026 Kenneth Stott
# Canary: b27c94e1-3d58-4a0f-9c61-7e42d8f5a930
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric with no declared size is held as a double wherever a copy of it must be made (REQ-826),
and shown as it is the copy reads as the direct read does (REQ-1961): the direct read on PostgreSQL
against the replica in the DuckDB store and against a hot table's inlined rows. What computes over
it can answer differently from a copy, so a table is not copied for being busy: each statement
answers the same busy as not busy (REQ-2171)."""

# Requirements: REQ-2171, REQ-826, REQ-1961

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import duckdb
import pytest

from provisa.api.data.materialization import _StatementHot
from provisa.cache.hot_tables import HotTableEntry
from provisa.cache.values_cte import InlineRows, build_values_cte_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.models import Column, Source, SourceType, Table
from provisa.federation.data_replicator import EngineCaps, data_replicator
from provisa.federation.engine import build_engine
from provisa.federation.materialize_broker import get_broker
from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_hot import hot_candidates
from provisa.federation.replica_source import CursorSource
from provisa.federation.replica_target import DuckDBStoreTarget
from provisa.federation.residency import resolve_landing_args
from provisa.transpiler.transpile import transpile
from tests.governed_pg import governed_database
from tests.helpers import registry_column
from tests.sql_text import apply_governance

#: What a source's numeric with no size registers as: as it is, or, from PostgreSQL, with the size
#: measured from its values, the bare type it was measured for its native type.
UNSIZED = {"data_type": "numeric", "native_type": None}
MEASURED = {"data_type": "numeric(38,1)", "native_type": "numeric"}

VALUES = {
    "one decimal": ["0.3"],
    "five decimals": ["0.12345"],
    "sixteen digits": ["1234567890123456.5"],
    "thirty digits": ["123456789012345678901234567890.5"],
    "wide and fine together": ["123456789012345678901234567890.5", "0.0000000000123"],
}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_unsized_numeric_copy")


@pytest.fixture(params=VALUES.values(), ids=VALUES.keys())
def rows(request) -> list[dict]:
    return [{"id": i, "ratio": Decimal(v)} for i, v in enumerate(request.param)]


def _governed(
    sql: str = "SELECT ratio FROM sales.orders ORDER BY id", column: dict = UNSIZED
) -> str:
    gov = GovernanceContext()
    gov.table_map = {"sales.orders": 1, "orders": 1}
    gov.all_columns = {1: [("id", "integer"), ("ratio", column["data_type"])]}
    return apply_governance(sql, gov)


def _direct(pg, rows: list[dict]) -> list[tuple]:
    answer = pg.answer(_governed(), {"sales.orders": rows})
    assert answer == [(float(r["ratio"]),) for r in rows]
    return answer


def _landing_columns(column: dict = UNSIZED) -> list[tuple[str, str]]:
    columns = [
        Column(name="id", data_type="integer", visible_to=["*"]),
        Column(name="ratio", visible_to=["*"], **column),
    ]
    source = Source(
        id="pg", type=SourceType.postgresql, host="h", port=5432, database="d", username="u"
    )
    table = Table(
        source_id="pg", domain_id="d", schema_name="sales", table_name="orders", columns=columns
    )
    return resolve_landing_args(source, table, platform="duckdb").columns


class _ReadsStore:
    caps = EngineCaps(False, frozenset())

    async def copy(self, prior_hash, *, keep_if_empty):
        raise AssertionError("this engine copies nothing")

    async def after_swap(self):
        return None


async def test_the_replica_of_an_unsized_numeric_reads_as_the_direct_read(pg, rows, tmp_path):
    path = str(tmp_path / "materialize.duckdb")
    schema, columns = replica_schema("o1"), _landing_columns()

    async def row_batches(_batch_rows):
        yield rows

    async def noop(_rows_copied):
        return None

    target = DuckDBStoreTarget(get_broker(path), schema=schema, table="orders", columns=columns)
    source = CursorSource(row_batches, columns)
    await data_replicator(source, target, _ReadsStore(), batch_rows=100).run(noop)
    with duckdb.connect(path, read_only=True) as store:
        replica = store.execute(
            f'SELECT CAST(ratio AS DOUBLE) FROM "{schema}"."orders" ORDER BY id'
        ).fetchall()
    assert replica == _direct(pg, rows)


def test_the_inlined_rows_of_an_unsized_numeric_read_as_the_direct_read(pg, rows):
    entry = InlineRows(rows, ["id", "ratio"], column_types={"id": "integer", "ratio": "numeric"})
    inlined = transpile(
        build_values_cte_sql(_governed(), "orders", entry), "duckdb", generated=True
    )
    with duckdb.connect() as engine:
        assert engine.execute(inlined).fetchall() == _direct(pg, rows)


#: The statements an independent review found to answer differently from a copy: the values held,
#: the statement, and what the source answers.
STATEMENTS = {
    "equality": (
        ["1234567890123456789"],
        "SELECT count(*) FROM sales.orders WHERE ratio = 1234567890123456788",
        [(0,)],
    ),
    "comparison": (
        ["0.30000000000000000001"],
        "SELECT count(*) FROM sales.orders WHERE ratio > 0.3",
        [(1,)],
    ),
    "expression": (["0.1"], "SELECT count(*) FROM sales.orders WHERE ratio * 3 = 0.3", [(1,)]),
    "distinct": (
        ["12345678901234567890", "12345678901234567891"],
        "SELECT count(DISTINCT ratio) FROM sales.orders",
        [(2,)],
    ),
    "round": (["1.005"], "SELECT round(ratio, 2) FROM sales.orders", [(Decimal("1.01"),)]),
    "sum": (["0.1"] * 10, "SELECT sum(ratio) FROM sales.orders", [(1.0,)]),
    "having": (
        ["0.1"] * 10,
        "SELECT count(*) FROM sales.orders HAVING sum(ratio) = 1",
        [(10,)],
    ),
    "text": (
        ["12345678901234567890.5"],
        "SELECT ratio::text FROM sales.orders",
        [("12345678901234567890.5",)],
    ),
}


#: The same, of a column whose size was measured when every value had one decimal.
MEASURED_STATEMENTS = {
    "measured comparison": (
        ["0.1", "0.14"],
        "SELECT count(*) FROM sales.orders WHERE ratio > 0.1",
        [(1,)],
    ),
    "measured sum": (
        ["0.1", "0.14"],
        "SELECT sum(ratio) FROM sales.orders",
        [(Decimal("0.24"),)],
    ),
    "measured bare": (
        ["0.1", "0.14"],
        "SELECT ratio FROM sales.orders ORDER BY id",
        [(Decimal("0.1"),), (Decimal("0.14"),)],
    ),
    "measured distinct": (
        ["0.1", "0.14"],
        "SELECT count(DISTINCT ratio) FROM sales.orders",
        [(2,)],
    ),
}
CASES = [
    pytest.param(column, *statement, id=name)
    for column, statements in ((UNSIZED, STATEMENTS), (MEASURED, MEASURED_STATEMENTS))
    for name, statement in statements.items()
]


def _hot_rows(rows: list[dict], column: dict) -> dict[str, HotTableEntry]:
    """The rows a statement over the table, held by the hot tier, is given to read in its place on
    a DuckDB engine."""
    entry = HotTableEntry(
        table_id=1,
        table_name="orders",
        catalog="pg",
        schema="sales",
        pk_column="id",
        rows=rows,
        column_names=["id", "ratio"],
        column_types={"id": "integer", "ratio": column["data_type"]},
        is_api=False,
    )
    columns = [
        {"column_name": "id", "data_type": "integer"},
        {"column_name": "ratio", **column},
    ]
    state = SimpleNamespace(
        tables=[{"id": 1, "table_name": "orders", "columns": columns}],
        federation_engine=SimpleNamespace(engine=build_engine("duckdb")),
    )
    manager = SimpleNamespace(entries_for=lambda _ids: {1: entry})
    return _StatementHot(manager, state, [1]).entries


def _may_be_promoted(column: dict) -> bool:
    """Whether the table, busy on a DuckDB engine, is one Hot promotion may replicate."""
    table = SimpleNamespace(
        id=1,
        source_id="pg",
        schema_name="sales",
        table_name="orders",
        replicate=None,
        load_protected=None,
        change_signal=None,
        cache_ttl=None,
        freshness_gate=None,  # REQ-860: its source's guarantee
        probe_type=None,
        columns=[registry_column("id", "integer"), registry_column("ratio", **column)],
        row_materialize=False,
        region=None,
    )
    source = Source(
        id="pg",
        type=SourceType.postgresql,
        host="h",
        port=5432,
        database="d",
        username="u",
        cache_ttl=60,
    )
    judged, _ = hot_candidates([table], {"pg": source}, frozenset(), build_engine("duckdb"), 100)
    return bool(judged)


@pytest.mark.parametrize(("column", "values", "sql", "answer"), CASES)
def test_a_statement_answers_the_same_with_the_table_held_hot(pg, column, values, sql, answer):
    rows = [{"id": i, "ratio": Decimal(v)} for i, v in enumerate(values)]
    quiet = pg.answer(_governed(sql, column), {"sales.orders": rows})
    assert quiet == answer
    busy = quiet
    for entry in _hot_rows(rows, column).values():
        inlined = transpile(
            build_values_cte_sql(_governed(sql, column), "orders", entry), "duckdb", generated=True
        )
        with duckdb.connect() as engine:
            busy = engine.execute(inlined).fetchall()
    assert busy == quiet


@pytest.mark.parametrize(("column", "values", "sql", "answer"), CASES)
def test_a_statement_answers_the_same_with_the_table_promoted(
    pg, column, values, sql, answer, tmp_path
):
    rows = [{"id": i, "ratio": Decimal(v)} for i, v in enumerate(values)]
    quiet = pg.answer(_governed(sql, column), {"sales.orders": rows})
    assert quiet == answer
    busy = quiet
    if _may_be_promoted(column):
        path = str(tmp_path / "materialize.duckdb")
        get_broker(path).land(
            "sales",
            "orders",
            _landing_columns(column),
            rows,
            change_signal="ttl",
            watermark_column=None,
        )
        with duckdb.connect(path, read_only=True) as store:
            busy = store.execute(
                transpile(_governed(sql, column), "duckdb", generated=True)
            ).fetchall()
    assert busy == quiet
