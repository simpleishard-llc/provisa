# Copyright (c) 2026 Kenneth Stott
# Canary: 8e3b5d1a-6c27-4f90-b4a8-2d9e7c1f05b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403 small-query fix 6: ``would_materialize_optimize`` decided per plan.

A kept statement's tables are read once for it (``nf_extractor.kept_table_names``), and the
registered tables are looked up by the ids the pipeline resolved (``materialization._TableIndex``),
never scanned on each read. Measured on a 290-table state, the bench's registered count.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import sqlglot

from provisa.api.data import materialization
from provisa.compiler import nf_extractor
from provisa.federation.replica_address import ReplicaRoutes
from tests.bound_statements import held_remote

_TABLES = 290
_TRIPS = 7
_READ = (
    'SELECT "t0"."vendor_id", "t0"."fare_amount", "t0"."tpep_pickup_datetime" '
    'FROM "postgres"."public"."trips" AS "t0" WHERE "t0"."fare_amount" > 1 LIMIT 1'
)


class _CountedTables(list):
    """The published tables, counting each scan."""

    scans = 0

    def __iter__(self):
        type(self).scans += 1
        return super().__iter__()


class _NoHot:
    def entries_for(self, table_ids):
        return {}


def _state(tables: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        tables=tables,
        hot_manager=_NoHot(),
        api_endpoints={},
        source_types={"postgres": "postgresql"},
        replica_routes=ReplicaRoutes(),
        graphql_remote_sources=held_remote({}),
        grpc_remote_sources=held_remote({}),
    )


def _rows() -> list[dict]:
    return [
        {
            "id": i,
            "source_id": "postgres",
            "schema_name": "public",
            "table_name": "trips" if i == _TRIPS else f"table_{i}",
            "columns": [],
        }
        for i in range(1, _TABLES + 1)
    ]


def _per_call_us(state, tree, *, kept: bool, n: int = 300) -> float:
    """The CPU time of a call on this thread: the suite runs a worker per CPU, so the clock on the
    wall also counts the time other processes held this one's."""
    call = materialization.would_materialize_optimize
    call(tree, state, table_ids=(_TRIPS,), kept=kept)
    start = time.thread_time()
    for _ in range(n):
        call(tree, state, table_ids=(_TRIPS,), kept=kept)
    return (time.thread_time() - start) / n * 1e6


def test_a_direct_read_of_a_kept_plan_scans_no_registered_table():
    tables = _CountedTables(_rows())
    state = _state(tables)
    tree = sqlglot.parse_one(_READ, read="postgres")
    assert (
        materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
        is False
    )
    _CountedTables.scans = 0
    for _ in range(10):
        assert (
            materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
            is False
        )
    assert _CountedTables.scans == 0


def test_a_kept_plan_names_its_tables_once(monkeypatch):
    walks = []
    real = nf_extractor.find_api_table_names
    monkeypatch.setattr(nf_extractor, "find_api_table_names", lambda t: walks.append(t) or real(t))
    state = _state(_rows())
    tree = sqlglot.parse_one(_READ, read="postgres")
    for _ in range(5):
        materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
    assert len(walks) == 1
    # A statement a stage may still change is read each time.
    other = sqlglot.parse_one(_READ, read="postgres")
    for _ in range(2):
        materialization.would_materialize_optimize(other, state, table_ids=(_TRIPS,))
    assert len(walks) == 3


def test_a_republished_table_list_is_read_at_once():
    rows = _rows()
    state = _state(rows)
    tree = sqlglot.parse_one(_READ, read="postgres")
    assert (
        materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
        is False
    )
    # The model republishes its tables (model_reload): trips now row-materialized, then an API
    # table; each list is the one the next read sees.
    state.tables = [dict(t, row_materialize=True) if t["id"] == _TRIPS else t for t in rows]
    assert (
        materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
        is False
    )
    state.tables = list(rows)
    state.api_endpoints = {
        ("postgres", "trips"): SimpleNamespace(source_id="postgres", table_name="trips")
    }
    assert (
        materialization.would_materialize_optimize(tree, state, table_ids=(_TRIPS,), kept=True)
        is True
    )


def test_would_materialize_per_call_on_290_tables():
    """Micro-benchmark: µs of CPU per call for a kept direct read on a 290-table state. Before the
    fix (every registered table scanned four times, the tree walked each call) about 53 µs here."""
    state = _state(_rows())
    tree = sqlglot.parse_one(_READ, read="postgres")
    us = min(_per_call_us(state, tree, kept=True) for _ in range(20))
    print(f"would_materialize_optimize kept read, {_TABLES} tables: {us:.1f} us/call")
    assert us < 25, f"{us:.1f} us per call"
