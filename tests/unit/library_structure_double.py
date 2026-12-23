# Copyright (c) 2026 Kenneth Stott
# Canary: ff926039-b938-4293-b88e-c26a7fd0ce78
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Documents built in memory to test how the library finds a document's structure (REQ-2389,
amended 2026-12-19): PDFs laid out line by line (fonts, sizes, colours, positions, bookmarks and
pages of internal links), Word documents holding table of contents and index fields, and a deck
with a subtitle, outline levels and bold text boxes."""

# Requirements: REQ-2389

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass, field

#: The fonts a fixture line may be set in, by the key it names.
FONTS = {
    "R": "Helvetica",
    "B": "Helvetica-Bold",
    "I": "Helvetica-Oblique",
    "T": "Times-Roman",
}


@dataclass(frozen=True)
class Text:
    """One line of a PDF page: its text at height ``y`` (points from the page's foot)."""

    text: str
    y: float
    size: float = 10
    font: str = "R"
    x: float = 72
    colour: tuple[float, float, float] = (0, 0, 0)


@dataclass
class Mark:
    """A bookmark: its title, the page it opens (from 0) and the bookmarks under it."""

    title: str
    page: int
    under: list[Mark] = field(default_factory=list)


def _escaped(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf(
    pages: Sequence[Sequence[Text]],
    *,
    title: str | None = None,
    marks: Sequence[Mark] = (),
    links: Sequence[tuple[int, Text, int]] = (),
) -> bytes:
    """A PDF of ``pages``, each its lines as laid out; ``marks`` are its bookmarks, and each of
    ``links`` (page, line, target page) an internal link over that line to the target page."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link

    fonts = " ".join(f"/F{key} {3 + i} 0 R" for i, key in enumerate(FONTS))
    first_page = 3 + len(FONTS)
    objects = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{first_page + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    objects.extend(
        f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} >>" for name in FONTS.values()
    )
    for i, lines in enumerate(pages):
        stream = "\n".join(
            f"BT {' '.join(str(c) for c in line.colour)} rg /F{line.font} {line.size} Tf "
            f"{line.x} {line.y} Td ({_escaped(line.text)}) Tj ET"
            for line in lines
        )
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << {fonts} >> >> /Contents {first_page + 1 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    info = len(objects) + 1
    objects.append(f"<< /Title ({_escaped(title)}) >>" if title else "<< >>")
    raw = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(raw))
        raw += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(raw)
    raw += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    raw += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    raw += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {info} 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    if not marks and not links:
        return raw
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(raw)))

    def add(mark: Mark, parent=None) -> None:
        item = writer.add_outline_item(title=mark.title, page_number=mark.page, parent=parent)
        for inner in mark.under:
            add(inner, item)

    for mark in marks:
        add(mark)
    for page, line, target in links:
        rect = (line.x, line.y - 2, line.x + 400, line.y + line.size)
        writer.add_annotation(page, Link(rect=rect, target_page_index=target))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def word(build) -> bytes:
    """A Word document ``build`` writes into (python-docx's ``Document``)."""
    import docx

    document = docx.Document()
    build(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def word_field(document, instruction: str, results: Sequence[str]) -> None:
    """A Word field (``TOC`` or ``INDEX``) whose shown result is ``results``, a paragraph each, as
    Word writes one: its begin, instruction and separator in the first paragraph, its end in the
    last."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def char(paragraph, kind: str) -> None:
        run = paragraph.add_run()
        mark = OxmlElement("w:fldChar")
        mark.set(qn("w:fldCharType"), kind)
        run._r.append(mark)

    for number, text in enumerate(results):
        paragraph = document.add_paragraph()
        if number == 0:
            char(paragraph, "begin")
            run = paragraph.add_run()
            code = OxmlElement("w:instrText")
            code.set(qn("xml:space"), "preserve")
            code.text = f" {instruction} "
            run._r.append(code)
            char(paragraph, "separate")
        paragraph.add_run(text)
        if number == len(results) - 1:
            char(paragraph, "end")


def outline_deck() -> bytes:
    """A four-slide deck: a title slide with a subtitle and a line of text, a slide of bullets in
    two outline levels with speaker notes, a slide of text boxes added out of reading order --
    two bold, larger ones heading the rest -- and a table, and a slide with no title."""
    from pptx import Presentation
    from pptx.util import Inches, Pt

    show = Presentation()
    show.core_properties.title = "Client deck"

    cover = show.slides.add_slide(show.slide_layouts[0])  # Title Slide
    assert cover.shapes.title is not None
    cover.shapes.title.text = "Client deck"
    cover.placeholders[1].text_frame.text = "Policy overview 2026"
    note = cover.shapes.add_textbox(Inches(1), Inches(6.5), Inches(8), Inches(0.5)).text_frame
    note.text = "Prepared for the board."

    bullets = show.slides.add_slide(show.slide_layouts[1])  # Title and Content
    assert bullets.shapes.title is not None
    bullets.shapes.title.text = "Retention"
    frame = bullets.placeholders[1].text_frame
    for number, (level, text) in enumerate(
        [
            (0, "Records"),
            (1, "Kept seven years"),
            (1, "Archived after closing"),
            (0, "Logs"),
            (1, "Kept one year"),
        ]
    ):
        paragraph = frame.paragraphs[0] if number == 0 else frame.add_paragraph()
        paragraph.text = text
        paragraph.level = level
    bullets.notes_slide.notes_text_frame.text = "Mention the audit."

    boxes = show.slides.add_slide(show.slide_layouts[5])  # Title Only
    assert boxes.shapes.title is not None
    boxes.shapes.title.text = "Exceptions"

    def box(top: float, left: float, text: str, size: int, bold: bool) -> None:
        shape = boxes.shapes.add_textbox(Inches(left), Inches(top), Inches(4), Inches(0.5))
        run = shape.text_frame.paragraphs[0].add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold

    # added out of reading order: the later boxes first, the right one before the left
    box(4.0, 1, "Regulator requests", 24, True)
    box(4.6, 5, "Requests are logged.", 14, False)
    box(4.6, 1, "A regulator may extend the period.", 14, False)
    box(2.0, 1, "Litigation holds", 24, True)
    box(2.6, 1, "Deletion is suspended while a hold stands.", 14, False)
    table = boxes.shapes.add_table(2, 2, Inches(1), Inches(5.5), Inches(6), Inches(1)).table
    for r, row in enumerate([("Region", "Limit"), ("EU", "500")]):
        for c, text in enumerate(row):
            table.cell(r, c).text = text

    blank = show.slides.add_slide(show.slide_layouts[6])  # Blank
    blank.shapes.add_textbox(
        Inches(1), Inches(1), Inches(6), Inches(1)
    ).text_frame.text = "See the retention schedule."

    out = io.BytesIO()
    show.save(out)
    return out.getvalue()
