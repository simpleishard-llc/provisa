# Copyright (c) 2026 Kenneth Stott
# Canary: 6c5d5257-7721-43ac-bd7b-37e91415612d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The trial's own arithmetic: which questions are asked, and what counts as better."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import compare_arms
import failure
import pick_questions
import serve_model


def _summary(matches: dict[str, bool], gold_empty: bool = False) -> dict:
    return {
        "details": [{"file": f, "match": m, "gold_empty": gold_empty} for f, m in matches.items()]
    }


def test_a_question_that_cannot_be_scored_is_left_out_with_its_reason():
    questions = [{"id": f"q{i:03}"} for i in range(60)]
    bad = {"q003", "q017", "q040"}
    chosen = pick_questions.pick(questions, lambda q: "empty" if q["id"] in bad else None)
    trial, smoke = ({q["id"] for q in chosen[k]} for k in ("trial", "smoke"))
    assert (len(trial), len(smoke)) == (25, 5)
    assert not trial & smoke
    assert not (trial | smoke) & bad
    assert set(chosen["left_out"].values()) <= {"empty"}


def test_the_pick_does_not_depend_on_the_order_the_questions_come_in():
    questions = [{"id": f"q{i:03}"} for i in range(60)]
    one = pick_questions.pick(questions, lambda _q: None)
    assert pick_questions.pick(questions[::-1], lambda _q: None) == one


def test_too_few_scorable_questions_is_an_error():
    with pytest.raises(ValueError, match="only 0"):
        pick_questions.pick([{"id": f"q{i}"} for i in range(40)], lambda _q: "fails")


def test_the_same_file_name_in_two_datasets_is_two_questions():
    assert len(compare_arms.scores([_summary({"1.sql": True}), _summary({"1.sql": False})])) == 2


def test_an_empty_gold_result_is_refused():
    with pytest.raises(ValueError, match="cannot be scored"):
        compare_arms.scores([_summary({"1.sql": True}, gold_empty=True)])


def test_arms_that_answered_different_questions_are_not_compared():
    with pytest.raises(ValueError, match="different questions"):
        compare_arms.compare({(0, "1"): True}, {(0, "2"): True})


@pytest.mark.parametrize(
    ("only_base", "only_other", "p", "clear"),
    [(0, 0, 1.0, False), (5, 15, 0.0414, True), (6, 15, 0.0784, False), (0, 6, 0.03125, False)],
)
def test_a_clear_improvement_needs_ten_points_and_a_small_p(only_base, only_other, p, clear):
    rows = [(True, False)] * only_base + [(False, True)] * only_other
    rows += [(True, True)] * (100 - len(rows))
    base = {(0, str(i)): b for i, (b, _) in enumerate(rows)}
    other = {(0, str(i)): o for i, (_, o) in enumerate(rows)}
    result = compare_arms.compare(base, other)
    assert result["p"] == pytest.approx(p, abs=1e-4)
    assert result["clear_improvement"] is clear


_BY_VALUES = {
    "acceptable": True,
    "needs_columns": False,
    "reason": None,
    "check": "passed",
    "likely_coincidence": False,
    "score": 0.9,
}


def test_a_join_found_by_its_values_alone_is_accepted():
    assert serve_model.accepted(_BY_VALUES, 0.7)


@pytest.mark.parametrize(
    "differs",
    [
        {"acceptable": False},
        {"needs_columns": True},
        {"reason": "existing"},
        {"check": "failed"},
        {"likely_coincidence": True},
        {"score": None},
        {"score": 0.69},
    ],
)
def test_a_join_the_data_does_not_support_is_not_accepted(differs):
    assert not serve_model.accepted({**_BY_VALUES, **differs}, 0.7)


def _traceback(path: str, raised: str) -> str:
    return (
        f'Traceback (most recent call last):\n  File "{path}", line 12, in run\n    x()\n{raised}\n'
    )


def test_a_failure_is_named_by_its_class_and_our_own_line_without_its_text():
    here = str(Path(__file__).resolve())
    said = failure.why(_traceback(here, "json.decoder.JSONDecodeError: SECRET_ROW"))
    assert said == "json.decoder.JSONDecodeError at bench/beaver/test_beaver_trial.py:12"


def test_words_of_the_output_that_are_no_error_class_are_not_repeated():
    said = failure.why(_traceback("/data/secret_table.py", "secret_table.SecretError: SECRET_ROW"))
    assert said == "no error class named at no line of this repository"
