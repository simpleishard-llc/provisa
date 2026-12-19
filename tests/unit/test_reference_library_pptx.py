# Copyright (c) 2026 Kenneth Stott
# Canary: 3d9a7c21-8e4f-4b6a-a0d2-71c5e9f4b812
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-19): the library reads PowerPoint (.pptx) documents -- each slide a
section, its title the heading, its text frames, tables and speaker notes the passages -- and gives
a deck's hyperlinks to the Crawler."""

# Requirements: REQ-2389

from __future__ import annotations

import pytest

from provisa.reference_library import extract
from provisa.reference_library.passages import cut
from tests.unit.library_documents_double import deck


def test_a_pptx_file_is_a_document_the_library_reads():
    assert extract.media_type_of_name("Client Deck.PPTX") == extract.POWERPOINT
    assert extract.POWERPOINT in extract.READABLE
    media, _ = extract.media_type_of_response(
        "application/vnd.openxmlformats-officedocument.presentationml.presentation", "x"
    )
    assert media == extract.POWERPOINT


def test_a_deck_is_read_a_slide_to_a_section_with_its_tables_and_notes():
    document = extract.read(deck(), extract.POWERPOINT, "client.pptx")
    assert document.title == "Client deck"
    # REQ-2389 (amended 2026-12-19): speaker notes are a Notes subsection of their slide, and a
    # slide with no title is headed Slide N
    assert [(s.heading, s.page, s.path, s.paragraphs) for s in document.sections] == [
        (
            "Client policy",
            1,
            ("Client policy",),
            ["A Client holds an account.", "Accounts are reviewed yearly."],
        ),
        ("Notes", 1, ("Client policy", "Notes"), ["Mention the review cadence."]),
        (
            "Retention limits",
            2,
            ("Retention limits",),
            ["Region | Limit\nRegion: EU · Limit: 500\nRegion: US · Limit: 250"],
        ),
        ("Slide 3", 3, ("Slide 3",), ["See the retention schedule."]),
    ]
    assert [p.section for p in cut(document)] == [
        "Client policy",
        "Notes",
        "Retention limits",
        "Slide 3",
    ]


def test_a_deck_gives_its_slide_hyperlinks_to_the_crawler():
    data = deck("https://example.com/retention.html")
    assert extract.links(data, extract.POWERPOINT, "client.pptx") == [
        "https://example.com/retention.html"
    ]


def test_a_pptx_file_that_is_not_one_is_refused_by_name():
    with pytest.raises(extract.UnreadableDocument, match="'x.pptx' is not a PowerPoint deck"):
        extract.read(b"not a deck", extract.POWERPOINT, "x.pptx")
