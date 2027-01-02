# Copyright (c) 2026 Kenneth Stott
# Canary: 62d8f3ab-1c07-4e95-a7b4-08f9c5e2d713
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""tests/perf/bolt_kept_reads.py measures what it says: each of its clients is answered with the
rows it asks for, and what is meant to be served from kept plans is."""

# Requirements: REQ-2404

from __future__ import annotations

import struct

import pytest

from tests.perf import bolt_kept_reads as bench
from tests.unit.test_bolt_answer import postgres as postgres  # noqa: PLC0414 -- its fixture


def _framed(*messages: bytes) -> bytes:
    return b"".join(struct.pack("!H", len(m)) + m + b"\0\0" for m in messages)


def test_a_bolt_answer_ends_with_the_second_message_that_is_no_record():
    ran, record, end = b"\xb1\x70\xa0", b"\xb1\x71\x91\x01", b"\xb1\x70\xa0"
    whole = _framed(ran, record, record, end)
    assert bench.bolt_ended(whole)
    assert not any(bench.bolt_ended(whole[:n]) for n in range(len(whole)))
    # A message in two chunks is one.
    assert bench.bolt_ended(b"\0\2\xb1\x70\0\1\xa0\0\0" + _framed(end))


def test_a_pgwire_answer_ends_with_ready_for_query():
    whole = b"2\0\0\0\4" + b"D\0\0\0\6\0\0" + b"Z\0\0\0\5I"
    assert bench.pg_ended(whole)
    assert not any(bench.pg_ended(whole[:n]) for n in range(len(whole)))


def test_the_table_is_the_median_of_its_rounds():
    cell = dict.fromkeys(("per_s", "pg_ms", "half_ms", "p99_ms", "kept", "lent", "busy_cpus"), 1)
    cells = [
        {"on": "source", "way": "bolt", "connections": 8, "server_ms": ms, **cell}
        for ms in (0.5, 0.2, 0.3)
    ]
    (row,) = bench.summed(cells)
    assert (row["rounds"], row["server_ms"], row["server_ms_range"]) == (3, 0.3, [0.2, 0.5])


@pytest.mark.parametrize("on", ["source", "engine"])
def test_each_way_of_asking_is_answered(postgres, on):
    with bench.launched(postgres, on) as boot:
        cells = {way: bench.measured(boot, postgres, way, 8, 1.0) for way in bench.WAYS}
        timed = bench.measured(boot, postgres, "bolt", 8, 1.0, stages=True)
    print(cells, timed)
    assert all(cell["reads"] > 0 for cell in cells.values())
    assert cells["bolt"]["kept"] > 0.9, cells["bolt"]
    assert cells["driver"]["kept"] > 0.9, cells["driver"]
    assert cells["bolt"]["lent"] > 0.9, cells["bolt"]
    assert cells["bolt, not lent"]["kept"] > 0.9 and not cells["bolt, not lent"]["lent"]
    assert cells["bolt, by Python"]["kept"] == 0
    if on == "source":  # a pgwire plan is kept for a read of its source alone
        assert cells["pgwire, one key"]["kept"] > 0.9
    assert 0 < timed["stages_ms"]["run: the core"] < timed["stages_ms"]["run"]
