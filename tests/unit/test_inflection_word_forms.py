# Copyright (c) 2026 Kenneth Stott
# Canary: 8dc530b0-e3f5-451a-a54e-96e930037160
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-194, REQ-2282: a word's forms are the dictionary's, never a suffix rule's.

provisa.core.inflection gives a noun's forms from its table (then lemminflect's), and a verb's and
an adjective's from lemminflect's dictionary, streamed from its lookup files as the nouns' are.
Every verb and adjective answer the compact maps hold is checked against lemminflect's own.
"""

# Requirements: REQ-194, REQ-2282

import pytest
from lemminflect import getAllInflections, getAllLemmas
from lemminflect.core.Inflections import Inflections
from lemminflect.core.Lemmatizer import Lemmatizer

from provisa.core import inflection


@pytest.mark.parametrize(
    ("word", "forms"),
    [
        ("deliveries", {"delivery", "deliveries"}),
        ("delivery", {"delivery", "deliveries"}),
        ("paid", {"pay", "pays", "paid", "paying"}),
        ("went", {"go", "goes", "going", "gone", "went"}),
        ("refund", {"refund", "refunds", "refunded", "refunding"}),
        ("cheaper", {"cheap", "cheaper", "cheapest"}),
        ("kpi", {"kpi", "kpis"}),
        ("Deliveries", {"delivery", "deliveries"}),
    ],
)
def test_a_word_takes_every_dictionary_form_of_its_lemmas(word, forms):
    found = inflection.word_forms(word)
    assert set(found) == forms
    assert found[0] == word.lower()
    assert len(found) == len(set(found))


def test_a_noun_and_a_verb_that_are_different_words_are_not_forms_of_each_other():
    assert "delivered" not in inflection.word_forms("deliveries")
    assert "delivery" not in inflection.word_forms("delivered")
    assert set(inflection.word_forms("delivered")) == {
        "deliver",
        "delivers",
        "delivered",
        "delivering",
    }


@pytest.mark.parametrize("word", ["qzxv", "acmecorp", "devoluciones", "politique"])
def test_a_word_no_dictionary_lists_has_no_forms(word):
    assert inflection.word_forms(word) == ()


def _lower_keys(*tables: dict) -> list[str]:
    return sorted({w for t in tables for w in t if w == w.lower()})


@pytest.mark.parametrize("upos", ["VERB", "ADJ"])
def test_every_lemma_lemminflect_lists_is_the_map_s(upos):
    lemmatizer = Lemmatizer()
    words = _lower_keys(lemmatizer._getLemmaDict(), lemmatizer._getOverridesDict())
    lemma_of, _ = inflection._lemminflect_verbs_adjectives()[upos]
    assert len(lemma_of) > 5000
    for word in words:
        expected = getAllLemmas(word, upos=upos)
        assert lemma_of.get(word) == (expected[upos][0] if expected else None), word
    assert set(lemma_of) <= set(words)


@pytest.mark.parametrize("upos", ["VERB", "ADJ"])
def test_every_form_lemminflect_lists_is_the_map_s(upos):
    inflections = Inflections()
    lemmas = _lower_keys(inflections._getInflDict(), inflections._getOverridesDict())
    _, forms_of = inflection._lemminflect_verbs_adjectives()[upos]
    assert len(forms_of) > 5000
    for lemma in lemmas:
        expected = getAllInflections(lemma, upos=upos)
        if not expected:
            assert lemma not in forms_of, lemma
        else:
            first = tuple(expected[tag][0] for tag in sorted(expected))
            assert forms_of[lemma] == first, lemma
    assert set(forms_of) <= set(lemmas)
