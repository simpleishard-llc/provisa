# Copyright (c) 2026 Kenneth Stott
# Canary: 499b6572-057d-4b02-bbdf-158725a6e032
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A library document read into sections (REQ-2185).

A section is a run of paragraphs under one heading, or on one page, so a passage cut from it
cites where it sits. A section keeps its full heading path (REQ-2389): the headings it sits under,
outermost first, its own last. HTML is read by its headings (``h1``-``h6``), markdown by its ``#`` headings,
a Word document by its heading styles (python-docx), an Excel workbook by its worksheets
(openpyxl), a PowerPoint deck by its slides (python-pptx), a PDF by its pages (pypdf), plain text as
paragraphs, and eCFR's XML (its API's ``DIV`` sections) by its sections and their paragraph
headings. A table is read a row to a paragraph, each row written ``Label: value`` with its table's
header row (REQ-2389), so a row keeps its column names wherever the text is cut; a table with no
header row gives its rows' values. A media type this module does not read is refused by name.
"""

# Requirements: REQ-2185, REQ-2389

from __future__ import annotations

import codecs
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, NamedTuple

from provisa.core.url_redaction import shown_address  # REQ-1575

HTML = "text/html"
MARKDOWN = "text/markdown"
PLAIN = "text/plain"
PDF = "application/pdf"
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XML = "application/xml"
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
POWERPOINT = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

#: The media types a library document may have, by the file extension that names each.
EXTENSIONS: dict[str, str] = {
    ".html": HTML,
    ".htm": HTML,
    ".md": MARKDOWN,
    ".markdown": MARKDOWN,
    ".txt": PLAIN,
    ".pdf": PDF,
    ".docx": WORD,
    ".xml": XML,
    ".xlsx": EXCEL,
    ".pptx": POWERPOINT,
}

#: Other names a response may give a media type the library reads.
_ALIASES: dict[str, str] = {"text/xml": XML}

READABLE: frozenset[str] = frozenset(EXTENSIONS.values())


class UnreadableDocument(ValueError):
    """A document the library cannot read, said naming why."""


@dataclass
class Section:
    """A run of paragraphs under one heading (``heading``) or on one page (``page``). ``path`` is
    the headings it sits under, outermost first, its own last; empty for a section with no
    heading."""

    heading: str | None
    page: int | None
    paragraphs: list[str] = field(default_factory=list)
    path: tuple[str, ...] = ()


@dataclass
class Document:
    """A document as read: its title (None when it states none) and its sections."""

    title: str | None
    sections: list[Section]


def media_type_of_name(name: str) -> str:
    """The media type a file's name says it has, or :class:`UnreadableDocument`."""
    suffix = PurePosixPath(name).suffix.lower()
    media = EXTENSIONS.get(suffix)
    if media is None:
        raise UnreadableDocument(
            f"{name!r} is not a document the library reads; it reads "
            f"{', '.join(sorted(EXTENSIONS))} files"
        )
    return media


def media_type_of_response(content_type: str | None, url: str) -> tuple[str, str | None]:
    """The media type and charset an HTTP response declares (``Content-Type``), or, when it
    declares none, the one its URL's path names."""
    if content_type:
        parts = [p.strip() for p in content_type.split(";")]
        media = parts[0].lower()
        media = _ALIASES.get(media, media)
        charset = next(
            (
                p.split("=", 1)[1].strip().strip('"')
                for p in parts[1:]
                if p.lower().startswith("charset=")
            ),
            None,
        )
        if media not in READABLE:
            raise UnreadableDocument(
                f"{shown_address(url)} serves {media}, which the library does not read; it reads "
                f"{', '.join(sorted(READABLE))}"
            )
        return media, charset
    from urllib.parse import urlsplit

    return media_type_of_name(urlsplit(url).path or url), None


#: The byte order marks a text file may open with, each with the encoding it names; UTF-32's
#: before UTF-16's, whose marks begin theirs.
_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _text(content: bytes, charset: str | None, name: str) -> str:
    """``content`` as text: in the encoding its byte order mark names (an editor's UTF-8 or UTF-16
    file), else in ``charset``, else UTF-8. The mark is not part of the text."""
    encoding = next((enc for bom, enc in _BOMS if content.startswith(bom)), charset or "utf-8")
    try:
        return content.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        raise UnreadableDocument(f"{name!r} is not {encoding} text: {exc}") from None


def markdown_text(content: bytes, name: str) -> str:
    """A Markdown file's text, as its editor shows it (REQ-2185, amended 2026-12-19): read as
    :func:`read` reads it, its byte order mark dropped."""
    return _text(content, None, name)


def read(content: bytes, media_type: str, name: str, charset: str | None = None) -> Document:
    """``content`` read as a document of ``media_type``; ``name`` (its file name or URL) names it
    in a refusal."""
    document = _document(content, media_type, name, charset)
    document.sections = [s for s in document.sections if s.paragraphs]
    if not document.sections:
        raise UnreadableDocument(f"{name!r} holds no text")
    return document


def _document(content: bytes, media_type: str, name: str, charset: str | None) -> Document:
    if media_type == HTML:
        document = _read_html(content, name, charset)
    elif media_type == MARKDOWN:
        document = _read_markdown(_text(content, charset, name))
    elif media_type == PDF:
        document = _read_pdf(content, name)
    elif media_type == WORD:
        document = _read_word(content, name)
    elif media_type == EXCEL:
        document = _read_excel(content, name)
    elif media_type == POWERPOINT:
        document = _read_powerpoint(content, name)
    elif media_type == XML:
        document = _read_ecfr(content, name)
    elif media_type == PLAIN:
        document = Document(title=None, sections=[_paragraphs(None, _text(content, charset, name))])
    else:
        raise UnreadableDocument(f"the library does not read {media_type} documents ({name!r})")
    return document


_BLANK_LINES = re.compile(r"\n\s*\n")
_SPACE = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def _blocks(text: str) -> list[str]:
    return [p for p in (_clean(b) for b in _BLANK_LINES.split(text)) if p]


def _paragraphs(heading: str | None, text: str) -> Section:
    return Section(heading=heading, page=None, paragraphs=_blocks(text))


class _Headings:
    """The headings open where a document is being read, each with its level."""

    def __init__(self) -> None:
        self._open: list[tuple[int, str]] = []

    def at(self, level: int, heading: str) -> tuple[str, ...]:
        """``heading`` opened at ``level`` (1 outermost), closing every heading at its level or
        deeper; the path of the section it heads. One with no text heads nothing."""
        while self._open and self._open[-1][0] >= level:
            self._open.pop()
        if not heading:
            return ()
        self._open.append((level, heading))
        return tuple(h for _, h in self._open)


# -- tables (REQ-2389: a row keeps its column names) ---------------------------------------------


class _Cell(NamedTuple):
    """A table's cell: the column it starts at, the columns it spans and its text."""

    column: int
    span: int
    text: str


_Row = list[_Cell]


def _labelled(cells: Sequence[_Cell], label_of: Callable[[_Cell], str]) -> str:
    """A row as ``Label: value · Label: value``; a cell no label is over is its value alone."""
    return " · ".join(
        f"{label}: {c.text}" if (label := label_of(c)) else c.text for c in cells if c.text
    )


def _table_rows(header: Sequence[_Row], rows: Sequence[_Row]) -> list[str]:
    """A table's rows, each a paragraph. ``header`` are its header rows: a column is labelled by
    the cells over it, outermost first, and a cell spanning several columns by each of them. A row
    that is one cell across the whole table is a caption, not a label or a labelled value. With no
    header row, or nothing beneath it, a row is its values."""
    width = max((c.column + c.span for row in [*header, *rows] for c in row), default=0)

    def across(row: _Row) -> bool:
        return width > 1 and len(row) == 1 and row[0].span >= width

    captions = [row for row in header if across(row)]
    over = [row for row in header if not across(row)]
    if not over or not rows:
        plain = [*captions, *over, *rows]
        return [t for row in plain if (t := " | ".join(c.text for c in row if c.text))]
    labels: list[list[str]] = [[] for _ in range(width)]
    for row in over:
        for cell in row:
            for column in range(cell.column, cell.column + cell.span):
                if cell.text and cell.text not in labels[column]:
                    labels[column].append(cell.text)
    named = [" ".join(parts) for parts in labels]

    def label_of(cell: _Cell) -> str:
        spanned = named[cell.column : cell.column + cell.span]
        return (
            ""
            if width > 1 and cell.span >= width
            else ", ".join(dict.fromkeys(filter(None, spanned)))
        )

    written = [_labelled(row, label_of) for row in rows]
    return [t for t in [*(row[0].text for row in captions), *written] if t]


_MD_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_MD_DELIMITER = re.compile(r"^:?-+:?$")
_MD_PIPE = re.compile(r"(?<!\\)\|")


def _md_cells(line: str) -> _Row:
    """The cells of a markdown table's line."""
    texts = _MD_PIPE.split(line.strip())
    if len(texts) > 1 and not texts[0].strip():
        texts = texts[1:]
    if len(texts) > 1 and not texts[-1].strip():
        texts = texts[:-1]
    return [_Cell(i, 1, _clean(t.replace("\\|", "|"))) for i, t in enumerate(texts)]


def _md_table(lines: Sequence[str], at: int) -> int:
    """The line after the table starting at line ``at``, or ``at`` when none starts there: a line
    of cells, a delimiter line of as many, and the lines of cells after it."""
    if at + 1 >= len(lines) or not (_MD_PIPE.search(lines[at]) and "-" in lines[at + 1]):
        return at
    delimiter = _md_cells(lines[at + 1])
    if len(delimiter) != len(_md_cells(lines[at])) or not all(
        _MD_DELIMITER.match(c.text) for c in delimiter
    ):
        return at
    end = at + 2
    while end < len(lines) and _MD_PIPE.search(lines[end]) and not _MD_HEADING.match(lines[end]):
        end += 1
    return end


def _read_markdown(text: str) -> Document:
    """A markdown document by its ``#`` headings, its pipe tables a row to a paragraph. A line of a
    fenced code block is text: neither a heading nor a table's."""
    title: str | None = None
    headings = _Headings()
    sections: list[Section] = [Section(heading=None, page=None)]
    prose: list[str] = []

    def end_prose() -> None:
        sections[-1].paragraphs.extend(_blocks("\n".join(prose)))
        prose.clear()

    lines = text.splitlines()
    fence: str | None = None
    at = 0
    while at < len(lines):
        line = lines[at]
        marker = _MD_FENCE.match(line)
        if fence is not None:
            if marker and marker.group(1).startswith(fence) and not marker.group(2).strip():
                fence = None
        elif marker:
            fence = marker.group(1)
        elif match := _MD_HEADING.match(line):
            end_prose()
            heading, level = _clean(match.group(2)), len(match.group(1))
            sections.append(Section(heading=heading, page=None, path=headings.at(level, heading)))
            if title is None and level == 1:
                title = heading
            at += 1
            continue
        elif (end := _md_table(lines, at)) > at:
            end_prose()
            rows = [_md_cells(row) for row in lines[at + 2 : end]]
            sections[-1].paragraphs.extend(_table_rows([_md_cells(line)], rows))
            at = end
            continue
        prose.append(line)
        at += 1
    end_prose()
    if not any(s.paragraphs for s in sections):
        # A Markdown file whose only text is its headings (an uploaded test.md of "# test") holds
        # that text: each heading is read as the text of the section it heads.
        for section in sections:
            if heading := section.heading:
                section.paragraphs = [heading]
    return Document(title=title, sections=sections)


_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BLOCKS = frozenset({"p", "li", "pre", "blockquote", "td", "th", "dt", "dd", "figcaption"})
_DROPPED = frozenset(
    {"script", "style", "noscript", "template", "nav", "header", "footer", "aside", "form"}
)


#: The most columns or rows an HTML cell may span (the HTML standard's own limits).
_MAX_COLSPAN, _MAX_ROWSPAN = 1000, 65534


def _tag(element: Any) -> str:
    return element.tag.lower() if isinstance(element.tag, str) else ""


def _cell_words(cell: Any) -> str:
    """A cell's text, its blocks and line breaks apart."""
    words: list[str] = []

    def walk(element: Any) -> None:
        apart = _tag(element) == "br" or _tag(element) in _BLOCKS or _tag(element) == "div"
        if apart:
            words.append(" ")
        words.append(element.text or "")
        for child in element:
            if _tag(child):
                walk(child)
            words.append(child.tail or "")
        if apart:
            words.append(" ")

    walk(cell)
    return _clean("".join(words))


def _span(cell: Any, name: str, most: int) -> int:
    """How many columns or rows ``cell`` spans. As the HTML standard reads it: 1 when its
    attribute is absent or not a number, and a ``rowspan`` of 0 reaches the last row."""
    given = next((v for k, v in cell.attrib.items() if k.lower() == name), "")
    if not given.strip().isdigit():
        return 1
    return min(int(given) or (most if name == "rowspan" else 1), most)


def _placed(rows: Sequence[Any]) -> list[_Row]:
    """The cells of ``rows`` (``tr`` elements) at their columns. A cell spanning rows stands in
    each of them, so each row reads on its own."""
    placed: list[_Row] = []
    above: list[tuple[_Cell, int]] = []  # a cell from a row above, and the rows it still spans
    for row in rows:
        held = [cell for cell, _ in above]
        taken = {c for cell in held for c in range(cell.column, cell.column + cell.span)}
        below = [(cell, left - 1) for cell, left in above if left > 1]
        column = 0
        for element in row:
            if _tag(element) not in ("td", "th"):
                continue
            while column in taken:
                column += 1
            cell = _Cell(column, _span(element, "colspan", _MAX_COLSPAN), _cell_words(element))
            held.append(cell)
            down = _span(element, "rowspan", _MAX_ROWSPAN)
            if down > 1:
                below.append((cell, down - 1))
            column += cell.span
        above = below
        placed.append(sorted(held))
    return placed


def _markup_table(table: Any) -> list[str] | None:
    """An HTML table's rows, each a paragraph, its caption first; None for one that lays out a page
    (it holds a heading or another table) rather than data. Its header rows are its ``thead``'s,
    or the rows of only ``th`` cells it opens with."""
    inside = [e for e in table.iter() if e is not table]
    if any(_tag(e) == "table" or _tag(e) in _HEADINGS for e in inside):
        return None
    rows = [e for e in inside if _tag(e) == "tr"]
    heads = [r for r in rows if _tag(r.getparent()) == "thead"]
    if not heads:
        for row in rows:
            cells = [_tag(c) for c in row if _tag(c) in ("td", "th")]
            if not cells or "td" in cells:
                break
            heads.append(row)
    body = [r for r in rows if r not in heads]
    captions = [_clean(e.text_content()) for e in inside if _tag(e) == "caption"]
    return [*filter(None, captions), *_table_rows(_placed(heads), _placed(body))]


def _read_html(content: bytes, name: str, charset: str | None) -> Document:
    import lxml.html
    from lxml import etree  # pyright: ignore[reportAttributeAccessIssue]  # lxml ships no stubs for its C module

    try:
        root = (
            lxml.html.document_fromstring(_text(content, charset, name))
            if charset
            else lxml.html.document_fromstring(content)
        )
    except (etree.ParserError, ValueError) as exc:
        raise UnreadableDocument(f"{name!r} is not HTML that can be read: {exc}") from None
    for dropped in root.xpath("//*[" + " or ".join(f"self::{t}" for t in _DROPPED) + "]"):
        dropped.drop_tree()
    for comment in root.xpath("//comment()"):
        comment.drop_tree()
    titles = root.xpath("//title")
    title = _clean(titles[0].text_content()) if titles else None
    sections: list[Section] = [Section(heading=None, page=None)]
    headings = _Headings()
    read: set[Any] = set()  # the tables read as rows, whose cells are not read again
    body = root.find("body")
    for element in (body if body is not None else root).iter():
        tag = element.tag if isinstance(element.tag, str) else ""
        if (tag == "table" or tag in _BLOCKS) and any(a in read for a in element.iterancestors()):
            continue
        if tag == "table" and not any(_tag(a) in _BLOCKS for a in element.iterancestors()):
            rows = _markup_table(element)
            if rows is not None:
                read.add(element)
                sections[-1].paragraphs.extend(rows)
        elif tag in _HEADINGS:
            heading = _clean(element.text_content())
            path = headings.at(int(tag[1]), heading)
            sections.append(Section(heading=heading or None, page=None, path=path))
            if not title and tag == "h1":
                title = heading
        elif tag in _BLOCKS and not any(
            isinstance(a.tag, str) and a.tag in _BLOCKS for a in element.iterancestors()
        ):
            text = _clean(element.text_content())
            if text:
                sections[-1].paragraphs.append(text)
    return Document(title=title or None, sections=sections)


def _read_pdf(content: bytes, name: str) -> Document:
    """A PDF by its pages: each page a section, its paragraphs the page's blank-line runs."""
    import io

    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise UnreadableDocument(f"{name!r} is an encrypted PDF")
        pages = [page.extract_text() or "" for page in reader.pages]
        metadata = reader.metadata
    except PdfReadError as exc:
        raise UnreadableDocument(f"{name!r} is not a PDF that can be read: {exc}") from None
    sections = []
    for number, text in enumerate(pages, start=1):
        section = _paragraphs(None, text)
        section.page = number
        sections.append(section)
    title = _clean(metadata.title) if metadata is not None and metadata.title else None
    return Document(title=title or None, sections=sections)


def _word_rows(table: Any) -> list[str]:
    """A Word table's rows, each a paragraph. Its header rows are those it marks to repeat on each
    page; with none marked, its first row, unless the table's style options say it has no header
    row, when every cell holding anything there holds words, as a worksheet's label row does."""
    from docx.oxml.ns import qn

    rows: list[_Row] = []
    marked = 0
    for number, row in enumerate(table.rows):
        cells: _Row = []
        last = None
        for column, cell in enumerate(row.cells, start=row.grid_cols_before):
            if last is not None and cell._tc is last:  # a cell merged across columns
                cells[-1] = cells[-1]._replace(span=cells[-1].span + 1)
                continue
            last = cell._tc
            cells.append(_Cell(column, 1, _clean(cell.text)))
        rows.append(cells)
        if marked == number and row._tr.trPr is not None:
            repeats = row._tr.trPr.find(qn("w:tblHeader"))
            if repeats is not None and repeats.get(qn("w:val")) not in ("0", "false", "off"):
                marked = number + 1
    if not marked and len(rows) > 1:
        look = table._tbl.tblPr.find(qn("w:tblLook"))
        # tblLook states the option by name, or in older files as bit 0x0020 of its value.
        first = None if look is None else look.get(qn("w:firstRow"))
        if look is not None and first is None and look.get(qn("w:val")) is not None:
            first = "1" if int(look.get(qn("w:val")), 16) & 0x0020 else "0"
        held = [c.text for c in rows[0] if c.text]
        worded = bool(held) and all(any(ch.isalpha() for ch in text) for text in held)
        if first not in ("0", "false", "off") and worded:
            marked = 1
    return _table_rows(rows[:marked], rows[marked:])


#: A built-in heading style's level: ``Heading 2`` is 2. A heading style with no number is
#: outermost.
_WORD_LEVEL = re.compile(r"^Heading\s+(\d+)")


def _read_word(content: bytes, name: str) -> Document:
    """A Word (.docx) document by its heading styles, its tables where they stand; a ``Title``
    paragraph titles it when its properties do not."""
    import io
    import zipfile

    import docx
    from docx.opc.exceptions import PackageNotFoundError
    from docx.table import Table

    try:
        word = docx.Document(io.BytesIO(content))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise UnreadableDocument(
            f"{name!r} is not a Word document that can be read: {exc}"
        ) from None
    title = _clean(word.core_properties.title or "") or None
    sections: list[Section] = [Section(heading=None, page=None)]
    headings = _Headings()
    for block in word.iter_inner_content():
        if isinstance(block, Table):
            sections[-1].paragraphs.extend(_word_rows(block))
            continue
        text = _clean(block.text)
        if not text:
            continue
        style = ""
        if block.style is not None:
            if block.style.name is None:
                raise UnreadableDocument(
                    f"{name!r} is not a Word document that can be read: "
                    f"a paragraph uses a style with no name ({block.style.style_id!r})"
                )
            style = block.style.name
        if style == "Title":
            title = title or text
        elif style.startswith("Heading"):
            numbered = _WORD_LEVEL.match(style)
            path = headings.at(int(numbered.group(1)) if numbered else 1, text)
            sections.append(Section(heading=text, page=None, path=path))
        else:
            sections[-1].paragraphs.append(text)
    return Document(title=title, sections=sections)


def _cell_text(value: Any) -> str:
    return _clean(str(value)) if value is not None else ""


def _read_excel(content: bytes, name: str) -> Document:
    """An Excel workbook (.xlsx): each worksheet a section headed by its sheet name, each row a
    paragraph as a Word table's row is; a cell is its value (a formula as the value it last
    computed). A row is written ``Label: value · Label: value`` with the sheet's first-row labels,
    or with column letters when the first row holds no labels (a label row is all text)."""
    import io
    import zipfile

    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise UnreadableDocument(
            f"{name!r} is not an Excel workbook that can be read: {exc}"
        ) from None
    sections: list[Section] = []
    try:
        for sheet in book.worksheets:
            section = Section(heading=sheet.title, page=None, path=(sheet.title,))
            labels: dict[int, str] | None = None
            for number, row in enumerate(sheet.iter_rows(values_only=True)):
                cells = [_Cell(i, 1, t) for i, v in enumerate(row, start=1) if (t := _cell_text(v))]
                if number == 0:
                    labelled = bool(cells) and all(
                        isinstance(row[c.column - 1], str) for c in cells
                    )
                    labels = {c.column: c.text for c in cells} if labelled else {}
                    if labelled:
                        continue
                assert labels is not None
                held = labels
                text = _labelled(cells, lambda c: held.get(c.column) or get_column_letter(c.column))
                if text:
                    section.paragraphs.append(text)
            sections.append(section)
    finally:
        book.close()
    return Document(title=None, sections=sections)


def _open_powerpoint(content: bytes, name: str) -> Any:
    import io
    import zipfile

    from pptx import Presentation
    from pptx.exc import PackageNotFoundError

    try:
        return Presentation(io.BytesIO(content))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise UnreadableDocument(
            f"{name!r} is not a PowerPoint deck that can be read: {exc}"
        ) from None


def _slide_table_rows(table: Any) -> list[str]:
    """A slide table's rows, each a paragraph; its first row is its header row when the table's
    options mark one (``firstRow``), as a new table's do. A merged cell is read once, spanning
    the columns it covers; a cell a merge covers is not read again."""
    rows: list[_Row] = []
    for row in table.rows:
        cells: _Row = []
        for column, cell in enumerate(row.cells):
            if cell.is_spanned:
                continue
            span = cell.span_width if cell.is_merge_origin else 1
            cells.append(_Cell(column, span, _clean(cell.text)))
        rows.append(cells)
    marked = 1 if table.first_row and len(rows) > 1 else 0
    return _table_rows(rows[:marked], rows[marked:])


def _shape_paragraphs(shape: Any) -> list[str]:
    """A slide shape's text: a text frame's paragraphs, a table's rows, and a group's shapes in
    the order they stand."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        return [p for inner in shape.shapes for p in _shape_paragraphs(inner)]
    if shape.has_table:
        return _slide_table_rows(shape.table)
    if shape.has_text_frame:
        return [t for p in shape.text_frame.paragraphs if (t := _clean(p.text))]
    return []


def _read_powerpoint(content: bytes, name: str) -> Document:
    """A PowerPoint deck (.pptx) by its slides (REQ-2389, amended 2026-12-19): each slide a
    section on its page (its number), headed by its title; its text frames' paragraphs, its
    tables' rows and its speaker notes are the section's paragraphs, in the order they stand."""
    show = _open_powerpoint(content, name)
    title = _clean(show.core_properties.title or "") or None
    sections: list[Section] = []
    for number, slide in enumerate(show.slides, start=1):
        title_shape = slide.shapes.title
        heading = _clean(title_shape.text_frame.text) if title_shape is not None else ""
        section = Section(heading=heading or None, page=number, path=(heading,) if heading else ())
        for shape in slide.shapes:
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            section.paragraphs.extend(_shape_paragraphs(shape))
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame) is not None:
            section.paragraphs.extend(t for p in notes.paragraphs if (t := _clean(p.text)))
        sections.append(section)
    return Document(title=title, sections=sections)


#: eCFR's division elements (title, chapter, part, subpart, section, ...), each with its ``HEAD``.
_ECFR_DIVISIONS = frozenset({"ECFR", *(f"DIV{n}" for n in range(1, 10))})
#: eCFR elements that annotate the regulation rather than state it: amendment links, source
#: citations, editorial notes and a part's authority and source.
_ECFR_DROPPED = frozenset({"XREF", "CITA", "EDNOTE", "AUTH", "SOURCE", "SECAUTH"})
#: eCFR's paragraph elements.
_ECFR_PARAGRAPHS = frozenset({"P", "FP", "PSPACE"})
#: A paragraph's enumeration, as ``(a)`` or ``(6)(i)``, ahead of its italic heading.
_ENUMERATION = re.compile(r"^\s*((?:\(\w+\))+)\s*$")


def _box_head(head: Any) -> _Row:
    """The columns of a government table's head (``BOXHD``): each ``CHED`` at its level ``H``, one
    with deeper ones after it heading those, so a column is labelled by all the heads over it."""
    headings = _Headings()
    columns: list[tuple[int, str]] = []
    for element in (e for e in head if _tag(e) == "ched"):
        level = int(element.get("H", "1"))
        if columns and columns[-1][0] < level:
            columns.pop()
        path = headings.at(level, _clean("".join(element.itertext())))
        columns.append((level, " ".join(path)))
    return [_Cell(i, 1, label) for i, (_, label) in enumerate(columns)]


def _read_ecfr(content: bytes, name: str) -> Document:
    """eCFR's XML (its API's ``versioner/v1/full`` documents): each division (``DIVn``) a section
    headed by its ``HEAD``, and each paragraph that leads with an italic heading after its
    enumeration -- a definition's term, as ``(i) <I>Business day.</I>`` -- a section of its own
    headed by that, so a definition is cited by its term. A paragraph's notes and examples
    (``HED`` with ``PSPACE``) are paragraphs; a table (``GPOTABLE``'s ``ROW``, or ``TABLE``) is
    read a row to a paragraph. A division's heading path is the divisions it sits in, and a
    definition's is its division's with its enumeration and term."""
    from lxml import etree  # pyright: ignore[reportAttributeAccessIssue]  # lxml ships no stubs for its C module

    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True
    )
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError as exc:
        raise UnreadableDocument(f"{name!r} is not XML that can be read: {exc}") from None
    if root.tag not in _ECFR_DIVISIONS:
        raise UnreadableDocument(
            f"{name!r} is XML the library does not read: it reads eCFR's XML, whose root is a "
            f"division (DIV1-DIV9), and this document's root is <{root.tag}>"
        )
    sections: list[Section] = []
    lead: list[str] = []

    def heading_of(division: Any) -> str | None:
        head = division.find("HEAD")
        return (_clean("".join(head.itertext())) or None) if head is not None else None

    def paragraph(element: Any, division_heading: str | None, path: tuple[str, ...]) -> None:
        text = _clean("".join(element.itertext()))
        if not text:
            return
        children = [c for c in element if isinstance(c.tag, str)]
        enumeration = _ENUMERATION.match(element.text or "")
        if element.tag == "P" and enumeration and children and children[0].tag == "I":
            term = _clean("".join(children[0].itertext())).rstrip(".")
            if term:
                own = f"{enumeration.group(1)} {term}"
                sections.append(
                    Section(
                        heading=f"{(division_heading or '').rstrip('.')} — {own}".lstrip(" —"),
                        page=None,
                        path=(*path, own),
                    )
                )
        if lead:
            text = " ".join([*lead, text])
            lead.clear()
        sections[-1].paragraphs.append(text)

    def walk(element: Any, division_heading: str | None, path: tuple[str, ...]) -> None:
        columns: _Row = []
        for child in element:
            tag = child.tag if isinstance(child.tag, str) else ""
            if not tag or tag in _ECFR_DROPPED or tag == "HEAD":
                continue
            if tag in _ECFR_DIVISIONS:
                heading = heading_of(child)
                within = (*path, heading) if heading else path
                sections.append(Section(heading=heading, page=None, path=within if heading else ()))
                walk(child, heading, within)
                continue
            if tag == "HED":
                lead.append(_clean("".join(child.itertext())))
            elif tag in _ECFR_PARAGRAPHS:
                paragraph(child, division_heading, path)
            elif tag == "BOXHD":
                columns = _box_head(child)
            elif tag == "ROW":
                cells = [_Cell(i, 1, _clean("".join(c.itertext()))) for i, c in enumerate(child)]
                sections[-1].paragraphs.extend(_table_rows([columns] if columns else [], [cells]))
            elif _tag(child) == "table" and (rows := _markup_table(child)) is not None:
                sections[-1].paragraphs.extend(rows)
            else:
                walk(child, division_heading, path)

    title = heading_of(root)
    top = (title,) if title else ()
    sections.append(Section(heading=title, page=None, path=top))
    walk(root, title, top)
    return Document(title=title, sections=sections)


# -- the links a document holds (REQ-2389, amended 2026-12-18) ---------------------------------

#: An absolute address written out in a document's words, on a scheme a crawl may follow.
_ADDRESS = re.compile(
    r"\b(?:https?|file|ftp|sftp|s3a?|onedrive|gdrive|sharepoint)://[^\s<>\"'()\[\]{}]+",
    re.IGNORECASE,
)
#: A markdown link or image's target: ``[words](target "title")``.
_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
#: What ends a sentence after an address written out, which is not part of it.
_TRAILING = ".,;:!?"


def _addresses(text: str) -> list[str]:
    return [m.group(0).rstrip(_TRAILING) for m in _ADDRESS.finditer(text)]


def _words(content: bytes, media_type: str, name: str, charset: str | None) -> str:
    """Every paragraph of the document; a document that holds links and no words has none."""
    document = _document(content, media_type, name, charset)
    return "\n".join(p for s in document.sections for p in s.paragraphs)


def _html_links(content: bytes, name: str, charset: str | None) -> list[str]:
    import lxml.html

    root = (
        lxml.html.document_fromstring(_text(content, charset, name))
        if charset
        else lxml.html.document_fromstring(content)
    )
    return [str(h).strip() for h in root.xpath("//a/@href | //area/@href")]


def _pdf_links(content: bytes) -> list[str]:
    import io

    from pypdf import PdfReader

    found: list[str] = []
    for page in PdfReader(io.BytesIO(content)).pages:
        for annotation in page.get("/Annots") or []:
            action = annotation.get_object().get("/A")
            if action is not None and action.get_object().get("/URI") is not None:
                found.append(str(action.get_object()["/URI"]))
    return found


def _word_links(content: bytes) -> list[str]:
    import io

    import docx

    word = docx.Document(io.BytesIO(content))
    return [
        rel.target_ref
        for rel in word.part.rels.values()
        if rel.is_external and rel.reltype.endswith("/hyperlink")
    ]


def _powerpoint_links(content: bytes, name: str) -> list[str]:
    """A deck's hyperlinks, slide by slide: those its text and shapes hold, then its notes'."""
    show = _open_powerpoint(content, name)
    parts = []
    for slide in show.slides:
        parts.append(slide.part)
        if slide.has_notes_slide:
            parts.append(slide.notes_slide.part)
    return [
        rel.target_ref
        for part in parts
        for rel in part.rels.values()
        if rel.is_external and rel.reltype.endswith("/hyperlink")
    ]


def links(content: bytes, media_type: str, name: str, charset: str | None = None) -> list[str]:
    """The hyperlinks a document holds, as written -- a relative one unresolved -- in the order
    they stand, each once: an HTML document's anchors, a markdown document's link targets, a PDF's
    link annotations, a Word document's hyperlinks, a PowerPoint deck's slide hyperlinks, and in every kind each absolute address its
    words write out. ``content`` has been read as a document of ``media_type`` already."""
    if media_type == HTML:
        found = _html_links(content, name, charset)
    elif media_type == MARKDOWN:
        text = _text(content, charset, name)
        found = [m.group(1) for m in _MD_LINK.finditer(text)] + _addresses(text)
    elif media_type == PDF:
        found = _pdf_links(content) + _addresses(_words(content, media_type, name, charset))
    elif media_type == WORD:
        found = _word_links(content) + _addresses(_words(content, media_type, name, charset))
    elif media_type == POWERPOINT:
        found = _powerpoint_links(content, name) + _addresses(
            _words(content, media_type, name, charset)
        )
    else:
        found = _addresses(_words(content, media_type, name, charset))
    return list(dict.fromkeys(f for f in found if f))
