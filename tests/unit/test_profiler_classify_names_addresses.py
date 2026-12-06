# Copyright (c) 2026 Kenneth Stott
# Canary: 15bbbddf-b93f-4bf9-be8d-03dd61f2f738
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The shipped GUID, name and address classification kinds (REQ-2147, amended 2026-12-05)."""

# Requirements: REQ-2147

from __future__ import annotations

import pytest

from provisa.profiler import classify
from provisa.profiler.classify import catalogue, judge, kind_of


def _passes(kind_id: str, value: str) -> bool:
    return classify.VALIDATORS[kind_of(kind_id).test](value)


@pytest.mark.parametrize(
    ("kind_id", "valid", "invalid"),
    [
        (
            "guid",
            [
                "123e4567-e89b-12d3-a456-426614174000",
                "123E4567-E89B-12D3-A456-426614174000",
                "{123e4567-e89b-12d3-a456-426614174000}",
                "00000000-0000-0000-0000-000000000000",
            ],
            [
                "{123e4567-e89b-12d3-a456-426614174000",  # an unclosed brace
                "123e4567e89b12d3a456426614174000",  # no hyphens
                "123e4567-e89b-12d3-a456-42661417400",  # eleven in the last group
                "g23e4567-e89b-12d3-a456-426614174000",  # not hexadecimal
            ],
        ),
        (
            "street_name",
            [
                "Main St",
                "Elm Street",
                "Pennsylvania Avenue NW",
                "N Broadway Ave",
                "5th Avenue",
                "Rue de Rivoli",
                "Calle Mayor",
                "Via Roma",
                "ulica Długa",
                "Hauptstraße",
                "Berliner Straße",
                "Keizersgracht",
                "Kongensgade",
            ],
            [
                "123 Main St",  # a house number
                "Hauptstraße 5",
                "hello world",
                "Colgate",  # no street word, and "gate" is not a compound ending
                "Street",  # the street word alone
                "Weg",  # the compound ending alone
            ],
        ),
    ],
)
def test_a_kind_passes_its_forms_and_refuses_the_rest(kind_id, valid, invalid):
    assert [v for v in valid if not _passes(kind_id, v)] == []
    assert [v for v in invalid if _passes(kind_id, v)] == []


def test_the_new_kinds_carry_the_amended_settings():
    guid = kind_of("guid")
    assert (guid.sensitive, guid.mask_preset, guid.term, guid.families) == (
        False,
        None,
        "uuid",
        ("text",),
    )
    assert not kind_of("street_name").sensitive
    for kind_id in ("first_name", "last_name", "full_name", "street_address", "postal_address"):
        kind = kind_of(kind_id)
        assert kind.sensitive and kind.mask_preset is not None, kind_id
    # Free text: a lower share than the identifier kinds' 90%, stated per kind.
    for kind_id in ("first_name", "last_name", "full_name", "street_name", "street_address"):
        assert kind_of(kind_id).threshold < 0.9, kind_id


def test_full_name_is_decided_in_tiers():
    verdict = classify.full_name_verdict
    assert verdict("John Smith") is True  # both names known
    assert verdict("Smith, John") is True  # family name first, then a comma
    assert verdict("Acme Corporation") is False  # an organisation's word decides first
    assert verdict("Acme Inc.") is False
    assert verdict("Main Street") is None  # a street's name too: undecided
    assert verdict("Priya Raghavan") is None  # only one name known: undecided
    assert verdict("pending review") is False  # neither known
    assert verdict("a b c d e") is False  # five words


def _ten(values: list[str]) -> list[str]:
    return (values * (classify.MIN_TESTED // len(values) + 1))[
        : max(classify.MIN_TESTED, len(values))
    ]


def _matched(values: list[str]) -> set[str]:
    return {m.kind.id for m in judge("text", values, catalogue()).matches}


def test_a_column_of_names_that_are_also_words_and_places_is_judged_on_its_share():
    first = _ten(
        ["Rose", "Paris", "Will", "Dakota", "Mary", "John", "Olusegun", "Søren", "Wei", "Ana"]
    )
    assert "first_name" in _matched(first)
    full = _ten(
        [
            "Rose Brown",
            "Paris Hilton",
            "Will Turner",
            "Dakota Johnson",
            "Mary Ann Johnson",
            "Smith, John",
            "Olusegun Obasanjo",
            "Søren Kierkegaard",
            "Wei Zhang",
            "Main Street",  # undecided, inside the share that may fail
        ]
    )
    assert "full_name" in _matched(full)


def test_a_column_of_company_names_is_not_full_names():
    companies = _ten(
        [
            "Acme Corporation",
            "Bank of America",
            "Smith & Sons Ltd",
            "Globex Inc",
            "Initech LLC",
            "Siemens AG",
            "Umbrella Holdings",
            "Wayne Enterprises",
            "Stark Industries",
            "Müller GmbH",
        ]
    )
    assert "full_name" not in _matched(companies)


def test_a_column_of_ordinary_words_is_neither_first_nor_full_names():
    words = _ten(
        [
            "quarterly revenue",
            "analysis",
            "pending review",
            "open ticket",
            "shipped",
            "backordered item",
            "cancelled",
            "refund issued",
            "on hold",
            "delivered",
        ]
    )
    assert not _matched(words) & {"first_name", "full_name", "street_name"}


def test_address_columns_are_told_apart():
    streets = _ten(["Main St", "Elm Street", "Rue de Rivoli", "Hauptstraße", "Via Roma"])
    addresses = _ten(["123 Main St", "12 Rue de Rivoli", "Hauptstraße 5", "Via Roma 10"])
    postal = _ten(["123 Main St, Springfield, IL 62701", "Hauptstraße 5, 10115 Berlin"])
    assert {"street_name"} <= _matched(streets) and "street_address" not in _matched(streets)
    assert "street_address" in _matched(addresses) and "street_name" not in _matched(addresses)
    assert "postal_address" in _matched(postal) and "street_address" not in _matched(postal)


def test_a_guid_column_is_classified_as_an_identifier_and_not_as_a_name():
    guids = _ten([f"{i:08x}-e89b-12d3-a456-426614174000" for i in range(10)])
    assert _matched(guids) == {"guid"}


def test_the_free_text_kinds_give_no_contained_hints():
    """A run of words in a longer text is not a name or an address: those kinds are read from
    whole values only, while the GUID, a pattern kind, is still found inside text."""
    texts = _ten(
        [
            "Ticket opened by John Smith at 123 Main St about 123e4567-e89b-12d3-a456-426614174000",
        ]
    )
    hints = {h.kind.id for h in classify.contained_hints(texts, catalogue())}
    assert "guid" in hints
    assert not hints & {"full_name", "street_name", "street_address", "postal_address"}


def test_the_name_and_street_lists_ship_and_load():
    for name in (
        "given_names",
        "family_names",
        "street_types",
        "street_prefixes",
        "street_endings",
    ):
        listed = classify.reference_list(name)
        assert listed, name
        assert all(v == classify.normalise(v) for v in list(listed)[:1000]), name
    assert {"st", "street", "ave", "avenue", "blvd"} <= classify.reference_list("street_types")
    assert {"rue", "calle", "via"} <= classify.reference_list("street_prefixes")
    # Case folding writes ß as ss: Hauptstraße is held, and looked up, as hauptstrasse.
    assert {"strasse", "gracht", "gade"} <= classify.reference_list("street_endings")
