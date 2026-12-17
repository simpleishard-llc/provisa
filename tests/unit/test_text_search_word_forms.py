# Copyright (c) 2026 Kenneth Stott
# Canary: e361ff3a-1b38-439a-909f-632b3437b1cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: a keyword search looks for every dictionary form of each word typed
(provisa.core.inflection.word_forms), not a stem, and scores the whole words a text holds that are
one of them. A word no dictionary lists is looked for, and scored, as typed."""

# Requirements: REQ-2282, REQ-194

import re

import pytest
from sqlglot import exp

from provisa.vector.text_embedding import Companion
from provisa.vector.text_search import (
    SNIPPET_CHARS,
    SearchColumn,
    _keyword_read,
    keyword_score,
    snippet,
    words,
)


def _column() -> SearchColumn:
    companion = Companion(table_id=1, domain_id="d", table_name="notes", column_name="body")
    return SearchColumn(
        companion=companion,
        domain="d",
        table="notes",
        column="body",
        table_ref=exp.to_table("notes"),
        column_sql=exp.column("body"),
        key_sql=(exp.column("id"),),
        state="plain",
        source="src",
    )


def _patterns(question: str) -> set[str]:
    sql = _keyword_read(_column(), words(question), 10).sql(dialect="postgres")
    return set(re.findall(r"LIKE '%([^%']*)%'", sql))


@pytest.mark.parametrize(
    ("question", "patterns"),
    [
        ("late deliveries", {"late", "delivery", "deliveries"}),
        ("paid", {"pay", "paid"}),
        ("went", {"go", "went"}),
        # A form that holds another needs no pattern of its own: refund finds refunds, refunded.
        ("refund", {"refund"}),
        ("orders", {"order"}),
    ],
)
def test_the_keyword_read_looks_for_every_dictionary_form(question, patterns):
    assert _patterns(question) == patterns


@pytest.mark.parametrize("question", ["acmecorp", "devoluciones", "契約書"])
def test_a_word_no_dictionary_lists_is_looked_for_as_typed(question):
    assert _patterns(question) == {question}


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("One delivery was late", "deliveries"),
        ("The invoice was paid on time", "pays"),
        ("She goes home", "went"),
        ("We are paying the vendor", "paid"),
        ("Three refunds were issued", "refunded"),
    ],
)
def test_a_text_holding_any_form_scores_the_word(text, question):
    assert keyword_score(text, words(question)) == 1.0


def test_a_different_dictionary_word_does_not_score():
    # delivery (a noun) and delivered (a verb) are two dictionary words.
    assert keyword_score("The order was delivered", words("deliveries")) == 0.0
    assert keyword_score("One delivery was late", words("delivered")) == 0.0


def test_only_whole_words_score():
    # Each of these holds a form inside a longer word that is none of its forms.
    assert keyword_score("A refundable deposit", words("refund")) == 0.0
    assert keyword_score("The gopher ran", words("went")) == 0.0


def test_the_share_of_words_held():
    assert keyword_score("Late delivery again", words("late deliveries refunds")) == pytest.approx(
        2 / 3
    )


def test_a_word_no_dictionary_lists_scores_as_typed_anywhere():
    assert keyword_score("Shipped by acmecorpus today", words("acmecorp")) == 1.0
    assert keyword_score("この契約書は有効です", words("契約書")) == 1.0


def test_the_snippet_starts_near_the_first_whole_form():
    text = "x" * 400 + " refundable " + "y" * 400 + " the refunds were sent " + "z" * 400
    shown = snippet(text, words("refund"))
    assert len(shown.strip("…")) == SNIPPET_CHARS
    assert "refunds were sent" in shown
