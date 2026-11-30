# Copyright (c) 2026 Kenneth Stott
# Canary: 2f7b9c41-8e06-4a3d-b5c2-7d1e9a4f6b08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1789 (amended 2026-11-30): with a Jev key configured and Key value overlap chosen, after the
band pairs are measured Jev is asked once more about those pairs only, its evidence carrying each
pair's measured overlap. A band pair is admitted when that informed Jev score is at the run's
threshold or more. Without a Jev key, or when that call fails (counted), band pairs are admitted
on the measure's score. Pairs above the threshold or below the cutoff are judged as before."""

# Requirements: REQ-1789, REQ-413

from __future__ import annotations

import json
from dataclasses import replace

from provisa.discovery import rescoring
from provisa.discovery.columns import UNKNOWN, ColumnFacts, TableFacts, type_groups
from provisa.discovery.context import CONTAINED_AT, SHARED_CEILING, Scoring
from provisa.discovery.direction import Proposal, from_answer
from provisa.discovery.measure import Measure, Side
from provisa.discovery.proposals import BELOW_THRESHOLD
from provisa.discovery.runner import BY_JEV, BY_MEASURE, KeyValues, Tally, judged

CUTOFF = 0.2
THRESHOLD = 0.7
SCORING = Scoring(CONTAINED_AT, SHARED_CEILING)


def _semantic(src: str, confidence: float) -> Proposal:
    return from_answer("semantics", (1, src), (2, "id"), "many-to-one", confidence, "names match")


HIGH = _semantic("high", 0.9)
BAND = _semantic("band", 0.45)
OTHER = _semantic("other", 0.3)
LOW = _semantic("low", 0.1)


def _measure(
    contained: int, child: int, parent: int, unique: bool, *, serial: bool = False
) -> Measure:
    """A measured pair: the child's ``child`` distinct values read from four times as many rows."""
    return Measure(
        Side(child, False, False, None, child * 4, False),
        Side(parent, True, unique, None, parent, serial),
        contained,
        contained,
        10_000,
        SCORING,
        source_beyond_target=child - contained,
        target_beyond_source=0,
    )


class _Measure:
    """A fake measure: each pair gets the measure and the score ``by`` gives its source column."""

    def __init__(self, by: dict[str, tuple[Measure, float]]):
        self.by = by
        self.asked: list[list[Proposal]] = []

    async def __call__(self, found: list[Proposal]) -> list[Proposal]:
        self.asked.append(list(found))
        return [
            replace(p, measure=self.by[p.start[1]][0], score=self.by[p.start[1]][1]) for p in found
        ]


class _Jev:
    """A fake Jev: the first call scores every proposal ``first``; the informed call (proposals
    carrying a measure) scores each as ``informed`` says by its source column, or fails."""

    def __init__(self, first: float, informed: dict[str, float | None] | None):
        self.first = first
        self.informed = informed
        self.calls: list[list[Proposal]] = []

    async def __call__(self, found: list[Proposal]) -> list[float | None] | None:
        self.calls.append(list(found))
        if all(p.measure is None for p in found):
            return [self.first for _ in found]
        if self.informed is None:
            return None
        return [self.informed[p.start[1]] for p in found]


#: The band pair's values match poorly; the other's match as a key does.
MEASURES = {
    "band": (_measure(12, 40, 500, True), 0.3),
    "other": (_measure(40, 40, 500, True), 0.9),
}


async def _run(jev: _Jev | None, found=(HIGH, BAND, OTHER, LOW)):
    tally = Tally(total=1, threshold=THRESHOLD)
    measure = _Measure(MEASURES)
    out = await judged(list(found), [], KeyValues(measure, CUTOFF), jev, tally)
    return out, tally, measure


def _left(tally: Tally) -> dict[str, str | None]:
    return {r.proposal.start[1]: r.left_out for r in tally.left_out if r.proposal is not None}


async def test_band_pairs_get_a_second_jev_call_carrying_their_measured_statistics():
    jev = _Jev(0.5, {"band": 0.8, "other": 0.2})
    await _run(jev)
    assert len(jev.calls) == 2
    first, second = jev.calls
    assert [p.start[1] for p in first] == ["high", "band", "other", "low"]
    assert [p.start[1] for p in second] == ["band", "other"]
    assert [p.measure for p in second] == [MEASURES["band"][0], MEASURES["other"][0]]


async def test_a_band_pair_is_admitted_or_left_out_by_jevs_informed_score_not_the_measure():
    # The measure scores "band" 0.3 and "other" 0.9; Jev's informed score says the reverse.
    out, tally, _ = await _run(_Jev(0.5, {"band": 0.8, "other": 0.2}))
    assert [(p.start[1], p.scored) for p in out] == [("high", 0.5), ("band", 0.8)]
    assert _left(tally) == {"other": BELOW_THRESHOLD, "low": BELOW_THRESHOLD}
    assert (tally.measured, tally.admitted, tally.informed) == (2, 1, 2)


async def test_an_informed_score_at_the_threshold_admits_the_pair():
    out, _, _ = await _run(_Jev(0.5, {"band": THRESHOLD, "other": THRESHOLD - 0.01}))
    assert [p.start[1] for p in out] == ["high", "band"]


async def test_without_a_jev_key_the_measure_decides_the_band():
    out, tally, _ = await _run(None)
    assert [p.start[1] for p in out] == ["high", "other"]
    assert _left(tally) == {"band": BELOW_THRESHOLD, "low": BELOW_THRESHOLD}
    assert tally.informed == 0 and tally.scoring_failed == 0
    assert [(b["decided_by"], b["admitted"]) for b in tally.band] == [
        (BY_MEASURE, False),
        (BY_MEASURE, True),
    ]


async def test_a_failed_informed_call_is_counted_and_leaves_the_measure_deciding():
    out, tally, _ = await _run(_Jev(0.5, None))
    assert [(p.start[1], p.scored) for p in out] == [("high", 0.5), ("other", 0.5)]
    assert _left(tally) == {"band": BELOW_THRESHOLD, "low": BELOW_THRESHOLD}
    assert tally.scoring_failed == 1 and tally.informed == 2
    assert [b["decided_by"] for b in tally.band] == [BY_MEASURE, BY_MEASURE]
    assert tally.as_dict()["scoring_failed"] == 1


async def test_pairs_above_the_threshold_or_below_the_cutoff_are_unchanged():
    jev = _Jev(0.05, {"band": 0.99, "other": 0.99})
    out, tally, measure = await _run(jev)
    # HIGH keeps the model's decision whatever Jev says; LOW is never measured or asked again.
    assert [(p.start[1], p.score, p.scored) for p in out if p.start[1] == "high"] == [
        ("high", None, 0.05)
    ]
    assert [p.start[1] for p in measure.asked[0]] == ["band", "other"]
    assert [p.start[1] for p in jev.calls[1]] == ["band", "other"]
    assert "low" in _left(tally) and "high" not in _left(tally)


async def test_the_run_result_records_which_scorer_decided_each_band_pair():
    _, tally, _ = await _run(_Jev(0.5, {"band": 0.8, "other": None}))
    assert tally.as_dict()["band"] == [
        {"edge": [1, "band", 2, "id"], "decided_by": BY_JEV, "score": 0.8, "admitted": True},
        {"edge": [1, "other", 2, "id"], "decided_by": BY_MEASURE, "score": 0.9, "admitted": True},
    ]


# --- the informed question's evidence ---------------------------------------------------------------


def _col(name: str, *, pk: bool = False) -> ColumnFacts:
    return ColumnFacts(
        name=name,
        data_type="integer",
        description=None,
        tags=(),
        classes=(UNKNOWN,),
        sensitive=False,
        samples=(7, 8),
        is_primary_key=pk,
        groups=type_groups("integer", subtype=None, array_depth=0),
    )


def _tables() -> dict[int, TableFacts]:
    def tbl(tid: int, name: str, *columns: ColumnFacts) -> TableFacts:
        return TableFacts(
            table_id=tid,
            domain_id="sales",
            schema_name="public",
            table_name=name,
            description=None,
            tags=(),
            role=None,
            columns=columns,
        )

    return {
        1: tbl(1, "orders", _col("order_id", pk=True), _col("band")),
        2: tbl(2, "customers", _col("id", pk=True)),
    }


def test_the_informed_evidence_carries_each_measured_pairs_overlap_and_no_values():
    measured = replace(BAND, measure=MEASURES["band"][0], score=0.3)
    shown = rescoring.evidence([measured], _tables())
    assert shown["measured_pairs"] == [
        {
            "id": "0",
            "child": {"table_id": 1, "column": "band"},
            "parent": {"table_id": 2, "column": "id"},
            "child_in_parent": 0.3,
            "child_distinct": 40,
            "child_more": False,
            "child_distinct_share": 0.25,
            "child_beyond_parent_max": 28,
            "parent_distinct": 500,
            "parent_more": True,
            "parent_unique": True,
            "parent_serial": False,
            "child_unmeasured": None,
            "parent_unmeasured": None,
            "unreadable": None,
        }
    ]
    asked = rescoring.question(0, measured, _tables())
    assert "measured_pairs entry with id '0'" in asked["instructions"]
    assert "7" not in json.dumps(shown["measured_pairs"])


def test_an_unmeasured_proposals_evidence_and_question_are_as_before():
    shown = rescoring.evidence([BAND], _tables())
    assert "measured_pairs" not in shown
    assert "measured_pairs" not in rescoring.question(0, BAND, _tables())["instructions"]
