# Copyright (c) 2026 Kenneth Stott
# Canary: 8c3e5a1f-2b7d-4f9a-a0c6-4e1b7d9f3c25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-02) STATISTICAL TYPES: each type the model detects is a built-in text
entity of its own, handled add, review or ignore (organization, person, place and product add by
default, every other type ignored), optionally resolved against table-based entities, in order; value
types are never used; a narrowed tag uses only the types whose text entity or resolve-against
entity it names.

The model's detections are given as the detector would give them, so the handling is tested
without a staged model."""

# Requirements: REQ-2282

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from provisa.entities.text import patterns as pl
from provisa.entities.text.analyzer import Analyzer
from provisa.entities.text.builtin import BY_KEY, TYPES
from provisa.entities.text.matcher import MODEL, Detected, choose_spans
from provisa.entities.text.ner import (
    ADD,
    IGNORE,
    REVIEW,
    Proposal,
    SettingRefused,
    TextScanSettings,
    TypeSetting,
    added_mentions,
    added_names,
    default_types,
    handle,
    parse_settings,
)

_COMPANY = pl.EntityValues("company", rows=(("k-acme", "acme corp", "Acme Corp"),))
_PATTERNS = pl.build([_COMPANY], [], [])


class _Detector:
    """The model's detections of one text, as a staged model gives them."""

    fingerprint = "test model 1"

    def __init__(self, detected: list[Detected]) -> None:
        self._detected = detected

    def detect(self, text: str) -> list[Detected]:
        return [
            replace(d, span=(m.start(), m.end()))
            for d in self._detected
            for m in re.finditer(re.escape(d.text), text)
        ]


_SPANS = [
    Detected("Acme Corp", "ORG", 0.92, (0, 9)),
    Detected("Globex", "ORG", 0.81, (0, 6)),
    Detected("Jan 5", "DATE", 0.99, (0, 5)),
]


def _settings(handling: str, *against: str, open_: tuple[str, ...] = ()) -> TextScanSettings:
    types = {k: TypeSetting(IGNORE) for k in BY_KEY}
    types["organization"] = TypeSetting(handling, against)
    return TextScanSettings(types, open=frozenset(open_))


def _analyze(
    handling: str,
    names: frozenset[str] | None = None,
    against: tuple[str, ...] = (),
    patterns: pl.PatternList = _PATTERNS,
):
    analyzer = Analyzer(patterns, _Detector(_SPANS), _settings(handling, *against))
    return analyzer("Met Acme Corp and Globex on Jan 5.", names)


# -- the setting -----------------------------------------------------------------------------------


def test_with_no_setting_organization_person_place_and_product_add_and_the_rest_are_ignored():
    settings = parse_settings(None, [])
    assert {k: s.handling for k, s in settings.types.items()} == {
        "person": ADD,
        "organization": ADD,
        "place": ADD,
        "product": ADD,
        "group": IGNORE,
        "event": IGNORE,
        "work_of_art": IGNORE,
        "law": IGNORE,
        "language": IGNORE,
    }
    assert all(s.resolve_against == () for s in settings.types.values())
    assert set(settings.used(None)) == {"person", "organization", "place", "product"}


def test_each_type_has_a_key_of_its_own_and_place_gathers_the_models_place_labels():
    assert [t.entity for t in TYPES][:4] == [
        "text_person",
        "text_organization",
        "text_place",
        "text_product",
    ]
    assert BY_KEY["place"].labels == ("GPE", "LOC", "FAC")


def test_a_type_left_out_takes_its_default_and_one_given_is_set():
    settings = parse_settings(
        {"types": {"person": {"handling": REVIEW}, "law": {"handling": ADD}}}, []
    )
    assert settings.types["person"] == TypeSetting(REVIEW)
    assert settings.types["law"] == TypeSetting(ADD)
    assert settings.types["organization"] == default_types()["organization"]


def test_a_type_may_resolve_against_table_based_entities_only():
    settings = parse_settings(
        {"types": {"organization": {"handling": ADD, "resolve_against": ["company", "vet"]}}},
        ["company", "vet"],
    )
    assert settings.types["organization"] == TypeSetting(ADD, ("company", "vet"))
    # A setting saved when a type took one entity names it alone.
    settings = parse_settings(
        {"types": {"organization": {"handling": ADD, "resolve_against": "company"}}}, ["company"]
    )
    assert settings.types["organization"] == TypeSetting(ADD, ("company",))
    for against in ("nobody", "text_person"):
        with pytest.raises(SettingRefused) as refused:
            parse_settings(
                {"types": {"organization": {"handling": ADD, "resolve_against": [against]}}},
                ["company", "text_person"],
            )
        assert refused.value.code == "text_scan.unknown_entity"


def test_a_value_type_is_never_offered():
    with pytest.raises(SettingRefused) as refused:
        parse_settings({"types": {"date": {"handling": ADD}}}, [])
    assert refused.value.code == "text_scan.value_type"


def test_an_unknown_handling_or_type_is_refused_by_name():
    for block, code in (
        ({"types": {"organization": {"handling": "link_only"}}}, "unknown_handling"),
        ({"types": {"animal": {"handling": ADD}}}, "unknown_type"),
        ({"placement": "moon"}, "unknown_placement"),
        ({"budget": {"server": 0}}, "bad_budget"),
        ({"interval_minutes": 0}, "bad_interval"),
        ({"interval_minutes": 2.5}, "bad_interval"),
        ({"interval_minutes": True}, "bad_interval"),
        ({"interval_minutes": 525_601}, "bad_interval"),
    ):
        with pytest.raises(SettingRefused) as refused:
            parse_settings(block, ["company"])
        assert refused.value.code == f"text_scan.{code}"


def test_a_narrowed_tag_uses_only_the_types_whose_entities_it_names():
    types = {k: TypeSetting(IGNORE) for k in BY_KEY}
    types["organization"] = TypeSetting(ADD, ("company",))
    types["person"] = TypeSetting(REVIEW)
    settings = TextScanSettings(types)
    assert set(settings.used(None)) == {"organization", "person"}
    assert set(settings.used(frozenset({"text_person"}))) == {"person"}
    assert set(settings.used(frozenset({"company"}))) == {"organization"}
    # REQ-2282 (amended 2026-12-27): a type is named by the entity its names are rows of too, and
    # the type's key names that entity.
    owned = replace(settings, own={"person": "contact"})
    assert set(owned.used(frozenset({"contact"}))) == {"person"}
    assert owned.widened(frozenset({"text_person"})) == {"text_person", "contact"}
    assert owned.widened(None) is None
    assert settings.used(frozenset({"product"})) == {}


def test_how_often_a_scan_runs_changes_nothing_it_finds():
    """A new interval so makes no text be scanned again."""
    assert parse_settings(None, []).interval_minutes == 5
    hourly = parse_settings({"interval_minutes": 60}, [])
    assert hourly.interval_minutes == 60
    assert hourly.fingerprint == parse_settings(None, []).fingerprint


def test_the_settings_fingerprint_follows_each_types_handling_and_entity():
    assert _settings(ADD).fingerprint != _settings(REVIEW).fingerprint
    assert _settings(ADD).fingerprint != _settings(ADD, "company").fingerprint
    assert _settings(ADD).fingerprint == _settings(ADD).fingerprint
    owned = replace(_settings(ADD), own={"organization": "organization"})
    assert owned.fingerprint != _settings(ADD).fingerprint


# -- the handlings ---------------------------------------------------------------------------------


def test_ignore_keeps_no_mention():
    scanned = _analyze(IGNORE)
    assert [m for m in scanned.mentions if m.found_by == MODEL] == []
    assert scanned.proposals == ()


def test_add_makes_each_name_a_row_of_the_text_entity_linked_by_confidence():
    scanned = _analyze(ADD, patterns=pl.build([], [], []))
    assert scanned.proposals == (
        Proposal("text_organization", "Acme Corp", 0.92, ADD, (4, 13)),
        Proposal("text_organization", "Globex", 0.81, ADD, (18, 24)),
    )
    added = added_mentions(
        scanned.proposals,
        {("text_organization", "Acme Corp"): "acme", ("text_organization", "Globex"): "globex"},
        {("text_organization", "acme"): "k-acme", ("text_organization", "globex"): "k-globex"},
    )
    assert ("k-globex", "text_organization", 0.81, MODEL) in [
        (m.key.key, m.key.entity, m.score, m.found_by) for m in added
    ]


def test_review_offers_each_name_and_links_none_until_approved():
    scanned = _analyze(REVIEW, patterns=pl.build([], [], []))
    assert [p.handling for p in scanned.proposals] == [REVIEW, REVIEW]
    normalized = {(p.entity, p.surface): p.surface.lower() for p in scanned.proposals}
    assert added_names(scanned.proposals, normalized) == {}
    assert added_mentions(scanned.proposals, normalized, {}) == []


def test_resolve_against_links_a_matching_mention_to_the_entitys_row_and_the_rest_stay_text():
    scanned = _analyze(ADD, against=("company",))
    # Acme Corp is the company's row (its phrase match scores it exactly); Globex is no company.
    assert [(m.key.entity, m.key.key) for m in scanned.mentions] == [("company", "k-acme")]
    assert scanned.proposals == (Proposal("text_organization", "Globex", 0.81, ADD, (18, 24)),)
    outcome = handle(
        _SPANS,
        {"organization": TypeSetting(ADD, ("company",))},
        lambda entity, phrase: "k-acme" if (entity, phrase) == ("company", "acme corp") else None,
    )
    assert [(m.key.entity, m.key.key, m.score) for m in outcome.mentions] == [
        ("company", "k-acme", 0.92)
    ]
    assert outcome.proposals == [Proposal("text_organization", "Globex", 0.81, ADD, (0, 6))]


def test_a_review_type_resolved_against_an_entity_still_links_a_match_and_offers_the_rest():
    outcome = handle(
        _SPANS,
        {"organization": TypeSetting(REVIEW, ("company",))},
        lambda entity, phrase: "k-acme" if phrase == "acme corp" else None,
    )
    assert [m.key.key for m in outcome.mentions] == ["k-acme"]
    assert outcome.proposals == [Proposal("text_organization", "Globex", 0.81, REVIEW, (0, 6))]


def test_a_name_links_to_the_row_it_matches_in_every_entity_listed():
    keys = {("company", "acme corp"): "k-acme", ("vendor", "acme corp"): "v-acme"}
    outcome = handle(
        _SPANS,
        {"organization": TypeSetting(ADD, ("vendor", "company"))},
        lambda entity, phrase: keys.get((entity, phrase)),
    )
    assert [(m.key.entity, m.key.key) for m in outcome.mentions] == [
        ("vendor", "v-acme"),
        ("company", "k-acme"),
    ]
    assert [p.surface for p in outcome.proposals] == ["Globex"]


def test_a_name_known_to_two_entities_is_matched_as_both():
    vendor = pl.EntityValues("vendor", rows=(("v-acme", "acme corp", "Acme Corp"),))
    scanned = _analyze(
        ADD, against=("vendor", "company"), patterns=pl.build([_COMPANY, vendor], [], [])
    )
    assert {(m.key.entity, m.key.key) for m in scanned.mentions} == {
        ("company", "k-acme"),
        ("vendor", "v-acme"),
    }


@pytest.mark.parametrize(
    ("handling", "against", "open_", "handled", "given"),
    [
        # One answer: an add type gives the name to the one open entity, with no review.
        (ADD, ("vet",), ("vet",), ADD, "vet"),
        # No open entity could take it: it is a name of its type.
        (ADD, ("vet",), (), ADD, None),
        (ADD, ("vet", "customer"), (), ADD, None),
        (ADD, (), (), ADD, None),
        # Several listed and one open: only a steward can say.
        (ADD, ("vet", "customer"), ("vet",), REVIEW, None),
        (ADD, ("vet", "customer"), ("vet", "customer"), REVIEW, None),
        # A review type's names all wait.
        (REVIEW, ("vet",), ("vet",), REVIEW, None),
    ],
)
def test_only_an_ambiguous_name_of_an_add_type_waits(handling, against, open_, handled, given):
    settings = _settings(handling, *against, open_=open_)
    analyzer = Analyzer(pl.build([], [], []), _Detector([_SPANS[1]]), settings)
    [proposal] = analyzer("Met Globex.", None).proposals
    assert (proposal.handling, proposal.given) == (handled, given)


def test_the_fingerprint_follows_an_entity_opening():
    closed = _settings(ADD, "vet")
    assert closed.fingerprint != _settings(ADD, "vet", open_=("vet",)).fingerprint


def test_a_name_that_normalizes_to_nothing_or_was_rejected_is_never_linked():
    proposal = Proposal("text_organization", "Globex", 0.81, ADD, (0, 6))
    assert added_mentions([proposal], {("text_organization", "Globex"): None}, {}) == []
    assert (
        added_mentions(
            [proposal],
            {("text_organization", "Globex"): "globex"},
            {},
            frozenset({("text_organization", "globex")}),
        )
        == []
    )


# -- a known entity wins over a guess (amended 2026-12-26) -----------------------------------------

_PET = pl.EntityValues("pet", rows=(("k-cat-2", "cat 2", "Cat 2"),))


def _visit(text: str, detected: list[Detected], *entities: pl.EntityValues, terms=()):
    analyzer = Analyzer(pl.build([_PET, *entities], terms, []), _Detector(detected), _settings(ADD))
    scanned = analyzer(text, None)
    return (
        [(m.key.kind, m.key.entity, m.key.key) for m in scanned.mentions],
        [p.surface for p in scanned.proposals],
    )


@pytest.mark.parametrize("guess", ["Cat 2", "Cat", "visit for Cat 2"])
def test_a_guess_overlapping_a_known_entity_is_dropped_whatever_its_score(guess):
    mentions, proposed = _visit(
        "Would like to schedule a visit for Cat 2.", [Detected(guess, "ORG", 1.0, (0, 0))]
    )
    assert mentions == [("entity", "pet", "k-cat-2")]
    assert proposed == []


def test_a_guess_is_dropped_at_every_place_the_known_entity_is_named():
    _mentions, proposed = _visit("Cat 2, only Cat 2.", [Detected("Cat 2", "ORG", 0.9, (0, 0))])
    assert proposed == []


def test_a_guess_elsewhere_in_the_text_stays():
    mentions, proposed = _visit("Globex asked for Cat 2.", _SPANS)
    assert mentions == [("entity", "pet", "k-cat-2")]
    assert proposed == ["Globex"]


@pytest.mark.parametrize("name", ["cat 2", "visit for cat 2"])
def test_a_name_an_earlier_scan_added_neither_joins_nor_hides_the_known_entity(name):
    # It is a row of its type's entity by now, and the longer phrase would match first.
    found = pl.EntityValues(
        "organization", rows=(("k-guess", name, name),), guessed=frozenset({name})
    )
    mentions, _ = _visit("Would like to schedule a visit for Cat 2.", [], found)
    assert mentions == [("entity", "pet", "k-cat-2")]
    elsewhere, _ = _visit(
        "A visit for Cat 9.",
        [],
        replace(found, rows=(("k-9", "cat 9", "Cat 9"),), guessed=frozenset({"cat 9"})),
    )
    assert elsewhere == [("entity", "organization", "k-9")]


def test_a_glossary_term_does_not_drop_a_guess():
    term = pl.GlossaryTerm(7, "globex")
    mentions, proposed = _visit("Globex called.", _SPANS, terms=[term])
    assert mentions == [("term", None, "7")]
    assert proposed == ["Globex"]


def test_value_types_are_dropped_whatever_the_setting():
    outcome = handle(
        [Detected("Jan 5", "DATE", 0.99, (0, 5))],
        {k: TypeSetting(ADD) for k in BY_KEY},
        lambda _e, _p: None,
    )
    assert (outcome.mentions, outcome.proposals) == ([], [])


def test_a_narrowed_tag_does_not_use_a_type_of_another_entity():
    scanned = _analyze(ADD, frozenset({"product"}))
    assert scanned.proposals == ()
    assert [m for m in scanned.mentions if m.found_by == MODEL] == []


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
    assert chosen == [Detected("Acme Corp", "ORG", 0.9, (0, 9))]


def test_a_used_type_needs_a_model():
    with pytest.raises(ValueError):
        Analyzer(_PATTERNS, None, _settings(ADD))
    # Every type ignored: no model is needed.
    Analyzer(_PATTERNS, None, _settings(IGNORE))
