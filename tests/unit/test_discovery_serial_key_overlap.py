# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1f0a83-4c27-4e95-a8b3-1e7c5f9d2a46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-413 (amended 2026-11-30): the key value overlap measure reads a whole-number parent whose
values are unique and fill nearly all of their range as a serial key. Any column of small whole
numbers is found among a serial parent's 1..N. A low share rules a pair out, serial parent or not
(REQ-413, amended 2026-12-10, which supersedes the serial-parent cap on admission). The
measure also counts the child's distinct values beyond the parent's greatest and the child's
distinct values among its rows read, and Jev's informed re-score is shown all of it (REQ-1789)."""

# Requirements: REQ-413, REQ-1789

from __future__ import annotations

import json
from dataclasses import replace

from provisa.discovery import rescoring
from provisa.discovery.columns import UNKNOWN, ColumnFacts, TableFacts, type_groups
from provisa.discovery.context import CONTAINED_AT, KEY_SCORE, SHARED_CEILING, Scoring, hybrid
from provisa.discovery.direction import Proposal, from_answer, turned
from provisa.discovery.measure import SERIAL_DENSITY, Measurer
from provisa.discovery.proposals import BELOW_THRESHOLD
from provisa.discovery.runner import BY_MEASURE, KeyValues, Tally, judged
from tests.unit.discovery_engine_reader import EngineReader

CUTOFF = 0.2
THRESHOLD = 0.7
SCORING = Scoring(CONTAINED_AT, SHARED_CEILING)

#: An auto-incrementing id, 1..500.
SERIAL = list(range(1, 501))
#: A unique id that is not serial: 500 values spread over 1..50,000.
SPARSE = list(range(100, 50_001, 100))
#: A status code: five small whole numbers repeated over 400 rows.
CODES = [1 + i % 5 for i in range(400)]


def _col(name: str, data_type: str = "bigint") -> ColumnFacts:
    return ColumnFacts(
        name=name,
        data_type=data_type,
        description=None,
        tags=(),
        classes=(UNKNOWN,),
        sensitive=False,
        samples=(),
        is_primary_key=False,
        groups=type_groups(data_type, subtype=None, array_depth=0),
    )


def _tbl(tid: int, name: str, column: str) -> TableFacts:
    return TableFacts(
        table_id=tid,
        domain_id="sales",
        schema_name="public",
        table_name=name,
        description=None,
        tags=(),
        role=None,
        columns=(_col(column),),
    )


TABLES = {1: _tbl(1, "orders", "ref"), 2: _tbl(2, "customers", "id")}


def _band(confidence: float = 0.45) -> Proposal:
    return from_answer("semantics", (1, "ref"), (2, "id"), "many-to-one", confidence, "names")


def _measurer(child: list[int], parent: list[int]) -> Measurer:
    reader = EngineReader({("orders", "ref"): child, ("customers", "id"): parent}, "BIGINT")
    return Measurer(reader, TABLES, decided=frozenset(), bound=10_000, scoring=SCORING)


async def _judged(child: list[int], parent: list[int], confidence: float = 0.45):
    measurer = _measurer(child, parent)
    tally = Tally(total=1, threshold=THRESHOLD)
    out = await judged(
        [_band(confidence)], [], KeyValues(measurer.all, CUTOFF, only=False), None, tally
    )
    return out, tally


def _left(tally: Tally) -> list[str | None]:
    return [r.left_out for r in tally.left_out]


async def test_a_serial_parent_is_read_as_one():
    got = await _measurer(CODES, SERIAL).measured(_band())
    assert got.measure is not None
    assert got.measure.target.serial is True
    assert got.measure.source.serial is False


async def test_a_unique_parent_that_does_not_fill_its_range_is_not_serial():
    got = await _measurer(CODES, SPARSE).measured(_band())
    assert got.measure is not None and got.measure.target.distinct is True
    assert got.measure.target.serial is False


async def test_a_parent_with_gaps_is_serial_down_to_the_density_bound():
    # 1..500 with every tenth id deleted fills 0.9 of its range: still serial.
    gapped = [v for v in SERIAL if v % 10]
    assert len(gapped) / 500 >= SERIAL_DENSITY
    got = await _measurer(CODES, gapped).measured(_band())
    assert got.measure is not None and got.measure.target.serial is True
    # Every fifth deleted fills 0.8: not serial.
    thinner = [v for v in SERIAL if v % 5]
    got = await _measurer(CODES, thinner).measured(_band())
    assert got.measure is not None and got.measure.target.serial is False


async def test_a_text_parent_is_never_serial():
    tables = {
        1: replace(TABLES[1], columns=(_col("ref", "text"),)),
        2: replace(TABLES[2], columns=(_col("id", "text"),)),
    }
    reader = EngineReader(
        {("orders", "ref"): [str(v) for v in CODES], ("customers", "id"): [str(v) for v in SERIAL]}
    )
    measurer = Measurer(reader, tables, decided=frozenset(), bound=10_000, scoring=SCORING)
    got = await measurer.measured(_band())
    assert got.measure is not None and got.measure.target.serial is False
    assert got.measure.source_beyond_target is None


async def test_a_small_integer_child_of_a_serial_parent_is_kept_on_its_score_unticked():
    # REQ-413 (amended 2026-12-10; supersedes the serial-parent cap of 2026-11-30): the key match
    # enters the Score with the model's confidence, which keeps the pair under the threshold.
    out, tally = await _judged(CODES, SERIAL)
    [p] = out
    assert p.score == KEY_SCORE and p.rank == hybrid(KEY_SCORE, 0.45, None) < THRESHOLD
    [band] = tally.band
    assert (band["decided_by"], band["score"], band["admitted"]) == (BY_MEASURE, p.rank, True)


async def test_a_contained_child_of_a_non_serial_key_is_still_admitted():
    child = [SPARSE[i % 50] for i in range(400)]
    out, tally = await _judged(child, SPARSE)
    assert [p.edge for p in out] == [(1, "ref", 2, "id")]
    assert out[0].score == KEY_SCORE and tally.band[0]["score"] == hybrid(KEY_SCORE, 0.45, None)
    assert tally.band[0]["admitted"] is True


async def test_a_low_share_rules_the_pair_out_whatever_the_parent():
    # Most of the child's values are found in neither parent.
    child = list(range(1, 11)) + list(range(100_001, 100_091))
    for parent in (SERIAL, SPARSE):
        out, tally = await _judged(child, parent, confidence=0.65)
        assert out == [] and _left(tally) == [BELOW_THRESHOLD]
        assert tally.band[0]["score"] < 0.65


async def test_the_measure_counts_the_childs_values_beyond_the_parents_greatest():
    child = list(range(1, 11)) + list(range(100_001, 100_091))
    got = await _measurer(child, SERIAL).measured(_band())
    assert got.measure is not None
    assert got.measure.source_beyond_target == 90 and got.measure.target_beyond_source == 0
    back = turned(got)
    assert back.measure is not None
    assert (back.measure.source_beyond_target, back.measure.target_beyond_source) == (0, 90)


async def test_jevs_informed_evidence_carries_the_serial_parent_and_the_new_statistics():
    got = await _measurer(CODES, SERIAL).measured(_band())
    shown = rescoring.evidence([got], TABLES)
    [pair] = shown["measured_pairs"]
    assert pair["parent_serial"] is True
    assert pair["child_beyond_parent_max"] == 0
    # Five codes over 400 rows: a few codes repeated, not a key's spread.
    assert pair["child_distinct_share"] == 5 / 400
    assert pair["child_in_parent"] == 1.0
    asked = rescoring.question(0, got, TABLES)["instructions"]
    assert "parent_serial" in asked and "child_beyond_parent_max" in asked
    assert "child_distinct_share" in asked
    # Counts and shares only: no value read is shown.
    assert "100001" not in json.dumps(pair)
