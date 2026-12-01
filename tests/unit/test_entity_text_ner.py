# Copyright (c) 2026 Kenneth Stott
# Canary: 8c3e5a1f-2b7d-4f9a-a0c6-4e1b7d9f3c25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-11-30) STATISTICAL TYPES: each type mapped to an entity and handled
ignore, link only, review or add; a type with no mapped entity can only be ignored; value types
are never used; a narrowed tag uses only the types mapped to the entities it names.

The model's detections are given as the detector would give them, so the handling is tested
without a staged model."""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib

import pytest

from provisa.entities.text import patterns as pl
from provisa.entities.text.analyzer import Analyzer
from provisa.entities.text.matcher import MODEL, Detected, choose_spans
from provisa.entities.text.ner import (
    ADD,
    IGNORE,
    LINK_ONLY,
    REVIEW,
    Proposal,
    SettingRefused,
    TextScanSettings,
    TypeSetting,
    added_mentions,
    handle,
    parse_settings,
)

_ORG = pl.EntityValues("organization", rows=(("k-acme", "acme corp", "Acme Corp"),))
_PATTERNS = pl.build([_ORG], [], [])


class _Detector:
    """The model's detections of one text, as a staged model gives them."""

    fingerprint = "test model 1"

    def __init__(self, detected: list[Detected]) -> None:
        self._detected = detected

    def detect(self, text: str) -> list[Detected]:
        return [d for d in self._detected if d.text in text]


_SPANS = [
    Detected("Acme Corp", "ORG", 0.92),
    Detected("Globex", "ORG", 0.81),
    Detected("Jan 5", "DATE", 0.99),
]


def _settings(handling: str) -> TextScanSettings:
    return TextScanSettings({"ORG": TypeSetting("organization", handling)})


def _analyze(handling: str, names: frozenset[str] | None = None):
    analyzer = Analyzer(
        _PATTERNS.narrowed(frozenset({"organization"})), _Detector(_SPANS), _settings(handling)
    )
    return analyzer("Met Acme Corp and Globex on Jan 5.", names)


# -- the setting -----------------------------------------------------------------------------------


def test_no_setting_ignores_every_type():
    assert parse_settings(None, []).types == {}
    assert parse_settings(None, []).used(None) == {}


def test_a_type_with_no_mapped_entity_can_only_be_ignored():
    assert parse_settings({"types": {"ORG": {"handling": IGNORE}}}, []).types == {
        "ORG": TypeSetting(None, IGNORE)
    }
    with pytest.raises(SettingRefused) as refused:
        parse_settings({"types": {"ORG": {"handling": LINK_ONLY}}}, [])
    assert refused.value.code == "text_scan.unmapped_type"


def test_a_value_type_is_never_offered():
    with pytest.raises(SettingRefused) as refused:
        parse_settings(
            {"types": {"DATE": {"entity": "organization", "handling": ADD}}}, ["organization"]
        )
    assert refused.value.code == "text_scan.value_type"


def test_an_unknown_handling_entity_or_type_is_refused_by_name():
    for block, code in (
        ({"types": {"ORG": {"entity": "organization", "handling": "merge"}}}, "unknown_handling"),
        ({"types": {"ORG": {"entity": "nobody", "handling": ADD}}}, "unknown_entity"),
        ({"types": {"ANIMAL": {"entity": "organization", "handling": ADD}}}, "unknown_type"),
        ({"placement": "moon"}, "unknown_placement"),
        ({"budget": {"server": 0}}, "bad_budget"),
    ):
        with pytest.raises(SettingRefused) as refused:
            parse_settings(block, ["organization"])
        assert refused.value.code == f"text_scan.{code}"


def test_a_narrowed_tag_uses_only_the_types_mapped_to_the_entities_it_names():
    settings = TextScanSettings(
        {"ORG": TypeSetting("organization", ADD), "PERSON": TypeSetting("person", LINK_ONLY)}
    )
    assert set(settings.used(None)) == {"ORG", "PERSON"}
    assert set(settings.used(frozenset({"person"}))) == {"PERSON"}
    assert settings.used(frozenset({"product"})) == {}


def test_the_settings_fingerprint_follows_each_types_handling():
    assert _settings(ADD).fingerprint != _settings(REVIEW).fingerprint
    assert _settings(ADD).fingerprint == _settings(ADD).fingerprint


# -- the handlings ---------------------------------------------------------------------------------


def test_ignore_keeps_no_mention():
    scanned = _analyze(IGNORE)
    assert [m for m in scanned.mentions if m.found_by == MODEL] == []
    assert scanned.proposals == ()


def test_link_only_links_a_known_value_by_the_models_confidence_and_proposes_nothing():
    outcome = handle(
        _SPANS,
        {"ORG": TypeSetting("organization", LINK_ONLY)},
        lambda entity, phrase: (
            "k-acme" if (entity, phrase) == ("organization", "acme corp") else None
        ),
    )
    assert [(m.key.key, m.score, m.found_by) for m in outcome.mentions] == [("k-acme", 0.92, MODEL)]
    assert outcome.proposals == []
    # Through the analysis, the phrase match of the same value scores it exactly.
    scanned = _analyze(LINK_ONLY)
    assert [(m.key.key, m.score) for m in scanned.mentions] == [("k-acme", 1.0)]
    assert scanned.proposals == ()


def test_review_offers_an_unmatched_mention_to_the_stewards():
    scanned = _analyze(REVIEW)
    assert [m.key.key for m in scanned.mentions] == ["k-acme"]
    assert scanned.proposals == (Proposal("organization", "Globex", 0.81, REVIEW),)


def test_add_proposes_the_unmatched_mention_as_a_hub_row_linked_by_confidence():
    scanned = _analyze(ADD)
    assert scanned.proposals == (Proposal("organization", "Globex", 0.81, ADD),)
    added = added_mentions(scanned.proposals, {("organization", "Globex"): "globex"}, {}, {})
    expected = hashlib.md5(b"organization|n||globex").hexdigest()
    assert [(m.key.key, m.key.entity, m.score, m.found_by) for m in added] == [
        (expected, "organization", 0.81, MODEL)
    ]


def test_an_added_value_stays_subject_to_negative_aliases_and_exclusions():
    proposal = Proposal("organization", "Globex", 0.81, ADD)
    normalized = {("organization", "Globex"): "globex"}
    assert added_mentions([proposal], normalized, {"organization": frozenset({"globex"})}, {}) == []
    key = hashlib.md5(b"organization|n||globex").hexdigest()
    assert added_mentions([proposal], normalized, {}, {"organization": frozenset({key})}) == []
    assert added_mentions([proposal], {("organization", "Globex"): None}, {}, {}) == []


def test_a_review_proposal_adds_no_link():
    proposal = Proposal("organization", "Globex", 0.81, REVIEW)
    assert added_mentions([proposal], {("organization", "Globex"): "globex"}, {}, {}) == []


def test_value_types_are_dropped_whatever_the_setting():
    outcome = handle(
        [Detected("Jan 5", "DATE", 0.99)],
        {"DATE": TypeSetting("organization", ADD)},
        lambda _e, _p: None,
    )
    assert (outcome.mentions, outcome.proposals) == ([], [])


def test_a_narrowed_tag_does_not_use_a_type_mapped_to_another_entity():
    scanned = _analyze(ADD, frozenset({"product"}))
    assert scanned.mentions == () and scanned.proposals == ()


def test_the_beam_spans_are_chosen_best_first_without_overlap_and_value_types_dropped():
    import spacy

    doc = spacy.blank("en")("Acme Corp met Globex on Monday")
    chosen = choose_spans(
        doc,
        {
            (0, 2, "ORG"): 0.9,
            (0, 1, "PERSON"): 0.7,  # overlaps a better span
            (3, 4, "ORG"): 0.4,  # below the threshold
            (5, 6, "DATE"): 0.99,  # a value type
        },
    )
    assert chosen == [Detected("Acme Corp", "ORG", 0.9)]


def test_a_used_type_needs_a_model():
    with pytest.raises(ValueError):
        Analyzer(_PATTERNS, None, _settings(ADD))
