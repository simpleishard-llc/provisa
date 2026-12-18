# Copyright (c) 2026 Kenneth Stott
# Canary: 9b4e2c71-6a3f-4d58-8e17-c2f05a9d3b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An MV refresh on the DuckDB engine hands its rows to the DuckDB store in the engine's own
types (REQ-1901, REQ-2194).

The store is a DuckDB file the engine computes the rows for; the hand-off is DuckDB to DuckDB.
An Arrow client's form of the read (``duckdb_arrow.client_export``) carries a ``HUGEINT`` as a
``decimal256(39, 0)``, which DuckDB cannot take back ("Unsupported Internal Arrow Type for
Decimal d:39,0,256"): the quality demo's gold view, whose ``SUM`` of an integer column is a
``HUGEINT`` on DuckDB, failed to refresh so. The lossless read keeps the ``HUGEINT`` as DuckDB's
own bytes, which the store reads back as the ``HUGEINT`` it was."""

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.federation.engine import build_engine
from provisa.federation.materialize_broker import _SyncedStore
from provisa.federation.runtime import EngineRuntime
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import _replace_plan, _write_via_broker

pytestmark = pytest.mark.unit

_SCHEMA, _TABLE = "mv_quality", "mv_view_gold"


@pytest.fixture
def engine():
    runtime = EngineRuntime(build_engine("duckdb"), SimpleNamespace())
    yield runtime
    runtime.engine.backend._store_runtime().close()


def _mv() -> MVDefinition:
    return MVDefinition(
        id="view-views.view_gold",
        source_tables=["view_silver"],
        target_catalog="mat_store",
        target_schema=_SCHEMA,
        target_table=_TABLE,
        sql="SELECT 1",
    )


def _gold_select() -> sqlglot.exp.Expr:
    # The gold view's shape: a count, a SUM of an integer column (DuckDB's HUGEINT) and a SUM of
    # a two-place decimal, by product.
    return sqlglot.parse_one(
        "SELECT product, COUNT(*) AS sales, SUM(quantity) AS items, SUM(amount) AS revenue "
        "FROM (VALUES ('coffee', 2, CAST(3.50 AS DECIMAL(18, 2))), "
        "('coffee', 3, CAST(1.25 AS DECIMAL(18, 2))), ('muffin', 1, CAST(2.00 AS DECIMAL(18, 2)))) "
        "AS s(product, quantity, amount) GROUP BY product",
        dialect="duckdb",
    )


def test_a_sum_of_integers_lands_in_the_store_as_the_engine_computed_it(engine, tmp_path):
    store = str(tmp_path / "materialize.duckdb")
    mv = _mv()
    count = _write_via_broker(
        engine,
        _SyncedStore(store),
        mv,
        _gold_select(),
        _replace_plan(mv, f"{_SCHEMA}.{_TABLE}"),
        "test refresh",
    )
    assert count == 2
    with duckdb.connect(store, read_only=True) as con:
        types = dict(
            con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ?",
                [_SCHEMA, _TABLE],
            ).fetchall()
        )
        rows = con.execute(
            f"SELECT product, sales, items, revenue FROM {_SCHEMA}.{_TABLE} ORDER BY product"
        ).fetchall()
    assert types["items"] == "HUGEINT"
    assert types["revenue"] == "DECIMAL(38,2)"
    assert [(p, s, int(i), str(r)) for p, s, i, r in rows] == [
        ("coffee", 2, 5, "4.75"),
        ("muffin", 1, 1, "2.00"),
    ]
