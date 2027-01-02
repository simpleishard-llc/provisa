# Copyright (c) 2026 Kenneth Stott
# Canary: 214c3786-22c9-4bd6-b5d4-ba5d6a41079b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the text scan links a known record's identifier to that record."""

# Requirements: REQ-2282

from __future__ import annotations

import pytest

pytest.importorskip("spacy")

from provisa.entities.text import patterns as pl
from provisa.entities.text.analyzer import Analyzer
from provisa.entities.text.builtin import BY_KEY, IGNORE
from provisa.entities.text.matcher import Detected
from provisa.entities.text.ner import ADD, TextScanSettings, TypeSetting

LEI = "HWUPKR0MPOU8FGXBT394"
COMPANY = pl.EntityValues(
    name="company",
    rows=(("k_apple", "apple", "Apple Inc."), ("k_ford", "ford motor", "Ford Motor Co")),
    identifiers=(
        ("k_apple", "lei", LEI),
        ("k_apple", "sec_cik", "0000320193"),
        ("k_apple", "us_ein", "94-2404110"),
        ("k_apple", "ticker", "AAPL"),
        ("k_apple", "vat", "IE6388047V"),
        ("k_apple", "email_address", "ir@apple.example"),
        ("k_apple", "duns", "060704780"),
        ("k_ford", "ticker", "F"),
        ("k_ford", "supplier_code", "4417"),
    ),
)
OFF = TextScanSettings({k: TypeSetting(IGNORE) for k in BY_KEY})


def _found(text: str, entity: pl.EntityValues = COMPANY, names=None) -> set[tuple[str, str]]:
    scanned = Analyzer(pl.build([entity], [], []), None, OFF)(text, names)
    return {(m.key.key, m.surface) for m in scanned.mentions}


@pytest.mark.parametrize(
    ("text", "surface"),
    [
        (f"Counterparty {LEI} confirmed.", LEI),
        (f"lei: {LEI.lower()}", LEI.lower()),
        ("Filed under CIK 320193 today", "320193"),
        ("Central Index Key: 0000320193.", "0000320193"),
        ("Their EIN is 94-2404110.", "94-2404110"),
        ("TIN 942404110", "942404110"),
        ("Tax ID number: 94-2404110", "94-2404110"),
        ("Bought (NASDAQ: AAPL) at the open", "AAPL"),
        ("long $AAPL into earnings", "AAPL"),
        ("ticker AAPL", "AAPL"),
        ("invoice IE6388047V, due Friday", "IE6388047V"),
        ("write to ir@apple.example.", "ir@apple.example"),
        ("DUNS 06 070 4780", "06 070 4780"),
    ],
)
def test_an_identifier_links_its_record(text: str, surface: str):
    assert _found(text) == {("k_apple", surface)}


@pytest.mark.parametrize(
    "text",
    [
        "Order 320193 shipped",  # digits alone are an ordinary number
        "call 942404110",
        "AAPL",  # a ticker with nothing naming it
        "the ticker aapl",  # and not in capitals
        "He got an F in maths",
        "Paid $4417 for it",  # a dollar sign names a ticker only
        "CIK 3201935",  # a longer number is another
        f"X{LEI}",
        "EIN 320193",  # another kind's value
    ],
)
def test_what_only_looks_like_one_links_nothing(text: str):
    assert _found(text) == set()


def test_a_one_letter_ticker_links_after_its_exchange():
    assert _found("shares (NYSE: F) fell") == {("k_ford", "F")}


def test_a_kind_the_org_named_goes_by_its_own_name():
    assert _found("supplier code 4417") == {("k_ford", "4417")}


def test_an_identifier_two_records_hold_links_both():
    shared = pl.EntityValues(
        name="company",
        rows=(("a", "a co", "A Co"), ("b", "b co", "B Co")),
        identifiers=(("a", "lei", LEI), ("b", "lei", LEI)),
    )
    assert _found(LEI, shared) == {("a", LEI), ("b", LEI)}


def test_a_tag_narrowed_to_another_entity_finds_none():
    assert _found(f"{LEI}", names=frozenset({"vet"})) == set()
    assert _found(f"{LEI}", names=frozenset({"company"})) == {("k_apple", LEI)}


def test_a_models_guess_on_an_identifier_is_dropped():
    class Guess:
        fingerprint = "g"

        def detect(self, text: str) -> list[Detected]:
            return [Detected(LEI, "ORG", 0.9, (0, len(LEI)))]

    types = {**OFF.types, "organization": TypeSetting(ADD)}
    scanned = Analyzer(pl.build([COMPANY], [], []), Guess(), TextScanSettings(types))(LEI, None)
    assert scanned.proposals == ()


def test_a_changed_identifier_scans_texts_again_and_none_leaves_the_list_as_it_was():
    plain = pl.EntityValues(name="company", rows=COMPANY.rows)
    one = pl.EntityValues(name="company", rows=COMPANY.rows, identifiers=(("k_apple", "lei", LEI),))
    assert pl.build([plain], [], []).fingerprint != pl.build([one], [], []).fingerprint
    listed = pl.build([plain], [], [])
    assert listed.identifiers == ()
