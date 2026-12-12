# Copyright (c) 2026 Kenneth Stott
# Canary: b27c94e1-3d58-4a0f-9c61-7e42d8f5a930
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric with no declared size is served as a double (REQ-1961), so a copy of it may stand in
for the direct read only where both serve the same double (REQ-2171, REQ-826): the direct read on
PostgreSQL against the replica in the DuckDB store and against a hot table's inlined rows."""

# Requirements: REQ-2171, REQ-826, REQ-1961

from __future__ import annotations

from decimal import Decimal

import duckdb
import pytest

from provisa.cache.values_cte import InlineRows, build_values_cte_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.models import Column, Source, SourceType, Table
from provisa.federation.data_replicator import EngineCaps, data_replicator
from provisa.federation.materialize_broker import get_broker
from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_source import CursorSource
from provisa.federation.replica_target import DuckDBStoreTarget
from provisa.federation.residency import resolve_landing_args
from provisa.transpiler.transpile import transpile
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance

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


def _governed() -> str:
    gov = GovernanceContext()
    gov.table_map = {"sales.orders": 1, "orders": 1}
    gov.all_columns = {1: [("id", "integer"), ("ratio", "numeric")]}
    return apply_governance("SELECT ratio FROM sales.orders ORDER BY id", gov)


def _direct(pg, rows: list[dict]) -> list[tuple]:
    answer = pg.answer(_governed(), {"sales.orders": rows})
    assert answer == [(float(r["ratio"]),) for r in rows]
    return answer


def _landing_columns() -> list[tuple[str, str]]:
    columns = [
        Column(name="id", data_type="integer", visible_to=["*"]),
        Column(name="ratio", data_type="numeric", visible_to=["*"]),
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

    async def copy(self, prior_hash):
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
