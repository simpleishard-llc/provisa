# Copyright (c) 2026 Kenneth Stott
# Canary: 63e5ff29-2e5c-451a-af18-b30e8d26eb0f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The part ``sent`` of the nested run, where it needs no server: PostgreSQL's CPU a request
through Provisa against the same statements replayed, and the plans compared."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_bench as nb  # noqa: E402
import statements as st  # noqa: E402

_PLAN = """Nested Loop Left Join  (cost=64661.92..64668.27 rows=1 width=84) (actual time=202.734..202.751 rows=1 loops=1)
  Buffers: shared hit=76125
  ->  Sort  (cost=33986.80..34025.01 rows=15284 width=116) (actual time=104.164..104.373 rows=5000 loops=1)
        Sort Key: t1.trip_id
        Sort Method: top-N heapsort  Memory: 736kB
        ->  Bitmap Heap Scan on taxi_trips t1  (cost=170.88..32971.36 rows=15284 width=116) (actual time=12.718..88.932 rows=85692 loops=1)
              Recheck Cond: (pickup_zone_id = t0.location_id)
              Heap Blocks: exact=39211
Planning Time: 0.638 ms
Execution Time: 203.513 ms"""


def test_cpu_a_run_is_the_servers_cpu_over_the_runs() -> None:
    clock = iter([10.0, 10.5])
    runs = []
    cpu_ms, wall_ms = st.cpu_per_run(lambda: next(clock), lambda: runs.append(1), 4)
    assert len(runs) == 4
    assert cpu_ms == 125.0
    assert wall_ms >= 0


def test_a_plans_shape_leaves_out_its_times_and_counts() -> None:
    other = (
        _PLAN.replace("202.734", "90.1")
        .replace("exact=39211", "exact=1")
        .replace("Memory: 736kB", "Memory: 25kB")
        .replace("203.513", "91.0")
        .replace("rows=85692", "rows=7")
    )
    assert st.shape(other) == st.shape(_PLAN)
    assert "Bitmap Heap Scan on taxi_trips t1" in st.shape(_PLAN)
    assert "Execution Time" not in st.shape(_PLAN)


def test_a_value_bound_or_given_as_a_parameter_is_the_same_shape() -> None:
    generic = _PLAN.replace("(pickup_zone_id = t0.location_id)", "(pickup_zone_id = $3)")
    assert st.shape(generic) == st.shape(_PLAN)


def test_another_node_is_another_shape() -> None:
    index = _PLAN.replace("Bitmap Heap Scan", "Index Scan using taxi_trips_pkey")
    assert st.shape(index) != st.shape(_PLAN)


def test_execute_spells_each_value_as_a_literal() -> None:
    sql = st.execute_text("bench_0", ("5000", None, "a'b"))
    assert sql == "EXECUTE bench_0('5000', NULL, 'a''b')"
    assert st.execute_text("bench_1", ()) == "EXECUTE bench_1"


def test_the_part_sent_is_asked_for_by_name() -> None:
    assert "sent" in nb.PARTS
    assert "sent" in nb.ASKED_FOR
