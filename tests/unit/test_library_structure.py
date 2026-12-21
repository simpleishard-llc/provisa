# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7a3e-9b14-4f6a-8e52-c71f0a6b2d98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389: what a library document keeps of its structure -- each section and passage its full
heading path, each passage its parent and whether it continues the one before, each table row its
column names -- and where a citation and a search hit show it."""

# Requirements: REQ-2389

from __future__ import annotations

import io
import re

import pytest
from sqlalchemy import insert, text, update

from provisa.api import _meta_views
from provisa.core.schema_org import domains, reference_citations, reference_passages, sources
from provisa.reference_library import citations, extract, library, retrieve, store
from provisa.reference_library.passages import LIMIT, TAIL, cut
from tests.unit.library_sections_double import caller_library

SCHEMA = "org_default"

# -- the heading path (5) ------------------------------------------------------------------------

MANUAL = b"""# Manual

Read this first.

## Part A

### Scope

Covers clients.

## Part B

### Scope

Covers suppliers.
"""


def _paths(document: extract.Document) -> list[tuple[str, ...]]:
    return [s.path for s in document.sections]


MANUAL_PATHS = [
    ("Manual",),
    ("Manual", "Part A", "Scope"),
    ("Manual", "Part B", "Scope"),
]


def test_markdown_sections_keep_their_heading_path():
    assert _paths(extract.read(MANUAL, extract.MARKDOWN, "m.md")) == MANUAL_PATHS


def test_html_sections_keep_their_heading_path():
    html = (
        b"<h1>Manual</h1><p>Read this first.</p><h2>Part A</h2><h3>Scope</h3><p>Covers clients.</p>"
        b"<h2>Part B</h2><h3>Scope</h3><p>Covers suppliers.</p>"
    )
    assert _paths(extract.read(html, extract.HTML, "m.html")) == MANUAL_PATHS


def _word(build) -> extract.Document:
    import docx

    word = docx.Document()
    build(word)
    data = io.BytesIO()
    word.save(data)
    return extract.read(data.getvalue(), extract.WORD, "m.docx")


def test_word_sections_keep_their_heading_path():
    def build(word):
        for level, heading, body in (
            (1, "Manual", "Read this first."),
            (2, "Part A", None),
            (3, "Scope", "Covers clients."),
            (2, "Part B", None),
            (3, "Scope", "Covers suppliers."),
        ):
            word.add_heading(heading, level)
            if body:
                word.add_paragraph(body)

    assert _paths(_word(build)) == MANUAL_PATHS


def test_ecfr_sections_keep_the_divisions_they_sit_in_and_a_definition_its_term():
    xml = b"""<DIV5><HEAD>PART 1010</HEAD><DIV6><HEAD>Subpart A</HEAD>
    <DIV8><HEAD>1010.100 Definitions.</HEAD><P>As used here:</P>
    <P>(a) <I>Currency.</I> Coin and paper money.</P></DIV8></DIV6></DIV5>"""
    document = extract.read(xml, extract.XML, "t.xml")
    within = ("PART 1010", "Subpart A", "1010.100 Definitions.")
    assert _paths(document) == [within, (*within, "(a) Currency")]
    # the heading a citation names is as it was
    assert document.sections[1].heading == "1010.100 Definitions — (a) Currency"


def test_a_comment_in_a_fenced_code_block_is_no_heading():
    document = extract.read(
        b"# Setup\n\n```sh\n# install\n```\n\n## Next\n\nRun it.\n", extract.MARKDOWN, "s.md"
    )
    assert _paths(document) == [("Setup",), ("Setup", "Next")]


def test_a_path_names_its_document_once():
    assert store.path_in_document("Manual", "Manual > Part A") == "Manual > Part A"
    assert store.path_in_document("Manual", "Part A > Scope") == "Manual > Part A > Scope"
    assert store.path_in_document("Manual", None) == "Manual"


# -- a passage's parent and continuation (6, 8) --------------------------------------------------


def test_a_passage_knows_the_first_passage_of_the_section_above_its_own():
    passages = cut(extract.read(MANUAL, extract.MARKDOWN, "m.md"))
    # Part A and Part B hold no text of their own, so each Scope sits under the manual's opening
    assert [(p.path[-1], p.parent) for p in passages] == [
        ("Manual", None),
        ("Scope", 0),
        ("Scope", 0),
    ]


def _cut(*paragraphs: str):
    return cut(extract.Document(None, [extract.Section("A", None, list(paragraphs), ("A",))]))


def test_a_passage_cut_from_a_long_paragraph_continues_the_one_before():
    long = " ".join(f"Sentence {i} is about settlement terms." for i in range(120))
    passages = _cut("Opening.", long, "Closing paragraph.")
    # the paragraph's last piece has room for the paragraph after it
    assert [p.continues for p in passages] == [False, False, True, True, True]
    assert " ".join(p.text for p in passages[1:]) == f"{long}\n\nClosing paragraph."


def test_a_tiny_tail_joins_the_piece_before_it():
    sentence = "x" * 99 + "."
    body = " ".join([sentence] * (LIMIT // 101))
    passages = _cut(f"{body} {sentence[-40:]} Tail here.")
    assert len(passages) == 1
    assert passages[0].text.endswith("Tail here.") and len(passages[0].text) <= LIMIT + 1 + TAIL


def test_a_sentence_longer_than_a_passage_is_cut_between_its_words():
    sentence = " ".join(f"word{i}" for i in range(600))
    passages = _cut(sentence)
    assert len(passages) > 1 and all(p.continues for p in passages[1:])
    assert " ".join(p.text for p in passages) == sentence


# -- a table is one passage, its header with its rows, each row keeping its column names (9) -------
# (REQ-2389, amended 2026-12-19: a table is its own passage with its header)

TABLE = "Region | Limit\nRegion: EU · Limit: 500\nRegion: US · Limit: 250"


def test_a_markdown_table_is_one_paragraph_of_its_header_and_labelled_rows():
    document = extract.read(
        b"# Limits\nBy region:\n| Region | Limit |\n|---|--:|\n| EU | 500 |\n| US | 250 |\nEnd.\n",
        extract.MARKDOWN,
        "l.md",
    )
    assert document.sections[0].paragraphs == ["By region:", TABLE, "End."]
    # its own passage: the short paragraphs around it are not gathered into it
    assert [p.text for p in cut(document)] == ["By region:", TABLE, "End."]


def test_an_html_table_is_one_paragraph_of_its_header_and_labelled_rows():
    html = (
        b"<h1>Limits</h1><p>By region:</p><table><tr><th>Region</th><th>Limit</th></tr>"
        b"<tr><td>EU</td><td>500</td></tr><tr><td>US</td><td>250</td></tr></table><p>End.</p>"
    )
    document = extract.read(html, extract.HTML, "l.html")
    assert document.sections[0].paragraphs == ["By region:", TABLE, "End."]
    assert [p.text for p in cut(document)] == ["By region:", TABLE, "End."]


def test_an_html_tables_spanning_cells_label_and_stand_in_each_row_they_cover():
    html = (
        b"<table><caption>Limits</caption><thead><tr><th rowspan=2>Region</th>"
        b"<th colspan=2>2026</th></tr><tr><th>Q1</th><th>Q2</th></tr></thead><tbody>"
        b"<tr><td rowspan=2>EU</td><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr>"
        b"<tr><td colspan=3>All figures in EUR</td></tr></tbody></table>"
    )
    assert extract.read(html, extract.HTML, "l.html").sections[0].paragraphs == [
        "Limits\n"
        "Region | 2026 Q1 | 2026 Q2\n"
        "Region: EU · 2026 Q1: 1 · 2026 Q2: 2\n"
        "Region: EU · 2026 Q1: 3 · 2026 Q2: 4\n"
        "All figures in EUR"
    ]


def test_an_html_table_with_no_header_row_gives_its_values():
    html = b"<table><tr><td>EU</td><td>500</td></tr><tr><td>US</td><td>250</td></tr></table>"
    paragraphs = extract.read(html, extract.HTML, "l.html").sections[0].paragraphs
    assert paragraphs == ["EU | 500\nUS | 250"]


def _fill(table, rows):
    for row, values in zip(table.rows, rows, strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value


def test_a_word_table_is_one_paragraph_of_its_header_and_labelled_rows():
    def build(word):
        word.add_heading("Limits", 1)
        word.add_paragraph("By region:")
        _fill(word.add_table(3, 2), [["Region", "Limit"], ["EU", "500"], ["US", "250"]])
        word.add_paragraph("End.")

    document = _word(build)
    assert document.sections[0].paragraphs == ["By region:", TABLE, "End."]
    assert [p.text for p in cut(document)] == ["By region:", TABLE, "End."]


def test_a_word_table_said_to_have_no_header_row_gives_its_values():
    from docx.oxml.ns import qn

    def build(word):
        table = word.add_table(2, 2)
        _fill(table, [["Owner", "Legal"], ["Reviewer", "Risk"]])
        look = table._tbl.tblPr.find(qn("w:tblLook"))
        look.set(qn("w:firstRow"), "0")

    assert _word(build).sections[0].paragraphs == ["Owner | Legal\nReviewer | Risk"]


def test_a_pdf_table_is_one_paragraph_of_its_bold_header_and_labelled_rows():
    from tests.unit.library_structure_double import Text, pdf

    data = pdf(
        [
            [
                Text("Limits", 740, 14, "B"),
                Text("The limits below apply to every client account we hold.", 712),
                Text("Region", 690, font="B"),
                Text("Limit", 690, font="B", x=250),
                Text("EU", 676),
                Text("500", 676, x=250),
                Text("US", 662),
                Text("250", 662, x=250),
                Text("They are reviewed each year by the compliance team.", 634),
            ]
        ]
    )
    document = extract.read(data, extract.PDF, "l.pdf")
    assert [(s.path, s.paragraphs) for s in document.sections] == [
        (
            ("Limits",),
            [
                "The limits below apply to every client account we hold.",
                TABLE,
                "They are reviewed each year by the compliance team.",
            ],
        )
    ]
    assert [p.text for p in cut(document)] == document.sections[0].paragraphs


def test_a_pdf_page_set_in_two_columns_of_prose_holds_no_table():
    from tests.unit.library_structure_double import Text, pdf

    left = [
        "Records are kept for seven years after the account closes for good.",
        "Archived records move to cold storage at the end of each quarter.",
        "A litigation hold suspends deletion until counsel lifts it in writing.",
        "Requests from a regulator are logged and answered within ten days.",
    ]
    right = [
        "Each client is reviewed once a year by the compliance team on site.",
        "A review that finds a gap opens a remediation plan with a deadline.",
        "Plans are tracked to closure and reported to the board every month.",
        "Exceptions need the written approval of the chief risk officer first.",
    ]
    lines = [
        Text(words, 700 - 14 * k, 9, x=x)
        for k, pair in enumerate(zip(left, right))
        for words, x in zip(pair, (40, 320))
    ]
    document = extract.read(pdf([lines]), extract.PDF, "columns.pdf")
    assert not any(isinstance(p, extract.Table) for s in document.sections for p in s.paragraphs)


def test_an_ecfr_table_is_one_paragraph_of_its_header_and_labelled_rows():
    xml = b"""<DIV8><HEAD>Limits</HEAD><GPOTABLE><BOXHD><CHED H="1">Region</CHED>
    <CHED H="1">Limit</CHED></BOXHD><ROW><ENT>EU</ENT><ENT>500</ENT></ROW>
    <ROW><ENT>US</ENT><ENT>250</ENT></ROW></GPOTABLE>
    <DIV class="gpotbl_div"><TABLE><TR><TH>Region</TH><TH>Limit</TH></TR>
    <TR><TD>EU</TD><TD>500</TD></TR><TR><TD>US</TD><TD>250</TD></TR></TABLE></DIV></DIV8>"""
    assert extract.read(xml, extract.XML, "t.xml").sections[0].paragraphs == [TABLE, TABLE]


def test_a_table_longer_than_a_passage_is_cut_between_its_rows_each_part_with_its_header():
    rows = "".join(f"| Region {i} | {i} |\n" for i in range(120))
    document = extract.read(
        f"# Limits\n\n| Region | Limit |\n|---|---|\n{rows}".encode(), extract.MARKDOWN, "l.md"
    )
    passages = cut(document)
    assert len(passages) > 1
    assert [p.continues for p in passages] == [False] + [True] * (len(passages) - 1)
    written = []
    for passage in passages:
        assert len(passage.text) <= LIMIT
        header, *held = passage.text.split("\n")
        assert header == "Region | Limit" and held
        for row in held:
            assert re.fullmatch(r"Region: Region \d+ · Limit: \d+", row)
        written.extend(held)
    assert written == [f"Region: Region {i} · Limit: {i}" for i in range(120)]


# -- held, cited and searched --------------------------------------------------------------------

VOCABULARY = ("client", "supplier", "read", "cover")


async def _embed(texts: list[str]) -> list[list[float]]:
    return [[float(t.lower().count(v)) + 0.01 for v in VOCABULARY] for t in texts]


EMBEDDER = library.Embedder(model="test-embed", embed=_embed)


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
        c.execute(insert(sources).values(id="pg", type="postgresql"))
        c.exec_driver_sql(_meta_views._library_sections_sql())
    return control_plane.org()


async def _add(db, conn, data: bytes = MANUAL, name: str = "manual.md") -> int:
    return await library.add(
        conn,
        library.file_content(name, data),
        source_kind=store.FILE,
        domains=["sales"],
        status=store.KEPT,
        added_by="alice",
        model_db=db,
    )


async def _sections(conn, document_id: int) -> list:
    return (
        await conn.execute_core(
            text(
                "SELECT id, heading, heading_path, parent_id, previous_id, next_id, body, "
                "content_sha256 FROM library_sections WHERE document_id = :d ORDER BY ordinal"
            ).bindparams(d=document_id)
        )
    ).fetchall()


async def test_the_sections_table_holds_each_sections_path_parent_and_neighbours(db):
    async with db.acquire() as conn:
        d = await _add(db, conn)
        rows = await _sections(conn, d)
    assert [tuple(r)[1:6] for r in rows] == [
        ("Manual", "Manual", None, None, f"{d}:1"),
        ("Scope", "Manual > Part A > Scope", f"{d}:0", f"{d}:0", f"{d}:2"),
        ("Scope", "Manual > Part B > Scope", f"{d}:0", f"{d}:1", None),
    ]


async def test_a_paragraph_cut_into_passages_is_one_paragraph_of_its_sections_text(db):
    long = " ".join(f"Sentence {i} is about settlement terms." for i in range(120))
    async with db.acquire() as conn:
        d = await _add(db, conn, f"# Terms\n\nOpening.\n\n{long}\n\nClosing.\n".encode())
        (row,) = await _sections(conn, d)
        assert len(await store.passages(conn, d)) > 2
    assert row.body == f"Opening.\n\n{long}\n\nClosing."
    assert row.content_sha256 == citations.text_hash(row.body)


async def test_a_document_read_before_paths_were_kept_is_held_as_it_was(db):
    """Its sections keep their ids, text and fingerprints -- so nothing is embedded again -- and
    its path is the heading it has."""
    async with db.acquire() as conn:
        d = await _add(db, conn, b"# Terms\n\nOne.\n\n## Scope\n\nTwo.\n")
        before = await _sections(conn, d)
        await conn.execute_core(
            update(reference_passages).values(heading_path=None, parent_ordinal=None)
        )
        after = await _sections(conn, d)
        held = await store.passages(conn, d)
    assert [(r.id, r.body, r.content_sha256) for r in after] == [
        (r.id, r.body, r.content_sha256) for r in before
    ]
    assert [(r.heading_path, r.parent_id) for r in after] == [("Terms", None), ("Scope", None)]
    assert [p.heading_path for p in held] == ["Terms", "Scope"]


async def _cite(conn, document_id: int, heading: str) -> citations.Citation:
    return await citations.cite(
        conn, citations.TAG, "pii", "", citations.Place(document_id, heading), "alice"
    )


async def test_a_citation_shows_its_sections_full_path(db):
    async with db.acquire() as conn:
        d = await _add(
            db, conn, MANUAL.replace(b"## Part B", b"## Part B\n\n### Terms\n\nNet 30.\n")
        )
        assert (await _cite(conn, d, "Terms")).heading_path == "Manual > Part B > Terms"
        # a heading under two others is cited, and shown, under both
        assert (
            await _cite(conn, d, "Scope")
        ).heading_path == "Manual > Part A > Scope; Manual > Part B > Scope"
        page = await citations.cite(conn, citations.TAG, "pii", "", citations.Place(d), "alice")
        assert page.heading_path is None


async def test_the_same_content_read_again_keeps_its_current_citations(db):
    """The reader writes a table's rows otherwise than it did; the document did not change."""
    table = b"# Limits\n\n| Region | Limit |\n|---|---|\n| EU | 500 |\n"
    async with db.acquire() as conn:
        d = await _add(db, conn, table)
        # as an earlier reader held the section, and the section cited then
        await conn.execute_core(
            update(reference_passages).values(text="| Region | Limit | |---|---| | EU | 500 |")
        )
        cited = await _cite(conn, d, "Limits")
        await conn.execute_core(
            insert(reference_citations).values(
                citer_kind="tag",
                tag_id="finance",
                document_id=d,
                document_title="Limits",
                document_source="manual.md",
                section_heading="Limits",
                cite_key=citations.citation_key(cited),
                text_sha256="of an earlier version",
            )
        )
        await library.new_version(conn, d, library.file_content("manual.md", table), model_db=db)
        assert [p.text for p in await store.passages(conn, d)] == [
            "Region | Limit\nRegion: EU · Limit: 500"
        ]
        states = {c.tag_id: c.state for c in await citations.citing(conn, d)}
        assert states == {"pii": citations.CURRENT, "finance": citations.DRIFTED}

        await library.new_version(
            conn,
            d,
            library.file_content("manual.md", table.replace(b"500", b"700")),
            model_db=db,
        )
        states = {c.tag_id: c.state for c in await citations.citing(conn, d)}
        assert states == {"pii": citations.DRIFTED, "finance": citations.DRIFTED}


async def test_a_search_hit_carries_its_path_and_brings_the_section_above_it(db):
    async with db.acquire() as conn:
        d = await _add(db, conn)
        held = await caller_library(conn, None, EMBEDDER)
        found = await retrieve.retrieve_with_neighbours(
            conn, "Which supplier?", held, None, EMBEDDER, k=1, budget=3
        )
    assert [(c.document_id, c.path, c.parent, c.reached) for c in found] == [
        (d, "Manual > Part B > Scope", 0, retrieve.NEAREST_QUESTION),
        (d, "Manual > Part A > Scope", 0, "before passage 2 in 'Manual'"),
        (d, "Manual", None, "above passage 2 in 'Manual'"),
    ]
    assert found[0].as_dict()["path"] == "Manual > Part B > Scope"


async def test_a_scan_keeps_the_path_of_each_passage_it_cites():
    from provisa.term_finding import scan

    mention = scan.Mention(
        id=0,
        passage=1,
        name="client",
        category=scan.CATEGORIES[0],
        sense="",
        quote="Covers clients.",
        explicit=False,
        variants=(),
    )
    group = scan.Group(
        name="client", sense="", mentions=(0,), variants=(), conflicts=(), definition=None, uses=()
    )
    at = scan.Passage(1, "Scope", None, "Covers clients.", heading_path="Manual > Part A > Scope")
    (found,) = scan.candidates([group], [mention], {1: at})
    assert found.passages[0]["heading_path"] == "Manual > Part A > Scope"
