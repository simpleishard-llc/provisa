# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0e3f4c-2a51-4d8e-9c17-5f3a8d2e7b40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Small library documents built in memory for the reference library's tests (REQ-2389): a
PowerPoint deck with slides, a table, speaker notes and a hyperlink, and a PDF with a text layer
and a link annotation."""

# Requirements: REQ-2389

from __future__ import annotations

import io


def deck(link: str = "https://example.com/retention.html") -> bytes:
    """A three-slide deck titled ``Client deck``: a titled slide of two bullets with speaker
    notes, a titled slide holding a Region/Limit table, and an untitled slide whose one text box
    links to ``link``."""
    from pptx import Presentation
    from pptx.util import Inches

    show = Presentation()
    show.core_properties.title = "Client deck"

    first = show.slides.add_slide(show.slide_layouts[1])  # Title and Content
    assert first.shapes.title is not None
    first.shapes.title.text = "Client policy"
    body = first.placeholders[1].text_frame
    body.text = "A Client holds an account."
    body.add_paragraph().text = "Accounts are reviewed yearly."
    first.notes_slide.notes_text_frame.text = "Mention the review cadence."

    second = show.slides.add_slide(show.slide_layouts[5])  # Title Only
    assert second.shapes.title is not None
    second.shapes.title.text = "Retention limits"
    table = second.shapes.add_table(3, 2, Inches(1), Inches(2), Inches(6), Inches(2)).table
    for r, row in enumerate([("Region", "Limit"), ("EU", "500"), ("US", "250")]):
        for c, text in enumerate(row):
            table.cell(r, c).text = text

    third = show.slides.add_slide(show.slide_layouts[6])  # Blank
    box = third.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame
    run = box.paragraphs[0].add_run()
    run.text = "See the retention schedule."
    run.hyperlink.address = link

    out = io.BytesIO()
    show.save(out)
    return out.getvalue()


def pdf_with_link(text: str, url: str) -> bytes:
    """A one-page PDF whose page reads ``text`` and holds a link annotation to ``url``."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link

    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
    ]
    raw = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(raw))
        raw += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(raw)
    raw += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    raw += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    raw += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(raw)))
    writer.add_annotation(0, Link(rect=(72, 700, 300, 740), url=url))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
