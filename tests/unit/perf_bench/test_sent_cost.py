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

import argparse
import random
import sys
from datetime import datetime
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_bench as nb  # noqa: E402
import nested_forms as nf  # noqa: E402
import pytest  # noqa: E402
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


_ZONES = (
    nf.ZoneKey(1, 0, 0),
    nf.ZoneKey(2, 3, 4),
    nf.ZoneKey(3, 300, 400),
    nf.ZoneKey(4, 3_000, 4_000),
    nf.ZoneKey(5, 0, 40),  # nothing began there
    nf.ZoneKey(6, 90_000, 80_000),
)


def _keys(*zones: nf.ZoneKey) -> nf.Keys:
    return nf.Keys(zones, 3_000_000, datetime(2024, 1, 1), 31, sparse=True)


@pytest.mark.parametrize(
    ("size", "sparse"), [(2, {1}), (100, {2}), (1_000, {2, 3}), (10_000, {2, 3, 4})]
)
def test_a_sparse_zone_has_fewer_trips_than_the_limit(size: int, sparse: set[int]) -> None:
    cell = nf.Cell("two_lists", size)
    keys = _keys(*_ZONES)
    drawn = [nf.alone(cell, keys, "sparse", 1, seed)[0].values for seed in range(100)]
    assert {v["zone"] for v in drawn} == sparse
    assert {v["n"] for v in drawn} == {size // 2}


def test_no_sparse_zone_stops_the_run() -> None:
    with pytest.raises(ValueError, match="fewer than 1 trips"):
        nf.alone(nf.Cell("two_lists", 2), _keys(_ZONES[1]), "sparse", 1)


def test_the_part_sent_draws_the_zone_of_the_published_runs() -> None:
    """The first zone ``random.Random("2396/two_lists_100/sparse")`` chooses, as before the draw
    was of every part: results/nested-hasura/2026-12-24-sent-sparse is drawn again as it was."""
    zones = [nf.ZoneKey(n, 3, 4) for n in range(1, 21)]
    (asked,) = nf.alone(nf.Cell("two_lists", 100), _keys(*zones), "sparse", 1)
    chosen = random.Random("2396/two_lists_100/sparse").choice([z.id for z in zones])
    assert asked.values == {"zone": chosen, "n": 50}


def test_a_sparse_zone_is_of_the_ordered_forms_and_the_parts_that_play_the_runs_cells() -> None:
    with pytest.raises(ValueError, match="zone_trips, two_lists"):
        nf.sparse_zones(nf.Cell("three_levels", 100), _keys(*_ZONES))
    asked = argparse.Namespace(
        sparse_zone=True, parts=["sent"], forms=["two_lists"], limits=None, largest=None
    )
    assert nb.draw_refusal(asked) is None
    asked.forms = None
    assert nb.draw_refusal(asked) is not None
    asked.forms, asked.parts = ["two_lists", "zone_trips"], ["sent", "lean", "plans"]
    assert "--limits of 2 or more" in str(nb.draw_refusal(asked))
    asked.limits = [1, 10]
    assert "--limits of 2 or more" in str(nb.draw_refusal(asked))
    asked.limits = [10, 50]
    assert nb.draw_refusal(asked) is None
    asked.largest = 100
    assert "one or the other" in str(nb.draw_refusal(asked))
    asked.largest, asked.parts = None, ["lean", "scaling"]
    assert "of the parts" in str(nb.draw_refusal(asked))
    asked.sparse_zone, asked.limits = False, None
    assert nb.draw_refusal(asked) is None
