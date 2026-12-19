# Copyright (c) 2026 Kenneth Stott
# Canary: 3ec0e76c-ff28-461c-a7de-855b5f2c416d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-19): every document reader builds the same section tree, taking its
structure from what the author declared, then from consistent heading numbers, then from visual
cues relative to the document's own body text, then from position; a table of contents and a
back-of-book index are left out, and a back glossary stays a section."""

# Requirements: REQ-2389

from __future__ import annotations

from provisa.reference_library import extract
from tests.unit.library_structure_double import Mark, Text, outline_deck, pdf, word, word_field


def _tree(document: extract.Document) -> list[tuple[tuple[str, ...], list[str]]]:
    return [(s.path, s.paragraphs) for s in document.sections]


def _every_word(document: extract.Document) -> str:
    return "\n".join(
        [
            *(h for s in document.sections for h in s.path),
            *(p for s in document.sections for p in s.paragraphs),
        ]
    )


# -- PDF -------------------------------------------------------------------------------------------


def test_a_pdf_with_bookmarks_is_read_by_them_and_a_section_runs_past_a_page_break():
    data = pdf(
        [
            [
                Text("Overview", 700),
                Text("This manual covers client records.", 680),
                Text("Scope", 650),
                Text("It applies to every region.", 630),
            ],
            [
                Text("Retention", 700),
                Text("Records are kept seven years", 680),
                Text("after the account closes.", 667),
            ],
            [Text("Archived records move to cold storage.", 700)],
        ],
        marks=[Mark("Overview", 0, [Mark("Scope", 0)]), Mark("Retention", 1)],
    )
    document = extract.read(data, extract.PDF, "manual.pdf")
    assert _tree(document) == [
        (("Overview",), ["This manual covers client records."]),
        (("Overview", "Scope"), ["It applies to every region."]),
        (
            ("Retention",),
            [
                "Records are kept seven years after the account closes.",
                "Archived records move to cold storage.",
            ],
        ),
    ]
    assert [s.page for s in document.sections] == [1, 1, 2]


def test_a_pdf_without_bookmarks_is_read_by_its_larger_and_bolder_lines_ranked_by_size():
    data = pdf(
        [
            [
                Text("Client Policy", 740, 18, "B"),
                Text("Clients", 700, 14, "B"),
                Text("A Client holds an account with the firm and is reviewed", 680),
                Text("every year by the compliance team.", 668),
                Text("Retention", 630, 14, "B"),
                Text("Records are kept seven years.", 610),
                Text("Exceptions", 580, 12, "B"),
                Text("Litigation holds suspend deletion.", 560),
                Text("1", 40, 9),
            ],
            [Text("Records held for litigation are reviewed quarterly.", 740), Text("2", 40, 9)],
        ]
    )
    document = extract.read(data, extract.PDF, "policy.pdf")
    top = ("Client Policy",)
    assert _tree(document) == [
        (
            (*top, "Clients"),
            [
                "A Client holds an account with the firm and is reviewed every year by the compliance team."
            ],
        ),
        ((*top, "Retention"), ["Records are kept seven years."]),
        (
            (*top, "Retention", "Exceptions"),
            [
                "Litigation holds suspend deletion.",
                "Records held for litigation are reviewed quarterly.",
            ],
        ),
    ]


def test_any_styling_that_sets_a_line_apart_marks_a_heading_and_more_cues_rank_higher():
    data = pdf(
        [
            [
                Text("Overview", 740, 10, "B", colour=(0.1, 0.2, 0.7)),
                Text("The firm keeps records of every client it serves.", 720),
                Text("Terms", 690, 10, "I"),
                Text("A Client holds an account with the firm.", 670),
                Text("Records", 640, 10, "T"),
                Text("Records are kept seven years after closing.", 620),
            ]
        ]
    )
    document = extract.read(data, extract.PDF, "cues.pdf")
    # bold and coloured (two cues) outranks italic and a different font family (one cue each)
    assert [s.path for s in document.sections] == [
        ("Overview",),
        ("Overview", "Terms"),
        ("Overview", "Records"),
    ]


def test_a_uniform_pdf_is_read_by_its_numbered_short_lines_without_its_running_header():
    def page(number: int, lines: list[Text]) -> list[Text]:
        return [Text("ACME CLIENT MANUAL", 760), *lines, Text(f"Page {number}", 40)]

    data = pdf(
        [
            page(
                1,
                [
                    Text("1 Introduction", 700),
                    Text("This manual sets out how client", 680),
                    Text("records are handled.", 667),
                    Text("1.1 Purpose", 630),
                    Text("It explains retention and review.", 610),
                ],
            ),
            page(
                2,
                [
                    Text("2 Retention", 700),
                    Text("Records are kept seven years after", 680),
                    Text("the account closes and are then", 667),
                ],
            ),
            page(
                3,
                [
                    Text("archived for audit.", 700),
                    Text("2.1 Exceptions", 660),
                    Text("Litigation holds suspend deletion.", 640),
                ],
            ),
        ]
    )
    document = extract.read(data, extract.PDF, "manual.pdf")
    assert _tree(document) == [
        (("1 Introduction",), ["This manual sets out how client records are handled."]),
        (("1 Introduction", "1.1 Purpose"), ["It explains retention and review."]),
        (
            ("2 Retention",),
            [
                "Records are kept seven years after the account closes and are then archived for audit."
            ],
        ),
        (("2 Retention", "2.1 Exceptions"), ["Litigation holds suspend deletion."]),
    ]
    assert "ACME" not in _every_word(document) and "Page" not in _every_word(document)


def test_a_uniform_pdf_takes_a_short_line_standing_alone_as_a_heading():
    data = pdf(
        [
            [
                Text("Overview", 720),
                Text("The firm keeps records of every client it serves.", 700),
                Text("Details", 660),
                Text("Records are kept seven years after closing.", 640),
                Text("Reviews happen every year.", 627),
            ]
        ]
    )
    document = extract.read(data, extract.PDF, "short.pdf")
    assert _tree(document) == [
        (("Overview",), ["The firm keeps records of every client it serves."]),
        (("Details",), ["Records are kept seven years after closing. Reviews happen every year."]),
    ]


def test_a_pdf_with_no_structure_keeps_a_section_to_a_page():
    data = pdf(
        [
            [Text("The firm keeps records of every client it serves.", 700)],
            [Text("Records are kept seven years after closing.", 700)],
        ]
    )
    document = extract.read(data, extract.PDF, "plain.pdf")
    assert [(s.page, s.path, s.paragraphs) for s in document.sections] == [
        (1, (), ["The firm keeps records of every client it serves."]),
        (2, (), ["Records are kept seven years after closing."]),
    ]


def test_a_pdfs_table_of_contents_and_index_are_left_out_and_its_glossary_stays():
    data = pdf(
        [
            [
                Text("Contents", 740, 12, "B"),
                Text("1 Introduction .......... 2", 710),
                Text("2 Retention .......... 2", 695),
                Text("Glossary .......... 3", 680),
                Text("Index .......... 3", 665),
            ],
            [
                Text("1 Introduction", 740, 12, "B"),
                Text("This manual sets out how client records are handled.", 720),
                Text("2 Retention", 690, 12, "B"),
                Text("Records are kept seven years.", 670),
            ],
            [
                Text("Glossary", 740, 12, "B"),
                Text("Account: a record a client holds.", 720),
                Text("Index", 680, 12, "B"),
                Text("accounts, 2", 660),
                Text("closing, 2", 646, x=84),
                Text("records, 2-3", 632),
                Text("retention, see records", 618),
            ],
        ]
    )
    document = extract.read(data, extract.PDF, "manual.pdf")
    assert _tree(document) == [
        (("1 Introduction",), ["This manual sets out how client records are handled."]),
        (("2 Retention",), ["Records are kept seven years."]),
        (("Glossary",), ["Account: a record a client holds."]),
    ]
    words = _every_word(document)
    assert "Contents" not in words and "....." not in words and "accounts, 2" not in words


def _leaders(term: str, page: int) -> str:
    return f"{term} {'. ' * 12}{page}"


def test_a_two_column_pdf_index_is_left_out_with_its_letter_headings():
    # an index set in two columns: each line holds an entry (or a letter heading) from each
    # column, merged; an entry too long for its column wraps onto the next line
    def row(y: float, left: str, right: str, size: float = 9, font: str = "R") -> list[Text]:
        return [Text(left, y, size, font), Text(right, y, size, font, x=320)]

    data = pdf(
        [
            [
                Text("Retention", 740, 14, "B"),
                Text("Records are kept seven years after the account closes.", 720),
                Text("Archived records move to cold storage each quarter.", 706),
            ],
            [
                Text("Index", 740, 17, "B"),
                *row(712, "A", "C", 14, "B"),
                *row(698, _leaders("accounts", 1), _leaders("closing", 1)),
                *row(686, _leaders("archives", 1), _leaders("cold storage", 1)),
                Text("audit of records held (by region, by year, by owner)", 674, 9),
                *row(662, _leaders("", 1), _leaders("custody", 1)),
                *row(640, "K", "R", 14, "B"),
                *row(626, _leaders("keeping", 1), _leaders("records", 1)),
                *row(614, _leaders("kept records", 1), _leaders("retention", 1)),
            ],
            [
                *row(740, "S", "Y", 14, "B"),
                *row(726, _leaders("storage", 1), _leaders("years", 1)),
                *row(714, _leaders("suspension", 1), _leaders("yearly review", 1)),
            ],
        ]
    )
    document = extract.read(data, extract.PDF, "manual.pdf")
    assert _tree(document) == [
        (
            ("Retention",),
            [
                "Records are kept seven years after the account closes. "
                "Archived records move to cold storage each quarter."
            ],
        )
    ]


def test_a_pdf_page_of_internal_links_is_a_table_of_contents():
    intro, retention = Text("Introduction", 700), Text("Retention", 680)
    data = pdf(
        [
            [intro, retention],
            [
                Text("Introduction", 740, 12, "B"),
                Text("Client records are handled with care.", 720),
            ],
            [Text("Retention", 740, 12, "B"), Text("Records are kept seven years.", 720)],
        ],
        links=[(0, intro, 1), (0, retention, 2)],
    )
    document = extract.read(data, extract.PDF, "linked.pdf")
    assert _tree(document) == [
        (("Introduction",), ["Client records are handled with care."]),
        (("Retention",), ["Records are kept seven years."]),
    ]


# -- Word ------------------------------------------------------------------------------------------


def test_a_word_documents_toc_and_index_fields_are_left_out():
    def build(document):
        document.add_paragraph("Contents")
        word_field(document, 'TOC \\o "1-3" \\h \\z \\u', ["Introduction\t1", "Retention\t2"])
        document.add_heading("Introduction", 1)
        document.add_paragraph("Client records are handled with care.")
        document.add_heading("Retention", 1)
        document.add_paragraph("Records are kept seven years.")
        word_field(document, 'INDEX \\e "\t" \\c "2"', ["accounts\t1", "retention\t2"])

    document = extract.read(word(build), extract.WORD, "manual.docx")
    assert _tree(document) == [
        (("Introduction",), ["Client records are handled with care."]),
        (("Retention",), ["Records are kept seven years."]),
    ]
    assert "Contents" not in _every_word(document) and "accounts" not in _every_word(document)


def test_a_word_documents_back_glossary_stays_a_section():
    def build(document):
        document.add_heading("Policy", 1)
        document.add_paragraph("Client records are handled with care.")
        document.add_heading("Glossary", 1)
        document.add_paragraph("Account: a record a client holds.")
        document.add_paragraph("Retention: how long records are kept.")

    document = extract.read(word(build), extract.WORD, "policy.docx")
    assert _tree(document)[-1] == (
        ("Glossary",),
        ["Account: a record a client holds.", "Retention: how long records are kept."],
    )


def test_a_word_documents_numbered_paragraphs_are_its_structure_and_a_numbered_list_is_not():
    def build(document):
        for text in (
            "1 Scope",
            "This policy covers client records.",
            "1.1 Clients",
            "A Client holds an account.",
            "1. Call the client",
            "2. Record the call",
            "2 Retention",
            "Records are kept seven years.",
        ):
            document.add_paragraph(text)

    document = extract.read(word(build), extract.WORD, "numbered.docx")
    assert _tree(document) == [
        (("1 Scope",), ["This policy covers client records."]),
        (
            ("1 Scope", "1.1 Clients"),
            ["A Client holds an account.", "1. Call the client", "2. Record the call"],
        ),
        (("2 Retention",), ["Records are kept seven years."]),
    ]


def test_lettered_and_roman_numbering_nests_by_its_scheme():
    def build(document):
        for text in (
            "A. Clients",
            "(a) Onboarding",
            "(i) Checks",
            "Identity is checked.",
            "(ii) Approval",
            "A manager approves.",
            "(b) Reviews",
            "Reviews are yearly.",
            "B. Records",
            "Records are kept.",
        ):
            document.add_paragraph(text)

    document = extract.read(word(build), extract.WORD, "lettered.docx")
    assert [s.path for s in document.sections] == [
        ("A. Clients", "(a) Onboarding", "(i) Checks"),
        ("A. Clients", "(a) Onboarding", "(ii) Approval"),
        ("A. Clients", "(b) Reviews"),
        ("B. Records",),
    ]


# -- Markdown and HTML -----------------------------------------------------------------------------


def test_markdown_numbered_paragraphs_nest_by_their_depth():
    text = b"1 Scope\n\nCovers clients.\n\n1.1 Clients\n\nA Client holds an account.\n\n2 Retention\n\nSeven years.\n"
    document = extract.read(text, extract.MARKDOWN, "n.md")
    assert [s.path for s in document.sections] == [
        ("1 Scope",),
        ("1 Scope", "1.1 Clients"),
        ("2 Retention",),
    ]


def test_html_numbered_paragraphs_nest_and_a_list_is_not_structure():
    html = (
        b"<p>1 Scope</p><p>Covers clients.</p><p>1.1 Clients</p><ol><li>1 Call</li><li>2 Record</li></ol>"
        b"<p>2 Retention</p><p>Seven years.</p>"
    )
    document = extract.read(html, extract.HTML, "n.html")
    assert _tree(document) == [
        (("1 Scope",), ["Covers clients."]),
        (("1 Scope", "1.1 Clients"), ["1 Call", "2 Record"]),
        (("2 Retention",), ["Seven years."]),
    ]


def test_a_markdown_contents_section_is_left_out():
    text = b"# Manual\n\n## Contents\n\n- [Scope](#scope)\n- [Retention](#retention)\n\n## Scope\n\nCovers clients.\n"
    document = extract.read(text, extract.MARKDOWN, "m.md")
    assert _tree(document) == [(("Manual", "Scope"), ["Covers clients."])]


# -- plain text --------------------------------------------------------------------------------------

MANUAL_TXT = b"""CLIENT MANUAL
=============

Contents

1 Introduction ........ 1
2 Retention ........... 1
Glossary .............. 2
Index ................. 2

1 Introduction

This manual sets out how client
records are handled.

1.1 Purpose

It explains retention.

2 Retention

Records are kept seven years.

Exceptions:
    Litigation holds suspend deletion.
    Regulators may extend the period.

GLOSSARY

Account: a record a client holds.

Index

accounts, 1
records, 1-2
retention, see records
"""


def test_plain_text_is_read_like_a_pdf_by_numbers_and_the_cues_it_carries():
    document = extract.read(MANUAL_TXT, extract.PLAIN, "manual.txt")
    top = ("CLIENT MANUAL",)
    assert _tree(document) == [
        ((*top, "1 Introduction"), ["This manual sets out how client records are handled."]),
        ((*top, "1 Introduction", "1.1 Purpose"), ["It explains retention."]),
        ((*top, "2 Retention"), ["Records are kept seven years."]),
        (
            (*top, "2 Retention", "Exceptions"),
            ["Litigation holds suspend deletion. Regulators may extend the period."],
        ),
        ((*top, "GLOSSARY"), ["Account: a record a client holds."]),
    ]
    words = _every_word(document)
    assert "Contents" not in words and "accounts, 1" not in words and "...." not in words


def test_plain_text_headings_underlined_by_equals_and_dashes_nest():
    text = b"Manual\n======\n\nRead this first.\n\nScope\n-----\n\nCovers clients.\n\nRetention\n---------\n\nSeven years.\n"
    document = extract.read(text, extract.PLAIN, "m.txt")
    assert _tree(document) == [
        (("Manual",), ["Read this first."]),
        (("Manual", "Scope"), ["Covers clients."]),
        (("Manual", "Retention"), ["Seven years."]),
    ]


def test_plain_text_articles_and_sections_nest():
    text = b"""Article I Definitions

Section 1 Terms

(a) Client

A client holds an account.

(b) Account

An account records holdings.

Article II Retention

Section 1 Periods

Records are kept seven years.
"""
    document = extract.read(text, extract.PLAIN, "a.txt")
    assert [s.path for s in document.sections] == [
        ("Article I Definitions", "Section 1 Terms", "(a) Client"),
        ("Article I Definitions", "Section 1 Terms", "(b) Account"),
        ("Article II Retention", "Section 1 Periods"),
    ]


def test_an_index_of_page_references_without_a_heading_is_left_out():
    text = b"""Retention

Records are kept seven years after closing.

accounts, 1, 4
  closing, 4
audits, 2-3
records, 1, 5
retention, see records
reviews, 3
"""
    document = extract.read(text, extract.PLAIN, "i.txt")
    assert _tree(document) == [(("Retention",), ["Records are kept seven years after closing."])]


# -- PowerPoint --------------------------------------------------------------------------------------


def test_a_deck_is_read_by_its_subtitle_outline_levels_and_bold_text_boxes():
    document = extract.read(outline_deck(), extract.POWERPOINT, "deck.pptx")
    assert [(s.path, s.page, s.paragraphs) for s in document.sections] == [
        (("Client deck", "Policy overview 2026"), 1, ["Prepared for the board."]),
        (("Retention", "Records"), 2, ["Kept seven years", "Archived after closing"]),
        (("Retention", "Logs"), 2, ["Kept one year"]),
        (("Retention", "Notes"), 2, ["Mention the audit."]),
        (("Exceptions", "Litigation holds"), 3, ["Deletion is suspended while a hold stands."]),
        (
            ("Exceptions", "Regulator requests"),
            3,
            [
                "A regulator may extend the period.",
                "Requests are logged.",
                "Region | Limit\nRegion: EU · Limit: 500",
            ],
        ),
        (("Slide 4",), 4, ["See the retention schedule."]),
    ]
