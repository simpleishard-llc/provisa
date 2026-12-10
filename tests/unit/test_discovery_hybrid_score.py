# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a71-5b38-4d06-a1f7-e3b8d62c0f95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-413 (amended 2026-11-28): a suggestion's Score is a hybrid of its Key match, the model's
Confidence and Jev's re-score; Confidence is empty where the model gave none; two surrogate ids
whose values only coincide are marked.

The maintainer's case is the pet store demo's: pet_visits.id -> pets.id, two id columns counting
up from 1, which the model did not name, measured at an 83% key match and shown at Confidence 0%,
then ticked at the 70% threshold. Since REQ-413's amendment of 2026-12-10 (KEY VALUE OVERLAP ONLY
PAST THE THRESHOLD) a pair the model did not name is measured only in a run where the key match is
the only test."""

# Requirements: REQ-413

from __future__ import annotations

import json
import math
from types import SimpleNamespace

import pytest

from provisa.discovery.columns import UNKNOWN, ColumnFacts, TableFacts, type_groups
from provisa.discovery.context import (
    CONTAINED_AT,
    KEY_SCORE,
    SHARED_CEILING,
    Scoring,
    hybrid,
    own_surrogate_key,
)
from provisa.discovery.direction import from_answer
from provisa.discovery.measure import Measurer
from provisa.discovery.proposals import Recorded, _values, _view, score_of
from provisa.discovery.runner import NOT_NAMED, unnamed
from tests.unit.discovery_engine_reader import EngineReader


# --- the formula ---------------------------------------------------------------------------


def test_with_all_three_the_score_is_their_geometric_mean():
    assert hybrid(0.95, 0.8, 0.6) == round((0.95 * 0.8 * 0.6) ** (1 / 3), 4)


def test_with_a_key_match_and_a_confidence_a_strong_no_pulls_the_score_down():
    assert hybrid(0.95, 0.9, None) == round(math.sqrt(0.95 * 0.9), 4)
    assert hybrid(0.95, 0.1, None) == round(math.sqrt(0.095), 4)
    assert hybrid(0.95, 0.1, None) < 0.7
    # A stated zero is a no, and the score is zero.
    assert hybrid(0.95, 0.0, None) == 0.0


def test_a_strong_no_from_jev_pulls_the_score_down_too():
    assert hybrid(None, 0.9, 0.1) == round(math.sqrt(0.09), 4)
    assert hybrid(0.95, 0.9, 0.05) < hybrid(0.95, 0.9, None)


@pytest.mark.parametrize(
    "key_match,confidence,jev,expected",
    [(0.83, None, None, 0.83), (None, 0.76, None, 0.76), (None, None, 0.4, 0.4)],
)
def test_one_number_alone_is_the_score(key_match, confidence, jev, expected):
    assert hybrid(key_match, confidence, jev) == expected


def test_with_no_number_the_pair_scores_zero():
    # REQ-413 (amended 2026-11-18): a column pair the model did not name, its values not
    # compared, scores zero.
    assert hybrid(None, None, None) == 0.0


# --- the pet store shape -------------------------------------------------------------------


def _column(name: str, data_type: str = "integer", pk: bool = False) -> ColumnFacts:
    return ColumnFacts(
        name=name,
        data_type=data_type,
        description=None,
        tags=(),
        classes=(UNKNOWN,),
        sensitive=False,
        samples=(),
        is_primary_key=pk,
        groups=type_groups(data_type, subtype=None, array_depth=0),
    )


def _table(tid: int, name: str, *columns: ColumnFacts) -> TableFacts:
    return TableFacts(
        table_id=tid,
        domain_id="city",
        schema_name="public",
        table_name=name,
        description=None,
        tags=(),
        role=None,
        columns=columns,
    )


PETS = _table(1, "pets", _column("id", pk=True), _column("name", "text"))
VISITS = _table(2, "pet_visits", _column("id", pk=True), _column("pet_id"))
OWNERS = _table(3, "owners", _column("owner_id", pk=True), _column("code", "text"))
TABLES = {t.table_id: t for t in (PETS, VISITS, OWNERS)}

#: 100 pets and 120 visits, each table counting its ids up from 1; the visits refer to the
#: first 60 pets.
DATA = {
    ("pets", "id"): list(range(1, 101)),
    ("pet_visits", "id"): list(range(1, 121)),
    ("pet_visits", "pet_id"): [1 + (n % 60) for n in range(120)],
    ("owners", "owner_id"): list(range(1, 51)),
}


async def _measured(p):
    reader = EngineReader(DATA, sql_type="INTEGER")
    measurer = Measurer(
        reader,
        TABLES,
        decided=frozenset(),
        bound=1000,
        scoring=Scoring(CONTAINED_AT, SHARED_CEILING),
    )
    return await measurer.measured(p)


def test_a_tables_own_id_is_its_surrogate_key():
    assert own_surrogate_key(PETS, "id")
    assert own_surrogate_key(VISITS, "id")
    # owners.owner_id names its own table, singular.
    assert own_surrogate_key(OWNERS, "owner_id")
    # pet_visits.pet_id names another table: a reference, not its own key.
    assert not own_surrogate_key(VISITS, "pet_id")
    # A text id is no surrogate key.
    assert not own_surrogate_key(_table(9, "codes", _column("id", "varchar")), "id")


async def test_pet_visits_id_to_pets_id_unnamed_is_a_likely_coincidence_scored_by_key_match():
    # REQ-413 (amended 2026-12-10): such a pair is measured only in a run where the key match is
    # the only test; there it is marked.
    got = await _measured(unnamed((2, "id"), (1, "id"), NOT_NAMED))
    assert got.measure is not None and got.measure.surrogate_keys
    # 100 of the 120 visit ids are pet ids: a key match under the contained share.
    assert got.score == round(KEY_SCORE * 100 / 120, 4)
    assert got.stated is None
    assert got.rank == got.score
    assert got.likely_coincidence


async def test_the_same_pair_named_by_the_model_is_no_coincidence():
    named = from_answer("semantics", (2, "id"), (1, "id"), "many-to-one", 0.3, "same name")
    got = await _measured(named)
    assert not got.likely_coincidence
    assert got.rank == round(math.sqrt(got.score * 0.3), 4)


async def test_a_reference_to_a_surrogate_key_is_no_coincidence():
    got = await _measured(unnamed((2, "pet_id"), (1, "id"), "not named"))
    assert got.measure is not None and not got.measure.surrogate_keys
    assert not got.likely_coincidence


async def test_the_stored_row_has_no_confidence_and_is_marked():
    got = await _measured(unnamed((2, "id"), (1, "id"), NOT_NAMED))
    values = _values(7, Recorded("semantics", "below_threshold", got))
    assert values["confidence"] is None
    assert json.loads(values["measure"])["surrogate_keys"] is True
    row = SimpleNamespace(id=1, decision=None, **values)
    view = _view(row, set(), None)
    assert view["confidence"] is None
    assert view["key_match"] == got.score
    assert view["score"] == got.score
    assert view["likely_coincidence"] is True


# --- the stored Score ------------------------------------------------------------------------


def _row(**kw):
    base = dict(source_table_id=1, score=None, confidence=None, scored=None)
    return SimpleNamespace(**{**base, **kw})


def test_a_stored_rows_score_is_the_hybrid_of_what_it_holds():
    assert score_of(_row(score=0.95, confidence=0.5)) == round(math.sqrt(0.475), 4)
    assert score_of(_row(score=0.83)) == 0.83
    assert score_of(_row(confidence=0.76, scored=0.9)) == round(math.sqrt(0.76 * 0.9), 4)


def test_an_element_naming_no_two_columns_has_no_score():
    assert score_of(_row(source_table_id=None, confidence=None)) is None


def test_the_hybrid_orders_the_list():
    rows = [
        _row(score=0.95, confidence=0.1),  # key match strong, model a strong no: 0.31
        _row(confidence=0.76),  # model alone: 0.76
        _row(score=0.83),  # key match alone: 0.83
    ]
    ordered = sorted(rows, key=lambda r: -(score_of(r) or 0.0))
    assert [score_of(r) for r in ordered] == [0.83, 0.76, round(math.sqrt(0.095), 4)]
