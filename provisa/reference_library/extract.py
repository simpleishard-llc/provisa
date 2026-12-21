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
(openpyxl), a PowerPoint deck by its slides (python-pptx), a PDF by its bookmarks or its layout
(pypdf), plain text by its layout, and eCFR's XML (its API's ``DIV`` sections) by its sections and
their paragraph headings. Every reader but Excel's and eCFR's builds its sections through one
helper (REQ-2389, amended 2026-12-19): what the author declared first, then heading numbers that
run in sequence, then lines set apart from the body text, then the page; a table of contents and
a back-of-book index are left out. A table is one paragraph (a :class:`Table`): its header line,
then each row written ``Label: value`` with its table's header row (REQ-2389), so a row keeps its
column names wherever the text is cut; a table with no header row gives its rows' values. A media type this module does
not read is refused by name.
"""

# Requirements: REQ-2185, REQ-2389

from __future__ import annotations

import codecs
import collections
import re
import statistics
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


#: How a document's structure was decided (REQ-2389, amended 2026-12-19): what its author
#: declared (styles, outline levels, bookmarks), heading numbers that run in sequence, lines set
#: apart from the body text, a reading profile (:class:`ReadingProfile`), or nothing but position.
DECLARED, NUMBERED, VISUAL, PROFILE, POSITION = (
    "declared",
    "numbered",
    "visual",
    "profile",
    "position",
)


@dataclass
class Document:
    """A document as read: its title (None when it states none) and its sections. ``structure``
    says how a PDF's or plain text's sections were found (:data:`DECLARED` ...
    :data:`POSITION`); None for any other format."""

    title: str | None
    sections: list[Section]
    structure: str | None = None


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
    return _finished(_document(content, media_type, name, charset), name)


def read_pdf(lines: PdfLines, name: str, profile: ReadingProfile | None = None) -> Document:
    """A PDF, or plain text, read from its lines (:func:`pdf_lines`, :func:`text_lines`), by
    ``profile`` when one is given (REQ-2389, amended 2026-12-19): the rules apply it as if its
    author had declared it."""
    return _finished(pdf_document(lines, profile), name)


def _finished(document: Document, name: str) -> Document:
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
        document = _read_plain(_text(content, charset, name))
    else:
        raise UnreadableDocument(f"the library does not read {media_type} documents ({name!r})")
    return document


_BLANK_LINES = re.compile(r"\n\s*\n")
_SPACE = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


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


# -- one section tree for every reader (REQ-2389, amended 2026-12-19) ----------------------------
#
# A reader gives its document as lines, each with what the format says of it: a heading level the
# author declared, and the styling and spacing it is set in. One helper finds the structure in
# the same order for every format: what the author declared, then heading numbers that run in
# sequence, then visual cues relative to the document's own body text, then position (the page).
# A table of contents and a back-of-book index are left out first.


@dataclass
class _Line:
    """A line (or a paragraph) of a document as its reader found it. ``level`` is a heading level
    the author declared (a style, an outline level, a bookmark). The styling a reader can tell:
    ``size`` in points, ``bold``, ``italic``, ``underline`` (2 for a double rule), ``font`` (its
    family), ``colour``. ``alone`` is a short line with space around it; ``lead`` a line ending
    in a colon over an indented block. A ``passage`` (a table row, a list item, a note) is never a
    heading. A line that ``joins`` continues the paragraph of the line before it. ``marked`` is
    ``contents`` or ``index`` when the format marks the line as part of one."""

    text: str
    page: int | None = None
    level: int | None = None
    size: float | None = None
    bold: bool = False
    italic: bool = False
    underline: int = 0
    font: str | None = None
    colour: str | None = None
    alone: bool = False
    lead: bool = False
    passage: bool = False
    joins: bool = False
    marked: str | None = None


#: The longest line read as a heading, in characters and in words.
_HEADING_CHARS, _HEADING_WORDS = 100, 14
#: How much larger (or smaller) than the body text a line must be set to differ in size from it.
_LARGER, _SMALLER = 1.1, 0.9
#: The styling cues a format with fonts carries; when a document shows any of them, a heading
#: must carry one (or be listed in its table of contents), and a short line standing alone is not
#: enough.
_FONT_CUES = frozenset({"size", "bold", "italic", "font", "colour"})
_STYLE_CUES = _FONT_CUES | {"underline", "listed"}
#: A monospaced font family: a line set in one is code, not a heading in another font.
_MONOSPACE = re.compile(r"courier|mono|consol|menlo|code|^cmtt|^cmsltt", re.I)
#: Too little text on a page to tell its body text: such a page is read against the document's.
_BODY_CHARS = 200


#: A sentence ending inside a line, with more words after it: a line of prose, not a heading.
_SENTENCE_INSIDE = re.compile(r"[a-z]{2,}[.?!]\s+[A-Z]")


def _norm(text: str) -> str:
    return _clean(text).strip(" .:;,").lower()


def _candidate(line: _Line) -> bool:
    """Whether ``line`` could be a heading it does not declare: a short line of words, not a
    sentence, standing at the start of its paragraph."""
    text = line.text
    if line.passage or line.marked or line.joins or not any(c.isalpha() for c in text):
        return False
    if len(text) > _HEADING_CHARS or len(text.split()) > _HEADING_WORDS:
        return False
    return text[-1] not in ".,;-" and not _SENTENCE_INSIDE.search(text)


# -- the table of contents and the index, left out -----------------------------------------------

_CONTENTS_HEAD = re.compile(
    r"^(?:table of contents|contents|list of (?:figures|tables|illustrations|exhibits))$", re.I
)
#: An index's heading: Index, a named index (Concept Index, Index of Functions).
_INDEX_HEAD = re.compile(r"^(?:[a-z]+ ){0,4}index$|^index of [a-z ]{1,40}$", re.I)
#: A line ending in a page number, as a contents entry does, often after dot leaders.
_PAGE_REF = re.compile(r"(?:\s|(?:\.\s?){2,}|…)\s*(?:\d{1,4}|[ivxlc]{1,6})$|(?:\.\s?){4,}$", re.I)
#: Dot leaders, which run from an entry to its page number.
_LEADERS = re.compile(r"(?:\.\s?){4,}")
_LEADER = re.compile(r"[\s.…·_]*(?:\d{1,4}|[ivxlc]{1,6})$", re.I)
#: An index entry: a short term, then page numbers or ranges, or a see / see also reference.
_INDEX_ENTRY = re.compile(
    r"^[^,;:]{1,60}(?:,\s*(?:\d{1,4}(?:\s*[-–]\s*\d{1,4})?|see(?:\s+also)?\s+[^,]+))+$", re.I
)
#: The longest line an index may hold of symbols alone (its entries for -, ?, $).
_INDEX_SYMBOL = 3
#: A list of links, as a markdown table of contents writes its entries.
_LINK_LIST = re.compile(r"^(?:[-*+]?\s*(?:\d+[.)]\s*)?\[[^\]]+\]\([^)]+\)\s*)+$")
#: The fewest lines a run needs to be told a table of contents, or an index, by its lines alone.
_CONTENTS_RUN, _INDEX_RUN = 3, 4


def _entry(text: str) -> str:
    """A contents entry's heading: its text without its page number and leaders."""
    return _norm(_LEADER.sub("", _clean(text)))


def _index_like(line: _Line) -> bool:
    """Whether ``line`` reads as an index's: an entry with its page numbers, leaders or see
    reference, a short term, or a letter or symbol heading a run of entries."""
    text = line.text
    if _INDEX_ENTRY.match(text) or _PAGE_REF.search(text) or _LEADERS.search(text):
        return True
    if len(text) <= _INDEX_SYMBOL:
        return True
    return len(text.split()) <= 4 and text[-1] not in ".:;" and any(c.isalpha() for c in text)


def _index_line(lines: Sequence[_Line], at: int) -> bool:
    """Whether line ``at`` reads as an index's (:func:`_index_like`), or is the first line of an
    entry wrapped onto the next, which runs on in leaders or page numbers -- as an index set in
    two columns reads, its columns merged a line at a time."""
    if _index_like(lines[at]):
        return True
    after = lines[at + 1] if at + 1 < len(lines) else None
    return (
        after is not None
        and after.level is None
        and len(lines[at].text) <= _HEADING_CHARS
        and _index_referenced(after.text)
    )


def _named_run(text: str) -> bool:
    """Whether ``text`` names a table of contents (or a list of figures or tables) or an index."""
    text = _clean(text)
    return bool(_CONTENTS_HEAD.match(text) or _INDEX_HEAD.match(text))


def _index_referenced(text: str) -> bool:
    """Whether an index line refers to its pages: by comma-separated numbers or a see reference,
    or by leaders running to a number."""
    return bool(_INDEX_ENTRY.match(text) or _LEADERS.search(text))


def _referenced(lines: Sequence[_Line], at: int) -> bool:
    """Whether line ``at`` is a contents entry's: it ends in a page number, or it is the first
    line of an entry wrapped onto the next, which does."""
    if _PAGE_REF.search(lines[at].text):
        return True
    return (
        at + 1 < len(lines)
        and len(lines[at].text) <= _HEADING_CHARS
        and bool(_PAGE_REF.search(lines[at + 1].text))
        and not _PAGE_REF.search(lines[at].text)
        and lines[at + 1].level is None
    )


def _left_out(lines: Sequence[_Line]) -> tuple[list[_Line], set[str]]:
    """``lines`` without their table of contents (or list of figures or tables) and their index,
    and the headings the table of contents lists. A run is one when its format marks it, when it
    is headed Contents, Table of Contents or Index, or when most of its lines end in a page number
    and repeat headings found later (a table of contents) or are short terms followed by page
    numbers or see references (an index)."""
    kept: list[_Line] = []
    entries: set[str] = set()
    later = [_norm(line.text) for line in lines]
    at = 0
    while at < len(lines):
        line = lines[at]
        if line.marked:
            if line.marked == "contents":
                entries.add(_entry(line.text))
            at += 1
            continue
        text = _clean(line.text)
        head = (
            "contents"
            if _CONTENTS_HEAD.match(text)
            else ("index" if _INDEX_HEAD.match(text) else None)
        )
        if head is not None and not line.passage:
            end = at + 1
            while end < len(lines):
                inner = lines[end]
                if inner.level is not None and (line.level is None or inner.level <= line.level):
                    break
                if not inner.marked:
                    if head == "contents":
                        listed = (
                            _referenced(lines, end)
                            or bool(_LINK_LIST.match(inner.text))
                            or (
                                len(inner.text) <= _HEADING_CHARS
                                and _norm(inner.text) in later[end + 1 :]
                            )
                        )
                    else:
                        listed = _index_line(lines, end)
                    if not listed:
                        break
                if head == "contents":
                    entries.add(_entry(inner.text))
                end += 1
            if end > at + 1:
                at = end
                continue
            # a heading named Contents or Index over prose heads that prose: it is kept
        run = at
        while run < len(lines) and _referenced(lines, run) and lines[run].level is None:
            run += 1
        if run - at >= _CONTENTS_RUN:
            found = [_entry(lines[k].text) for k in range(at, run)]
            repeated = sum(1 for e in found if e and e in later[run:])
            if repeated * 2 >= len(found):
                entries.update(found)
                at = run
                continue
        run = at
        # an index opens on an entry or a letter heading, and runs to its last entry; a run of
        # them never crosses a line naming a table of contents or an index, which opens its own
        if _index_referenced(text) or len(text) <= _INDEX_SYMBOL:
            while (
                run < len(lines)
                and _index_line(lines, run)
                and lines[run].level is None
                and (run == at or not _named_run(lines[run].text))
            ):
                run += 1
            while run > at and not _index_referenced(lines[run - 1].text):
                run -= 1
        referenced = sum(1 for k in range(at, run) if _index_referenced(lines[k].text))
        if run - at >= _INDEX_RUN and referenced * 3 >= (run - at) * 2:
            at = run
            continue
        kept.append(line)
        at += 1
    return kept, entries


# -- heading numbers -------------------------------------------------------------------------------

_DECIMAL = re.compile(r"^(\d{1,3}(?:\.\d{1,3})*)\.?\)?\s+(?=[^\W\d_])")
_NAMED = re.compile(
    r"^(article|section|chapter|part|schedule|appendix|annex)\s+(\d{1,3}|[ivxlcdm]{1,7}|[a-z])\b",
    re.I,
)
_UPPER = re.compile(r"^([A-Z]{1,7})\.\s+(?=\S)")
_PAREN = re.compile(r"^\(([a-z]{1,7}|\d{1,3})\)\s+(?=\S)")
_ROMAN = re.compile(r"M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
#: The schemes whose first heading is numbered one; a named division (Article IV) may open a
#: document's extract anywhere.
#: The named divisions that follow a document's body beside its chapters.
_BACK_MATTER = frozenset({"appendix", "annex", "schedule"})
_FROM_ONE = frozenset({"decimal", "A.", "I.", "(a)", "(i)", "(1)"})

#: A heading number read one way: its scheme (``decimal``, a named division such as ``article``,
#: ``A.``, ``I.``, ``(a)``, ``(i)``, ``(1)``) and its ordinals (1.2.3 is (1, 2, 3)).
_Reading = tuple[str, tuple[int, ...]]


def _roman(text: str) -> int | None:
    upper = text.upper()
    if not upper or not _ROMAN.fullmatch(upper):
        return None
    values = [_ROMAN_VALUES[c] for c in upper]
    return sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values))


def _readings(text: str) -> list[_Reading]:
    """The ways ``text``'s leading heading number may be read, the likelier first: ``I.`` is a
    letter or a roman numeral, ``(i)`` a letter or a roman numeral."""
    if match := _DECIMAL.match(text):
        return [("decimal", tuple(int(n) for n in match.group(1).split(".")))]
    if match := _NAMED.match(text):
        scheme, value = match.group(1).lower(), match.group(2)
        if value.isdigit():
            return [(scheme, (int(value),))]
        numbers = {_roman(value), ord(value.lower()) - ord("a") + 1 if len(value) == 1 else None}
        # Appendix C is the third and Part I the first: the smaller reading first
        return [(scheme, (n,)) for n in sorted(n for n in numbers if n is not None)]
    readings: list[_Reading] = []
    if match := _UPPER.match(text):
        value = match.group(1)
        if len(value) == 1:
            readings.append(("A.", (ord(value) - ord("A") + 1,)))
        if (number := _roman(value)) is not None:
            readings.append(("I.", (number,)))
    elif match := _PAREN.match(text):
        value = match.group(1)
        if value.isdigit():
            readings.append(("(1)", (int(value),)))
        else:
            if len(value) == 1:
                readings.append(("(a)", (ord(value) - ord("a") + 1,)))
            if (number := _roman(value)) is not None:
                readings.append(("(i)", (number,)))
    return readings


def _follows(first: list[_Reading], second: list[_Reading]) -> bool:
    """Whether ``second`` is the item after ``first`` in one list (1. then 2., (a) then (b))."""
    return any(
        k1 == k2 and len(o1) == len(o2) and o1[:-1] == o2[:-1] and o2[-1] == o1[-1] + 1
        for k1, o1 in first
        for k2, o2 in second
    )


def _next_number(open_: list[_Reading], readings: Sequence[_Reading]) -> _Reading | None:
    """The reading of a heading number that continues the numbering open where it stands, the
    open schemes (outermost first) closed below it; else one that starts a scheme under them (at
    one, or anywhere for a named division); else None. ``open_`` is updated for a continuation."""
    for scheme, ordinals in readings:
        at = next((k for k, (s, _) in enumerate(open_) if s == scheme), None)
        if at is None:
            continue
        last, n = open_[at][1], len(ordinals)
        sibling = (
            n <= len(last)
            and ordinals[: n - 1] == last[: n - 1]
            and ordinals[n - 1] == last[n - 1] + 1
        )
        child = n == len(last) + 1 and ordinals[:-1] == last and ordinals[-1] == 1
        if sibling or child:
            del open_[at:]
            return scheme, ordinals
    return next(
        (
            (scheme, ordinals)
            for scheme, ordinals in readings
            if all(s != scheme for s, _ in open_)
            and (scheme not in _FROM_ONE or all(o == 1 for o in ordinals))
        ),
        None,
    )


def _numbered(lines: Sequence[_Line], eligible: Sequence[int]) -> dict[int, int]:
    """The lines of ``eligible`` whose heading numbers run in sequence across the document, each
    with its level by its number's depth: 1.2.3 nests under 1.2, and a scheme met under another
    (Section under Article, (i) under (a)) nests under it. Numbered lines next to each other in
    one list (1. then 2.) are a list, not headings; a scheme with one heading is not structure."""
    readings = [_readings(line.text) for line in lines]
    listed = {
        k
        for i in range(len(lines) - 1)
        if readings[i] and readings[i + 1] and _follows(readings[i], readings[i + 1])
        for k in (i, i + 1)
    }
    order = [i for i in eligible if readings[i] and i not in listed]
    dropped: set[str] = set()
    while True:
        levels: dict[int, int] = {}
        schemes: dict[int, str] = {}
        open_: list[tuple[str, tuple[int, ...]]] = []  # each open scheme with its last ordinals
        for i in order:
            reading = _next_number(open_, [r for r in readings[i] if r[0] not in dropped])
            if reading is None:
                continue
            scheme, ordinals = reading
            if scheme in _BACK_MATTER:
                open_.clear()  # an appendix stands beside the chapters, not under one
            open_.append(reading)
            levels[i] = sum(len(o) for _, o in open_)
            schemes[i] = scheme
        counts = collections.Counter(schemes.values())
        weak = {s for s, c in counts.items() if c < 2}
        if not weak:
            return levels
        dropped |= weak


# -- visual cues -------------------------------------------------------------------------------------

_Style = tuple[float | None, bool, bool, int, str | None, str | None]


def _style(line: _Line) -> _Style:
    size = round(line.size, 1) if line.size else None
    return (size, line.bold, line.italic, line.underline, line.font, line.colour)


def _bodies(lines: Sequence[_Line]) -> dict[int | None, _Style]:
    """The body text style of each page (the style most of its text is set in), or of the whole
    document for a page with too little text to tell."""
    weights: dict[int | None, collections.Counter[_Style]] = collections.defaultdict(
        collections.Counter
    )
    whole: collections.Counter[_Style] = collections.Counter()
    for line in lines:
        weights[line.page][_style(line)] += len(line.text)
        whole[_style(line)] += len(line.text)
    overall = whole.most_common(1)[0][0]
    return {
        page: (counted.most_common(1)[0][0] if counted.total() >= _BODY_CHARS else overall)
        for page, counted in weights.items()
    }


def _cues(line: _Line, body: _Style, entries: set[str]) -> frozenset[str]:
    """What sets ``line`` apart from its page's body text: larger, bold, italic, underlined, all
    capitals, another font family or colour, standing alone, a colon over an indented block, or
    listed in the table of contents. A line set smaller than the body text heads nothing."""
    size, bold, italic, underline, font, colour = body
    if line.size and size and line.size < size * _SMALLER:
        return frozenset()
    cues: set[str] = set()
    if line.size and size and line.size > size * _LARGER:
        cues.add("size")
    if line.bold and not bold:
        cues.add("bold")
    if line.italic and not italic:
        cues.add("italic")
    if line.underline > underline:
        cues.add("underline")
    if line.font and font and line.font != font and not _MONOSPACE.search(line.font):
        cues.add("font")
    if line.colour and colour and line.colour != colour:
        cues.add("colour")
    letters = [c for c in line.text if c.isalpha()]
    if len(letters) >= 3 and all(c.isupper() for c in letters):
        cues.add("caps")
    if line.alone:
        cues.add("alone")
    if line.lead:
        cues.add("lead")
    if _norm(line.text) in entries:
        cues.add("listed")
    return frozenset(cues)


def _levels(lines: Sequence[_Line], entries: set[str]) -> tuple[dict[int, int], str]:
    """Each heading of ``lines`` with its level (1 outermost), and how they were found: what the
    author declared, with numbered headings nested under it; else heading numbers that run in
    sequence, with lines visual cues set apart placed between them; else the visual cues alone,
    ranked by size, then by how many cues a line carries; else none, by position."""
    declared = {i: line.level for i, line in enumerate(lines) if line.level is not None}
    candidates = [i for i, line in enumerate(lines) if line.level is None and _candidate(line)]
    numbering = _numbered(lines, sorted([*candidates, *declared]))
    numbered = {i: n for i, n in numbering.items() if i not in declared}
    if declared:
        levels: dict[int, int] = dict(declared)
        open_level, open_depth = 0, 0
        for i in sorted({*declared, *numbered}):
            if i in declared:
                open_level, open_depth = declared[i], numbering.get(i, 0)
            else:
                levels[i] = open_level + max(1, numbered[i] - open_depth)
        return levels, DECLARED
    if not candidates:
        return {}, POSITION
    bodies = _bodies(lines)
    cues = {i: _cues(lines[i], bodies[lines[i].page], entries) for i in candidates}
    styled = any(c & _FONT_CUES for c in cues.values())
    visual = [
        i
        for i in candidates
        if i not in numbered and (cues[i] & _STYLE_CUES if styled else cues[i])
    ]

    def rank(i: int) -> tuple[float, int]:
        weight = len(cues[i]) + max(0, lines[i].underline - 1)
        return (lines[i].size or 0.0) if "size" in cues[i] else 0.0, weight

    if not numbered:
        ranks = sorted({rank(i) for i in visual}, reverse=True)
        return {i: ranks.index(rank(i)) + 1 for i in visual}, (VISUAL if visual else POSITION)
    # Numbering is the structure; a line set apart more strongly than any numbered heading before
    # the first of them titles the document, one after them is a sibling of the outermost, one set
    # apart as a numbered heading is takes its level, and any other nests under the heading open.
    first, strongest = min(numbered), max(rank(i) for i in numbered)
    titles = [i for i in visual if i < first and rank(i) > strongest]
    title_ranks = sorted({rank(i) for i in titles}, reverse=True)
    shift = len(title_ranks)
    levels = {i: title_ranks.index(rank(i)) + 1 for i in titles}
    open_level = shift
    for i in sorted({*numbered, *visual} - set(titles)):
        if i in numbered:
            levels[i] = open_level = numbered[i] + shift
        elif rank(i) > strongest:
            levels[i] = shift + 1
        else:
            alike = [j for j in numbered if j < i and cues[j] == cues[i]]
            levels[i] = levels[max(alike)] if alike else open_level + 1
    return levels, NUMBERED


def _sections(lines: Sequence[_Line], *, by_page: bool = False) -> list[Section]:
    return _structured(lines, by_page=by_page)[0]


def _structured(lines: Sequence[_Line], *, by_page: bool = False) -> tuple[list[Section], str]:
    """``lines`` as sections, each heading found by :func:`_levels` opening one, and how they were
    found; a line that joins the line before it continues its paragraph. A document whose lines
    show no structure at all is one section, or with ``by_page`` a section to a page."""
    kept, entries = _left_out(lines)
    levels, basis = _levels(kept, entries)
    first_page = kept[0].page if kept else None
    sections: list[Section] = [Section(heading=None, page=first_page)]
    headings = _Headings()
    after_heading = True
    for i, line in enumerate(kept):
        if i in levels:
            heading = _clean(line.text.rstrip(":") if line.lead else line.text)
            sections.append(
                Section(
                    heading=heading or None, page=line.page, path=headings.at(levels[i], heading)
                )
            )
            after_heading = True
            continue
        if by_page and not levels and line.page != sections[-1].page:
            sections.append(Section(heading=None, page=line.page))
            after_heading = True
        section = sections[-1]
        joined = section.paragraphs and not isinstance(section.paragraphs[-1], Table)
        if line.joins and joined and not after_heading and not isinstance(line.text, Table):
            section.paragraphs[-1] = f"{section.paragraphs[-1]} {line.text}"
        else:
            section.paragraphs.append(line.text)
        after_heading = False
    return sections, basis


# -- a PDF's reading profile (REQ-2389, amended 2026-12-19) ---------------------------------------
#
# An unstructured PDF -- no bookmarks, no heading numbers that run in sequence, no lines set
# clearly apart -- may be given a reading profile by the org's model: the pages its table of
# contents and its index run over, and the style that marks each heading level. The rules apply
# it to every line as if the author had declared it. A profile that does not fit its document is
# refused by name (:func:`misfit`), and the rules read the document alone. Plain text with no
# structure is given one the same way: its table of contents and index named by line (plain text
# has no pages to speak of), its heading levels by the cues plain text carries.


class ProfileRefused(ValueError):
    """A reading profile that is not one, said naming why."""


#: How far a line's size may be from a heading level's, in points, and still be set in it.
_SIZE_GIVE = 0.25
#: The most heading levels a profile names.
_MOST_LEVELS = 6
#: A profile that makes more than one line in this many a heading does not fit its document.
_HEADING_SHARE = 3
#: The style fields a heading level may name: a PDF's, and plain text's (the cues it carries).
_PDF_FIELDS = ("size", "bold", "italic", "caps", "numbered", "font")
_TEXT_FIELDS = ("caps", "numbered", "underline", "alone", "lead", "words")
_STYLE_FIELDS = tuple(dict.fromkeys(_PDF_FIELDS + _TEXT_FIELDS))
#: The row of characters under a line of plain text, by its underline (extract._Line.underline).
_RULE_OF = {1: "-", 2: "="}
_UNDERLINE = {rule: underline for underline, rule in _RULE_OF.items()}
#: Where a profile's table of contents and index run: by page (a PDF) or by line (plain text).
PAGE, LINE = "page", "line"


@dataclass(frozen=True)
class HeadingStyle:
    """The style that marks one heading level: its ``size`` in points, whether it is ``bold``,
    ``italic`` or all capitals (``caps``), its font family (``font``), and the form of its heading
    number (``numbered``: an example such as ``1.2``, ``A.``, ``(a)``, ``Article 1``). Plain text's
    cues: the row of characters under it (``underline``: ``=`` or ``-``), whether it stands
    ``alone`` between blank lines, whether it is a ``lead`` (ending in a colon over an indented
    block), and the most ``words`` it has. A field left None says nothing; a level names at least
    one."""

    size: float | None = None
    bold: bool | None = None
    italic: bool | None = None
    caps: bool | None = None
    numbered: str | None = None
    font: str | None = None
    underline: str | None = None
    alone: bool | None = None
    lead: bool | None = None
    words: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {f: getattr(self, f) for f in _STYLE_FIELDS if getattr(self, f) is not None}


@dataclass(frozen=True)
class ReadingProfile:
    """How a PDF or plain text is read: where (first, last, from 1) its table of contents and its
    index run, each None when it has none, by page or by line (``unit``), and the style of each
    heading level, outermost first."""

    contents: tuple[int, int] | None = None
    index: tuple[int, int] | None = None
    levels: tuple[HeadingStyle, ...] = ()
    unit: str = PAGE

    def to_json(self) -> dict[str, Any]:
        def span(where: tuple[int, int] | None) -> dict[str, int] | None:
            if where is None:
                return None
            return {f"first_{self.unit}": where[0], f"last_{self.unit}": where[1]}

        return {
            "contents": span(self.contents),
            "index": span(self.index),
            "levels": [level.to_json() for level in self.levels],
        }

    @classmethod
    def from_json(cls, raw: Any) -> ReadingProfile:
        """``raw`` (:meth:`to_json`'s shape) as a profile, or :class:`ProfileRefused` naming the
        part that is not one."""
        if not isinstance(raw, dict):
            raise ProfileRefused("a reading profile is an object of contents, index and levels")
        unknown = sorted(set(raw) - {"contents", "index", "levels"})
        if unknown:
            raise ProfileRefused(f"a reading profile has no {unknown[0]!r}")
        levels = raw.get("levels") or []
        if not isinstance(levels, list):
            raise ProfileRefused("a reading profile's levels are a list, outermost first")
        if len(levels) > _MOST_LEVELS:
            raise ProfileRefused(f"a reading profile names at most {_MOST_LEVELS} heading levels")
        contents = _runs(raw.get("contents"), "table of contents")
        index = _runs(raw.get("index"), "index")
        units = {where[1] for where in (contents, index) if where is not None}
        if len(units) > 1:
            raise ProfileRefused("the table of contents and the index are both by page or by line")
        return cls(
            contents=None if contents is None else contents[0],
            index=None if index is None else index[0],
            levels=tuple(_heading_style(level, n) for n, level in enumerate(levels, start=1)),
            unit=units.pop() if units else PAGE,
        )


def _runs(raw: Any, what: str) -> tuple[tuple[int, int], str] | None:
    """Where ``what`` runs, by page (``first_page``, ``last_page``) or by line (``first_line``,
    ``last_line``), and which."""
    if raw is None:
        return None
    unit = LINE if isinstance(raw, dict) and "first_line" in raw else PAGE
    if not isinstance(raw, dict) or set(raw) != {f"first_{unit}", f"last_{unit}"}:
        raise ProfileRefused(
            f"the {what} is its first_page and last_page (or first_line and last_line), each "
            f"from 1, or null"
        )
    first, last = raw[f"first_{unit}"], raw[f"last_{unit}"]
    if not all(isinstance(p, int) and not isinstance(p, bool) and p >= 1 for p in (first, last)):
        raise ProfileRefused(
            f"the {what} is its first_{unit} and last_{unit}, each from 1, or null"
        )
    if first > last:
        raise ProfileRefused(
            f"the {what} ends on {unit} {last}, before it starts on {unit} {first}"
        )
    return (first, last), unit


def _heading_style(raw: Any, level: int) -> HeadingStyle:
    if not isinstance(raw, dict):
        raise ProfileRefused(f"heading level {level} is an object of style fields")
    unknown = sorted(set(raw) - set(_STYLE_FIELDS))
    if unknown:
        raise ProfileRefused(f"heading level {level} names {unknown[0]!r}, which is not a style")
    size = raw.get("size")
    if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float))):
        raise ProfileRefused(f"heading level {level}'s size is a number of points")
    for flag in ("bold", "italic", "caps", "alone", "lead"):
        if raw.get(flag) is not None and not isinstance(raw.get(flag), bool):
            raise ProfileRefused(f"heading level {level}'s {flag} is true, false or null")
    for named in ("numbered", "font"):
        value = raw.get(named)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ProfileRefused(f"heading level {level}'s {named} is text or null")
    underline = raw.get("underline")
    if underline is not None and underline not in _UNDERLINE:
        raise ProfileRefused(f"heading level {level}'s underline is = or -, or null")
    words = raw.get("words")
    if words is not None and (isinstance(words, bool) or not isinstance(words, int) or words < 1):
        raise ProfileRefused(f"heading level {level}'s words is a number of words from 1, or null")
    style = HeadingStyle(
        size=None if size is None else float(size),
        bold=raw.get("bold"),
        italic=raw.get("italic"),
        caps=raw.get("caps"),
        numbered=(raw.get("numbered") or "").strip() or None,
        font=(raw.get("font") or "").strip().lower() or None,
        underline=underline,
        alone=raw.get("alone"),
        lead=raw.get("lead"),
        words=words,
    )
    if not style.to_json():
        raise ProfileRefused(f"heading level {level} names no style")
    if style.numbered is not None:
        _number_forms(style.numbered, level)
    return style


def _number_forms(example: str, level: int) -> frozenset[tuple[str, int]]:
    """The heading numbers an example (``1.2``, ``A.``, ``(a)``) stands for: each scheme it may be
    read in, with its depth."""
    forms = frozenset((scheme, len(ordinals)) for scheme, ordinals in _readings(f"{example} X"))
    if not forms:
        raise ProfileRefused(
            f"heading level {level}'s numbered {example!r} is not a heading number such as 1.2, "
            f"A., (a) or Article 1"
        )
    return forms


def _all_caps(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters)


def _set_in(line: _Line, style: HeadingStyle, forms: frozenset[tuple[str, int]]) -> bool:
    """Whether ``line`` is set in the heading style ``style`` (its number in one of ``forms``)."""
    if style.size is not None and (line.size is None or abs(line.size - style.size) > _SIZE_GIVE):
        return False
    if style.bold is not None and line.bold != style.bold:
        return False
    if style.italic is not None and line.italic != style.italic:
        return False
    if style.caps is not None and _all_caps(line.text) != style.caps:
        return False
    if style.font is not None and (line.font or "").lower() != style.font:
        return False
    if style.underline is not None and line.underline != _UNDERLINE[style.underline]:
        return False
    if style.alone is not None and line.alone != style.alone:
        return False
    if style.lead is not None and line.lead != style.lead:
        return False
    if style.words is not None and len(line.text.split()) > style.words:
        return False
    return not forms or any((s, len(o)) in forms for s, o in _readings(line.text))


def _within(at: int | None, where: tuple[int, int] | None) -> bool:
    return at is not None and where is not None and where[0] <= at <= where[1]


def _profiled(lines: Sequence[_Line], profile: ReadingProfile) -> list[_Line]:
    """``lines`` as ``profile`` reads them: a line on its table of contents' or index's pages (or
    lines) is marked part of it, and a line that could be a heading takes the first level whose
    style it is set in, as if its author had declared it."""
    import dataclasses

    forms = [
        _number_forms(s.numbered, n) if s.numbered else frozenset()
        for n, s in enumerate(profile.levels, start=1)
    ]
    out: list[_Line] = []
    for number, line in enumerate(lines, start=1):
        line = dataclasses.replace(line)
        at = number if profile.unit == LINE else line.page
        if _within(at, profile.contents):
            line.marked = "contents"
        elif _within(at, profile.index):
            line.marked = "index"
        elif line.level is None and _candidate(line):
            for n, (style, form) in enumerate(zip(profile.levels, forms), start=1):
                if _set_in(line, style, form):
                    line.level = n
                    break
        out.append(line)
    return out


def misfit(profile: ReadingProfile, read: PdfLines) -> str | None:
    """Why ``profile`` does not fit the PDF or plain text ``read`` is, or None when it fits: it
    names a style the format does not carry, or places its table of contents or index by page in
    plain text or by line in a PDF; its table of contents or index runs past the document's end,
    overlaps the other or leaves out every line; a heading level set as the body text is (with no
    heading number to tell it), or that no line is set in; or so many lines set as headings that
    they are not headings but body text."""
    text = read.media_type == PLAIN
    format_, fields, unit = (
        ("plain text", _TEXT_FIELDS, LINE) if text else ("a PDF", _PDF_FIELDS, PAGE)
    )
    for n, style in enumerate(profile.levels, start=1):
        foreign = [f for f in style.to_json() if f not in fields]
        if foreign:
            return f"its heading level {n} names {foreign[0]}, which {format_} does not carry"
    spans = (("table of contents", profile.contents), ("index", profile.index))
    if any(span is not None for _, span in spans) and profile.unit != unit:
        return (
            f"it places its table of contents or index by {profile.unit}; {format_} is placed "
            f"by {unit}"
        )
    end = len(read.lines) if text else read.pages
    for what, span in spans:
        if span is not None and span[1] > end:
            return f"its {what} runs to {unit} {span[1]}, and the document has {end}"
    if profile.contents is not None and profile.index is not None:
        (a, b), (c, d) = profile.contents, profile.index
        if a <= d and c <= b:
            return f"its table of contents and its index run over the same {unit}s"
    if not profile.levels and profile.contents is None and profile.index is None:
        return "it names no table of contents, no index and no heading level"
    profiled = _profiled(read.lines, profile)
    body = [line for line in profiled if not line.marked]
    if not body:
        return f"it leaves out every {unit} of the document"
    size, bold, italic, _, font, _ = _most([(_style(line), len(line.text)) for line in body])
    words = statistics.median_low(len(line.text.split()) for line in body)
    text_style = _Line(
        " ".join(["body"] * max(words, 2)), size=size, bold=bold, italic=italic, font=font
    )
    for n, style in enumerate(profile.levels, start=1):
        said = ", ".join(f"{k} {v}" for k, v in style.to_json().items())
        if style.numbered is None and _set_in(text_style, style, frozenset()):
            return f"its heading level {n} ({said}) is the style of the body text"
        if not any(line.level == n for line in body):
            return f"no line of the document is set as its heading level {n} ({said})"
    headings = sum(1 for line in body if line.level is not None)
    if headings * _HEADING_SHARE > len(body):
        return (
            f"it makes {headings} of the document's {len(body)} lines headings: that is body "
            f"text, not headings"
        )
    return None


# -- a PDF's (or plain text's) lines, kept and sampled ---------------------------------------------


@dataclass(frozen=True)
class PdfLines:
    """A PDF, or plain text (``media_type`` :data:`PLAIN`), as lines before its structure is
    found: its title (None when it states none), its lines in reading order (a PDF's running
    headers, footers and page numbers already left out), and how many pages it has (plain text's
    form-feed pages)."""

    title: str | None
    lines: tuple[_Line, ...]
    pages: int
    media_type: str = PDF

    def to_bytes(self) -> bytes:
        """The lines kept compactly, for its reading to be redone without the file (a steward's
        correction of its profile)."""
        import json
        import zlib

        blank = _Line("")
        rows = [
            {f: v for f, v in vars(line).items() if v != getattr(blank, f) or f == "text"}
            for line in self.lines
        ]
        held = {
            "title": self.title,
            "pages": self.pages,
            "lines": rows,
            "media_type": self.media_type,
        }
        return zlib.compress(json.dumps(held, separators=(",", ":")).encode("utf-8"))

    @classmethod
    def from_bytes(cls, data: bytes) -> PdfLines:
        import json
        import zlib

        held = json.loads(zlib.decompress(data).decode("utf-8"))
        return cls(
            held["title"],
            tuple(_Line(**row) for row in held["lines"]),
            held["pages"],
            held["media_type"],
        )


#: The most lines a sample of a PDF sends its model: the first lines (where a table of contents
#: stands), the last (where an index stands), and the rest spread over the pages between.
SAMPLE_LINES = 300
_SAMPLE_HEAD, _SAMPLE_TAIL = 0.4, 0.2
#: The most characters of a line a sample sends.
_SAMPLE_CHARS = 120
_NUMBER_PREFIX = (_DECIMAL, _NAMED, _UPPER, _PAREN)


def _number_of(text: str) -> str | None:
    for form in _NUMBER_PREFIX:
        if match := form.match(text):
            return match.group(0).strip()
    return None


def _style_of(line: _Line) -> dict[str, Any]:
    return {
        "size": line.size,
        "bold": line.bold,
        "italic": line.italic,
        "caps": _all_caps(line.text),
        "font": line.font,
    }


def _cues_of(line: _Line) -> dict[str, Any]:
    """The cues a line of plain text carries (REQ-2389, amended 2026-12-19)."""
    return {
        "caps": _all_caps(line.text),
        "underline": _RULE_OF.get(line.underline),
        "alone": line.alone,
        "lead": line.lead,
    }


def pdf_sample(read: PdfLines) -> dict[str, Any]:
    """What the model is shown to decide a PDF's (or plain text's) reading profile: its pages and
    lines counted, its body text's style, and a sample of at most :data:`SAMPLE_LINES` lines, each
    with its page, text, style, number and whether it stands alone; for plain text, each line's
    cues (:func:`_cues_of`), its words counted and whether it opens a block."""
    lines = read.lines
    count = len(lines)
    if read.media_type == PLAIN:
        style_of: Callable[[_Line], dict[str, Any]] = _cues_of
    else:
        style_of = _style_of
    if count <= SAMPLE_LINES:
        chosen = list(range(count))
    else:
        head, tail = int(SAMPLE_LINES * _SAMPLE_HEAD), int(SAMPLE_LINES * _SAMPLE_TAIL)
        middle = SAMPLE_LINES - head - tail
        span = count - head - tail
        chosen = [
            *range(head),
            *(head + (k * span) // middle for k in range(middle)),
            *range(count - tail, count),
        ]
    body = dict(_most([(tuple(style_of(line).items()), len(line.text)) for line in lines]))
    if read.media_type == PLAIN:
        body["words"] = statistics.median_low(len(line.text.split()) for line in lines)
        return {
            "pages": read.pages,
            "lines": count,
            "body": body,
            "sample": [
                {
                    "line": k + 1,
                    "text": lines[k].text[:_SAMPLE_CHARS],
                    **style_of(lines[k]),
                    "words": len(lines[k].text.split()),
                    "opens": not lines[k].joins,
                    "number": _number_of(lines[k].text),
                }
                for k in chosen
            ],
        }
    return {
        "pages": read.pages,
        "lines": count,
        "body": body,
        "sample": [
            {
                "line": k + 1,
                "page": lines[k].page,
                "text": lines[k].text[:_SAMPLE_CHARS],
                **_style_of(lines[k]),
                "number": _number_of(lines[k].text),
                "alone": lines[k].alone,
            }
            for k in chosen
        ],
    }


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


class Table(str):
    """A table read as one paragraph (REQ-2389, amended 2026-12-19: a table is its own passage
    with its header): its ``lead`` -- its captions and its header line -- then its ``rows``, a
    line each. A passage cut from a table longer than a passage repeats its lead."""

    lead: tuple[str, ...]
    rows: tuple[str, ...]

    def __new__(cls, lead: Sequence[str], rows: Sequence[str]) -> Table:
        table = super().__new__(cls, "\n".join([*lead, *rows]))
        table.lead, table.rows = tuple(lead), tuple(rows)
        return table


def _table_rows(
    header: Sequence[_Row], rows: Sequence[_Row], captions: Sequence[str] = ()
) -> list[Table]:
    """A table as one paragraph (a :class:`Table`), or none when it holds no text: its
    ``captions``, its header line and its rows, each row written ``Label: value``. ``header``
    are its header rows: a column is labelled by the cells over it, outermost first, and a cell
    spanning several columns by each of them. A row that is one cell across the whole table is a
    caption, not a label or a labelled value. With no header row, or nothing beneath it, a row is
    its values."""
    width = max((c.column + c.span for row in [*header, *rows] for c in row), default=0)

    def across(row: _Row) -> bool:
        return width > 1 and len(row) == 1 and row[0].span >= width

    def values(row: _Row) -> str:
        return " | ".join(c.text for c in row if c.text)

    lead = [*captions, *(row[0].text for row in header if across(row) and row[0].text)]
    over = [row for row in header if not across(row)]
    if not over or not rows:
        written = [t for row in [*over, *rows] if (t := values(row))]
        return [Table(lead, written)] if lead or written else []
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

    written = [t for row in rows if (t := _labelled(row, label_of))]
    heads = " | ".join(n for n in named if n)
    return [Table([*lead, heads] if heads else lead, written)]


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
    fenced code block is text: neither a heading nor a table's. A paragraph of one line may be a
    numbered heading (REQ-2389, amended 2026-12-19); a paragraph of several lines (a list) is not."""
    title: str | None = None
    found: list[_Line] = []
    prose: list[str] = []

    def end_prose() -> None:
        for block in _BLANK_LINES.split("\n".join(prose)):
            if text := _clean(block):
                found.append(_Line(text, passage=len(block.strip().splitlines()) > 1))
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
            found.append(_Line(heading, level=level))
            if title is None and level == 1:
                title = heading
            at += 1
            continue
        elif (end := _md_table(lines, at)) > at:
            end_prose()
            rows = [_md_cells(row) for row in lines[at + 2 : end]]
            found.extend(_Line(r, passage=True) for r in _table_rows([_md_cells(line)], rows))
            at = end
            continue
        prose.append(line)
        at += 1
    end_prose()
    sections = _sections(found)
    if not any(s.paragraphs for s in sections):
        # A Markdown file whose only text is its headings (an uploaded test.md of "# test") holds
        # that text: each heading is read as the text of the section it heads.
        for section in sections:
            if heading := section.heading:
                section.paragraphs = [heading]
    return Document(title=title, sections=sections)


_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BLOCKS = frozenset({"p", "li", "pre", "blockquote", "td", "th", "dt", "dd", "figcaption"})
#: The blocks that are items of a list or cells of a table: never a heading.
_LIST_BLOCKS = frozenset({"li", "td", "th", "dt", "dd"})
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


def _markup_table(table: Any) -> list[Table] | None:
    """An HTML table as one paragraph, its caption first; None for one that lays out a page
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
    return _table_rows(_placed(heads), _placed(body), [c for c in captions if c])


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
    found: list[_Line] = []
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
                found.extend(_Line(r, passage=True) for r in rows)
        elif tag in _HEADINGS:
            heading = _clean(element.text_content())
            found.append(_Line(heading, level=int(tag[1])))
            if not title and tag == "h1":
                title = heading
        elif tag in _BLOCKS and not any(
            isinstance(a.tag, str) and a.tag in _BLOCKS for a in element.iterancestors()
        ):
            text = _clean(element.text_content())
            if text:
                found.append(_Line(text, passage=tag in _LIST_BLOCKS))
    sections = _sections(found)
    return Document(title=title or None, sections=sections)


#: A line that is a page number: 7, vii, Page 7, Page 7 of 9, 7 / 9, - 7 -.
_PAGE_NUMBER = re.compile(
    r"^[-–\s]*(?:page\s+)?(?:\d{1,4}|[ivxlc]{1,6})(?:\s*(?:of|/)\s*\d{1,4})?[-–\s]*$", re.I
)
#: How many lines at a page's head and at its foot may be a running header or footer.
_EDGE_LINES = 2
#: A line at the same place at the head or foot of this many pages runs (a chapter's header on
#: its own pages, a manual's name on every other page), as does one on most pages.
_RUNNING = 3
#: A running header stands at the same height on each page, give or take this many points.
_EDGE_DRIFT = 4
#: Two lines further apart than this many times their size stand apart: a paragraph break.
_APART = 1.5
_SUBSET = re.compile(r"^[A-Z]{6}\+")
_BOLD_NAME = re.compile(r"bold|black|heavy|semibold|demi", re.I)
_ITALIC_NAME = re.compile(r"italic|oblique", re.I)
#: A font descriptor's flag for a bold font, and the weight from which a font is bold.
_FORCE_BOLD, _BOLD_WEIGHT = 0x40000, 600
_ITALIC_FLAG = 0x40
#: What ends a sentence; a page's last line that does not end in one runs on onto the next page.
_SENTENCE_END = ".!?:;"


class _Shown(NamedTuple):
    """A piece of text a PDF page shows, where it stands and how it is set."""

    x: float
    y: float
    text: str
    size: float
    font: str | None
    bold: bool
    italic: bool
    colour: str | None
    #: How wide it is set, in points, by its font's widths.
    width: float


def _pdf_font(font: Any) -> tuple[str | None, bool, bool]:
    """A PDF font's family and whether it is bold and italic, by its name and its descriptor."""
    if font is None:
        return None, False, False
    name = _SUBSET.sub("", str(font.get("/BaseFont", "")).lstrip("/"))
    family = re.split(r"[-,]", name)[0].lower() or None
    bold, italic = bool(_BOLD_NAME.search(name)), bool(_ITALIC_NAME.search(name))
    descriptor = font.get("/FontDescriptor")
    if descriptor is not None:
        described = descriptor.get_object()
        flags = int(described.get("/Flags", 0))
        weight = described.get("/FontWeight")
        bold = (
            bold
            or bool(flags & _FORCE_BOLD)
            or (weight is not None and float(weight) >= _BOLD_WEIGHT)
        )
        italic = (
            italic or bool(flags & _ITALIC_FLAG) or float(described.get("/ItalicAngle", 0)) != 0
        )
    return family, bold, italic


def _colour(operator: bytes, operands: Sequence[Any]) -> str | None:
    """A fill colour as red, green and blue, from a colour operator (gray, RGB or CMYK)."""
    values = [float(v) for v in operands if isinstance(v, (int, float))]
    if operator == b"g" or len(values) == 1:
        rgb = values * 3 if values else []
    elif operator == b"k" or len(values) == 4:
        c, m, y, k = values
        rgb = [(1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)]
    else:
        rgb = values
    return " ".join(f"{v:.3f}" for v in rgb) if len(rgb) == 3 else None


def _times(a: Sequence[float], b: Sequence[float]) -> list[float]:
    """The product of two PDF matrices ``[a b c d e f]``."""
    return [
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    ]


def _shown(page: Any) -> list[_Shown]:
    """The text a PDF page shows, each piece with its position, size, font and fill colour."""
    import math

    from pypdf.generic._font import Font  # pypdf's own font widths, as its layout mode reads them

    shown: list[_Shown] = []
    fills: list[str | None] = [_colour(b"g", [0])]
    fonts: dict[int, tuple[str | None, bool, bool]] = {}
    metrics: dict[int, Font] = {}

    def operator(op: bytes, operands: Any, cm: Any, tm: Any) -> None:
        if op == b"q":
            fills.append(fills[-1])
        elif op == b"Q" and len(fills) > 1:
            fills.pop()
        elif op in (b"g", b"rg", b"k", b"sc", b"scn"):
            fills[-1] = _colour(op, operands) or fills[-1]

    def text(words: str, cm: Any, tm: Any, font: Any, size: float) -> None:
        words = words.replace("\n", " ")
        if not words.strip():
            return
        matrix = _times(tm, cm)
        if id(font) not in fonts:
            fonts[id(font)] = _pdf_font(font)
        family, bold, italic = fonts[id(font)]
        scale = math.hypot(matrix[2], matrix[3]) or 1.0
        width = 0.0
        if font is not None:
            if id(font) not in metrics:
                metrics[id(font)] = Font.from_font_resource(font)
            across = math.hypot(matrix[0], matrix[1])
            width = metrics[id(font)].get_text_width(words) / 1000 * size * across
        shown.append(
            _Shown(
                matrix[4], matrix[5], words, size * scale, family, bold, italic, fills[-1], width
            )
        )

    page.extract_text(visitor_text=text, visitor_operand_before=operator)
    return shown


def _most(values: Sequence[tuple[Any, int]]) -> Any:
    counted: collections.Counter[Any] = collections.Counter()
    for value, weight in values:
        counted[value] += weight
    return counted.most_common(1)[0][0]


#: Text further apart on a line than this many times its size stands in another table cell.
_CELL_GAP = 1.5
#: The most words a table cell holds; a line with a longer cell is prose set in columns.
_CELL_WORDS = 8
#: The fewest rows a PDF table has, its header row with them; and the most a page may set in
#: columns of prose (cells longer than :data:`_CELL_WORDS`) and still be read for tables.
_TABLE_ROWS, _PROSE_IN_COLUMNS = 3, 2


class _PdfCell(NamedTuple):
    x: float
    text: str


def _pdf_cells(row: Sequence[_Shown]) -> list[_PdfCell]:
    """A line's text as the cells it stands in: text set further apart than :data:`_CELL_GAP`
    times its size stands in another cell."""
    cells: list[tuple[float, float, list[str]]] = []
    for piece in sorted(row, key=lambda s: s.x):
        if cells and piece.x - cells[-1][1] < _CELL_GAP * piece.size:
            x, end, texts = cells[-1]
            cells[-1] = (x, max(end, piece.x + piece.width), [*texts, piece.text])
        else:
            cells.append((piece.x, piece.x + piece.width, [piece.text]))
    return [_PdfCell(x, text) for x, _, texts in cells if (text := _clean("".join(texts)))]


def _tabular(cells: Sequence[_PdfCell]) -> bool:
    """Whether a line's cells read as a table row's: two or more short cells, none running in
    leaders (an index or a table of contents set in columns)."""
    return len(cells) > 1 and all(
        len(c.text.split()) <= _CELL_WORDS and not _LEADERS.search(c.text) for c in cells
    )


def _columns(
    header: Sequence[_PdfCell], cells: Sequence[_PdfCell], size: float
) -> list[int] | None:
    """The column of ``header`` each of ``cells`` stands under -- the last whose cell starts at or
    before it -- or None when two stand under one column or one stands before the first."""
    under = [max((k for k, h in enumerate(header) if h.x - size <= c.x), default=-1) for c in cells]
    return under if under[0] >= 0 and len(set(under)) == len(under) else None


def _set_apart(header: Sequence[_Shown], body: Sequence[_Shown]) -> bool:
    """Whether a table's first line is its header row: set bolder or larger than the rows below
    it (a mix of fonts within the rows, as code beside prose, is not a header's cue)."""

    def style(pieces: Sequence[_Shown]) -> tuple[bool, float]:
        return _most([((p.bold, round(p.size, 1)), len(p.text)) for p in pieces])

    (head_bold, head_size), (body_bold, body_size) = style(header), style(body)
    return (head_bold and not body_bold) or head_size > body_size * _LARGER


def _pdf_tables(rows: Sequence[Sequence[_Shown]]) -> dict[int, tuple[int, list[Table]]]:
    """The tables a page sets (REQ-2389, amended 2026-12-19): from the line each opens on, the
    line after it and the table. A table is a run of at least :data:`_TABLE_ROWS` lines, close
    together, each of two or more short cells standing under the cells of its first line, which
    is its header row when it is set apart from the rows below it. A page that sets prose in
    columns holds none."""
    cells = [_pdf_cells(row) for row in rows]
    prose = sum(
        1
        for found in cells
        if len(found) > 1 and any(len(c.text.split()) > _CELL_WORDS for c in found)
    )
    if prose >= _PROSE_IN_COLUMNS:
        return {}
    tables: dict[int, tuple[int, list[Table]]] = {}
    at = 0
    while at < len(rows):
        header = cells[at]
        size = max(p.size for p in rows[at])
        end = at + 1
        placed: list[_Row] = []
        while end < len(rows) and _tabular(header) and _tabular(cells[end]):
            if rows[end - 1][0].y - rows[end][0].y > 2 * _APART * size:
                break
            under = _columns(header, cells[end], size)
            if under is None:
                break
            placed.append([_Cell(k, 1, c.text) for k, c in zip(under, cells[end])])
            end += 1
        if end - at >= _TABLE_ROWS:
            first = [_Cell(k, 1, c.text) for k, c in enumerate(header)]
            if _set_apart(rows[at], [p for row in rows[at + 1 : end] for p in row]):
                tables[at] = (end, _table_rows([first], placed))
            else:
                tables[at] = (end, _table_rows([], [first, *placed]))
            at = end
        else:
            at += 1
    return tables


def _pdf_lines(shown: Sequence[_Shown], number: int) -> list[tuple[float, _Line]]:
    """A page's text as lines, top to bottom, each with its height on the page and the style most
    of its text is set in (bold or italic only when all of it is); a table it sets is one line, a
    passage, at its last row's height."""
    rows: list[list[_Shown]] = []
    # pieces at one height are one line, in the order the page shows them (pypdf spaces them)
    for piece in sorted(shown, key=lambda s: -s.y):
        if rows and abs(rows[-1][0].y - piece.y) <= max(2.0, 0.3 * piece.size):
            rows[-1].append(piece)
        else:
            rows.append([piece])
    tables = _pdf_tables(rows)
    lines: list[tuple[float, _Line]] = []
    at = 0
    while at < len(rows):
        end, table = tables.get(at, (at + 1, []))
        pieces = [p for row in rows[at:end] for p in row]
        worded = [p for p in pieces if any(c.isalpha() for c in p.text)] or pieces
        weights = [len(p.text) for p in worded]
        style = {
            "page": number,
            "size": _most([(round(p.size, 1), w) for p, w in zip(worded, weights)]),
            "bold": all(p.bold for p in worded),
            "italic": all(p.italic for p in worded),
            "font": _most([(p.font, w) for p, w in zip(worded, weights)]),
            "colour": _most([(p.colour, w) for p, w in zip(worded, weights)]),
        }
        if at in tables:
            # a table is set in the style most of its text is, as a line is
            lines.extend((rows[end - 1][0].y, _Line(t, passage=True, **style)) for t in table)
        elif text := _clean("".join(p.text for p in rows[at])):
            lines.append((rows[at][0].y, _Line(text, **style)))
        at = end
    return lines


def _without_running_lines(pages: list[list[tuple[float, _Line]]]) -> None:
    """Takes out of ``pages`` their page numbers and their running headers and footers: a line
    repeated at the same place at the head or foot of most pages, or of several (a page number in
    it read as any number), and any line standing first or last on a page at a place such lines
    hold (a chapter's header on the one page it heads)."""

    def key(y: float, line: _Line) -> tuple[str, int]:
        return re.sub(r"\d+", "#", _norm(line.text)), round(y / _EDGE_DRIFT)

    def edges(lines: list[tuple[float, _Line]]) -> list[tuple[float, _Line]]:
        return [*lines[:_EDGE_LINES], *lines[-_EDGE_LINES:]]

    def runs(count: int) -> bool:
        return len(pages) > 1 and (count * 2 > len(pages) or count >= _RUNNING)

    counted = collections.Counter(
        k for lines in pages for k in {key(y, ln) for y, ln in edges(lines)}
    )
    repeated = {k for k, c in counted.items() if runs(c)}
    places: collections.Counter[tuple[str, int]] = collections.Counter()
    for lines in pages:
        for end, (y, ln) in (("head", lines[0]), ("foot", lines[-1])) if lines else ():
            if key(y, ln) in repeated:
                places[end, key(y, ln)[1]] += 1
    held = {place for place, c in places.items() if runs(c)}
    for lines in pages:
        running = {
            id(ln)
            for y, ln in edges(lines)
            if key(y, ln) in repeated or _PAGE_NUMBER.match(ln.text)
        }
        if lines:
            for end, (y, ln) in (("head", lines[0]), ("foot", lines[-1])):
                if (end, key(y, ln)[1]) in held:
                    running.add(id(ln))
        lines[:] = [(y, ln) for y, ln in lines if id(ln) not in running]


def _same_style(a: _Line, b: _Line) -> bool:
    return (a.size, a.bold, a.italic, a.font) == (b.size, b.bold, b.italic, b.font)


def _spaced(pages: list[list[tuple[float, _Line]]]) -> None:
    """Marks each line that continues the paragraph above it (set alike, close below it, or the
    run-on of a sentence the page before left open) and each short line standing alone."""
    previous: _Line | None = None
    for lines in pages:
        for k, (y, line) in enumerate(lines):
            size = line.size or 1.0
            above = lines[k - 1] if k else None
            below = lines[k + 1] if k + 1 < len(lines) else None
            apart_above = above is None or above[0] - y > _APART * max(size, above[1].size or 1.0)
            apart_below = below is None or y - below[0] > _APART * max(size, below[1].size or 1.0)
            before = above[1] if above is not None else previous
            if line.passage or (before is not None and before.passage):
                line.joins = False  # a table neither runs on from nor into a paragraph
            elif above is not None:
                line.joins = not apart_above and _same_style(above[1], line)
            elif previous is not None:
                line.joins = (
                    previous.text[-1] not in _SENTENCE_END
                    and line.text[0].islower()
                    and _same_style(previous, line)
                )
            line.alone = apart_above and apart_below and len(line.text) <= _HEADING_CHARS
            previous = line
    if previous is not None:
        previous.alone = False  # the document's last line heads nothing


def _pdf_link_rects(page: Any) -> list[tuple[float, float]]:
    """The heights a page's internal links span, when it holds several: a page of internal links
    is a table of contents."""
    spans: list[tuple[float, float]] = []
    for annotation in page.get("/Annots") or []:
        link = annotation.get_object()
        if link.get("/Subtype") != "/Link":
            continue
        action = link.get("/A")
        goes = action is not None and action.get_object().get("/S") == "/GoTo"
        if link.get("/Dest") is not None or goes:
            rect = [float(v) for v in link["/Rect"]]
            spans.append((min(rect[1], rect[3]), max(rect[1], rect[3])))
    return spans if len(spans) > 1 else []


def _bookmarks(reader: Any) -> list[tuple[int, str, int]]:
    """A PDF's bookmarks in order, each with its depth (1 outermost), title and page (from 1)."""
    marks: list[tuple[int, str, int]] = []

    def walk(items: Sequence[Any], depth: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
                continue
            page = reader.get_destination_page_number(item)
            title = _clean(str(item.title or ""))
            if title and page is not None and page >= 0:
                marks.append((depth, title, page + 1))

    walk(reader.outline, 1)
    return marks


def _on_or_after(line: _Line, page: int) -> bool:
    return line.page is not None and line.page >= page


def _bookmarked(lines: list[_Line], marks: Sequence[tuple[int, str, int]]) -> list[_Line]:
    """``lines`` with each bookmark declared: the line on its page that reads its title takes its
    level; a bookmark no line reads heads its page from the top."""
    out = list(lines)
    cursor = 0
    for depth, title, page in marks:
        wanted = _norm(title)
        at = next(
            (
                k
                for k in range(cursor, len(out))
                if out[k].page == page and _norm(out[k].text) == wanted
            ),
            None,
        )
        if at is not None:
            out[at].level = depth
            out[at].joins = False
        else:
            at = next(
                (k for k in range(cursor, len(out)) if _on_or_after(out[k], page)),
                len(out),
            )
            out.insert(at, _Line(title, page=page, level=depth))
        cursor = at + 1
    return out


#: A line of = or - characters under a line of text, underlining it (= the stronger).
_TEXT_RULE = re.compile(r"^\s*(={3,}|-{3,})\s*$")


def _indent(row: str) -> int:
    return len(row) - len(row.lstrip())


def _read_plain(text: str) -> Document:
    """Plain text read like a PDF (REQ-2389, amended 2026-12-19): its heading numbers, then the
    cues plain text carries -- a short line standing alone between blank lines, all capitals, a
    line underlined by a row of = or - characters, a line ending in a colon over an indented
    block -- with its table of contents and index left out; paragraphs are its blank-line runs.
    Text with no structure is one section, or a section to a page when form feeds break it. Its
    ``structure`` says how its sections were found."""
    return pdf_document(_plain_lines(text))


def text_lines(content: bytes, name: str, charset: str | None = None) -> PdfLines:
    """Plain text as its lines, each with the cues it carries (REQ-2389, amended 2026-12-19)."""
    return _plain_lines(_text(content, charset, name))


def _plain_lines(text: str) -> PdfLines:
    pages = text.split("\f")
    lines: list[_Line] = []
    for number, page in enumerate(pages, start=1):
        for block in _BLANK_LINES.split(page):
            rows: list[tuple[str, int]] = []  # each line and its underline
            for row in block.splitlines():
                rule = _TEXT_RULE.match(row)
                if rule and rows and not rows[-1][1]:
                    rows[-1] = (rows[-1][0], 2 if rule.group(1)[0] == "=" else 1)
                elif row.strip():
                    rows.append((row, 0))
            for k, (row, underline) in enumerate(rows):
                lead = (
                    row.rstrip().endswith(":")
                    and k + 1 < len(rows)
                    and _indent(rows[k + 1][0]) > _indent(row)
                )
                lines.append(
                    _Line(
                        _clean(row),
                        page=number if len(pages) > 1 else None,
                        underline=underline,
                        alone=len(rows) == 1 and len(_clean(row)) <= _HEADING_CHARS,
                        lead=lead,
                        joins=k > 0,
                    )
                )
    if lines:
        lines[-1].alone = False  # the document's last line heads nothing
    return PdfLines(title=None, lines=tuple(lines), pages=len(pages), media_type=PLAIN)


def _read_pdf(content: bytes, name: str) -> Document:
    """A PDF by its structure (REQ-2389, amended 2026-12-19): its bookmarks when it has them,
    else its heading numbers and the lines set apart from its body text (by size, weight, slant,
    font, colour, or a short line standing alone); its running headers and footers, page numbers,
    table of contents and index left out. A section runs on across a page break; a PDF with no
    structure is read a section to a page."""
    return pdf_document(pdf_lines(content, name))


def pdf_document(read: PdfLines, profile: ReadingProfile | None = None) -> Document:
    """A PDF's (or plain text's) sections from its lines: by ``profile`` when one is given, else
    by the rules alone. Its ``structure`` says which (:data:`PROFILE` for a profile). A PDF with
    no structure is read a section to a page; plain text so only when form feeds break it."""
    lines = list(read.lines) if profile is None else _profiled(read.lines, profile)
    by_page = read.media_type != PLAIN or read.pages > 1
    sections, basis = _structured(lines, by_page=by_page)
    return Document(
        title=read.title, sections=sections, structure=PROFILE if profile is not None else basis
    )


def pdf_lines(content: bytes, name: str) -> PdfLines:
    """A PDF as its lines, each with its page, style and spacing, its bookmarks declared on the
    lines they name, and its running headers, footers and page numbers left out."""
    import io

    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise UnreadableDocument(f"{name!r} is an encrypted PDF")
        pages: list[list[tuple[float, _Line]]] = []
        for number, page in enumerate(reader.pages, start=1):
            lines = _pdf_lines(_shown(page), number)
            for low, high in _pdf_link_rects(page):
                for y, line in lines:
                    if low - 2 <= y <= high + 2:
                        line.marked = "contents"
            pages.append(lines)
        marks = _bookmarks(reader)
        metadata = reader.metadata
    except PdfReadError as exc:
        raise UnreadableDocument(f"{name!r} is not a PDF that can be read: {exc}") from None
    _without_running_lines(pages)
    _spaced(pages)
    lines = _bookmarked([line for page in pages for _, line in page], marks)
    title = _clean(metadata.title) if metadata is not None and metadata.title else None
    return PdfLines(title=title or None, lines=tuple(lines), pages=len(pages))


def _word_rows(table: Any) -> list[Table]:
    """A Word table as one paragraph. Its header rows are those it marks to repeat on each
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


#: Word's styles for a table of contents (TOC 1-9, TOC Heading, Table of Figures) and an index.
_WORD_CONTENTS = re.compile(r"^(?:toc\b|table of figures)", re.I)
_WORD_INDEX = re.compile(r"^index\b", re.I)
#: The field codes of a table of contents (and of figures) and of an index.
_WORD_FIELDS = {"TOC": "contents", "INDEX": "index"}


def _word_field(instruction: str) -> str | None:
    words = instruction.split()
    return _WORD_FIELDS.get(words[0].upper()) if words else None


def _word_style(
    paragraph: Any, run_value: Callable[[Any], Any], style_value: Callable[[Any], Any]
) -> list[Any]:
    """A styling property of each of ``paragraph``'s runs that holds text: the run's own, else
    its paragraph style's."""
    inherited = style_value(paragraph.style.font) if paragraph.style is not None else None
    values = []
    for run in paragraph.runs:
        if run.text.strip():
            own = run_value(run.font)
            values.append(inherited if own is None else own)
    return values


def _word_line(paragraph: Any, text: str) -> _Line:
    """A Word paragraph as a line, with the styling all of its text is set in."""
    sizes = [
        s.pt for s in _word_style(paragraph, lambda f: f.size, lambda f: f.size) if s is not None
    ]
    fonts = [f for f in _word_style(paragraph, lambda f: f.name, lambda f: f.name) if f]
    return _Line(
        text,
        size=max(sizes) if sizes else None,
        bold=all(_word_style(paragraph, lambda f: f.bold, lambda f: f.bold) or [False]),
        italic=all(_word_style(paragraph, lambda f: f.italic, lambda f: f.italic) or [False]),
        underline=int(
            all(_word_style(paragraph, lambda f: f.underline, lambda f: f.underline) or [False])
        ),
        font=fonts[0] if fonts and len(set(fonts)) == 1 else None,
    )


def _read_word(content: bytes, name: str) -> Document:
    """A Word (.docx) document by its heading styles, its tables where they stand; a ``Title``
    paragraph titles it when its properties do not. Its table of contents and index (their
    fields or styles) are left out, and with no heading styles its heading numbers and the
    paragraphs set apart from its body text are its headings (REQ-2389, amended 2026-12-19)."""
    import io
    import zipfile

    import docx
    from docx.opc.exceptions import PackageNotFoundError
    from docx.oxml.ns import qn
    from docx.table import Table

    try:
        word = docx.Document(io.BytesIO(content))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise UnreadableDocument(
            f"{name!r} is not a Word document that can be read: {exc}"
        ) from None
    title = _clean(word.core_properties.title or "") or None
    found: list[_Line] = []
    fields: list[str] = []  # the instructions of the fields open where the document is read
    for block in word.iter_inner_content():
        if isinstance(block, Table):
            found.extend(_Line(r, passage=True) for r in _word_rows(block))
            continue
        within = {_word_field(f) for f in fields} - {None}
        for element in block._p.iter():
            if element.tag == qn("w:fldChar"):
                kind = element.get(qn("w:fldCharType"))
                if kind == "begin":
                    fields.append("")
                elif kind == "end" and fields:
                    fields.pop()
            elif element.tag == qn("w:instrText") and fields:
                fields[-1] += element.text or ""
                within.add(_word_field(fields[-1]))
            elif element.tag == qn("w:fldSimple"):
                within.add(_word_field(element.get(qn("w:instr")) or ""))
        within.discard(None)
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
        line = _word_line(block, text)
        if within:
            line.marked = "index" if "index" in within else "contents"
        elif _WORD_CONTENTS.match(style):
            line.marked = "contents"
        elif _WORD_INDEX.match(style):
            line.marked = "index"
        elif style == "Title":
            title = title or text
            continue
        elif style.startswith("Heading"):
            numbered = _WORD_LEVEL.match(style)
            line.level = int(numbered.group(1)) if numbered else 1
        found.append(line)
    return Document(title=title, sections=_sections(found))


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


def _slide_table_rows(table: Any) -> list[Table]:
    """A slide table as one paragraph; its first row is its header row when the table's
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


def _in_reading_order(shapes: Any) -> list[Any]:
    """A slide's shapes top to bottom, then left to right. A shape that states no position (a
    placeholder whose layout gives none) reads first, as PowerPoint draws it at the top left."""
    return sorted(shapes, key=lambda shape: (shape.top or 0, shape.left or 0))


def _slide_line(paragraph: Any, text: str, number: int) -> _Line:
    """A slide paragraph as a line, with the styling all of its text is set in where its runs
    state it (an inherited size or colour is not known here)."""
    from pptx.enum.dml import MSO_COLOR_TYPE

    fonts = [run.font for run in paragraph.runs if run.text.strip()]
    sizes = [f.size.pt for f in fonts if f.size is not None]
    names = {f.name for f in fonts if f.name}
    colours = {str(f.color.rgb) for f in fonts if f.color.type == MSO_COLOR_TYPE.RGB}
    return _Line(
        text,
        page=number,
        size=max(sizes) if fonts and len(sizes) == len(fonts) else None,
        bold=bool(fonts) and all(f.bold for f in fonts),
        italic=bool(fonts) and all(f.italic for f in fonts),
        underline=int(bool(fonts) and all(f.underline for f in fonts)),
        font=names.pop() if len(names) == 1 else None,
        colour=colours.pop() if len(colours) == 1 else None,
    )


def _slide_lines(shape: Any, number: int) -> list[_Line]:
    """A slide shape's text as lines: a text frame's paragraphs -- a subtitle's declared a
    subheader, as is a body paragraph with deeper outline levels under it -- a table's rows (each
    a passage, labelled by its header), and a group's shapes in reading order."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        return [
            line
            for inner in _in_reading_order(shape.shapes)
            for line in _slide_lines(inner, number)
        ]
    if shape.has_table:
        return [_Line(row, page=number, passage=True) for row in _slide_table_rows(shape.table)]
    if not shape.has_text_frame:
        return []
    kind = shape.placeholder_format.type if shape.is_placeholder else None
    written = [(p, t) for p in shape.text_frame.paragraphs if (t := _clean(p.text))]
    lines = []
    for k, (paragraph, text) in enumerate(written):
        line = _slide_line(paragraph, text, number)
        if kind == PP_PLACEHOLDER.SUBTITLE:
            line.level = 1
        elif (
            kind in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT)
            and k + 1 < len(written)
            and written[k + 1][0].level > paragraph.level
        ):
            line.level = paragraph.level + 1
        lines.append(line)
    return lines


def _read_powerpoint(content: bytes, name: str) -> Document:
    """A PowerPoint deck (.pptx) by its slides (REQ-2389, amended 2026-12-19): each slide a
    section on its page (its number) headed by its title, ``Slide N`` without one. Within a slide
    its subtitle and outline levels are subheaders, else the text boxes set apart from the slide's
    body text (larger, bold, ...), ranked by size; its shapes read top to bottom, then left to
    right; a table's rows are passages labelled by its header; its speaker notes are a ``Notes``
    subsection."""
    show = _open_powerpoint(content, name)
    title = _clean(show.core_properties.title or "") or None
    sections: list[Section] = []
    for number, slide in enumerate(show.slides, start=1):
        title_shape = slide.shapes.title
        heading = (_clean(title_shape.text_frame.text) if title_shape is not None else "") or (
            f"Slide {number}"
        )
        lines = [
            line
            for shape in _in_reading_order(slide.shapes)
            if title_shape is None or shape.shape_id != title_shape.shape_id
            for line in _slide_lines(shape, number)
        ]
        within = _sections(lines)
        sections.append(Section(heading, number, within[0].paragraphs, (heading,)))
        for inner in within[1:]:
            sections.append(
                Section(inner.heading, number, inner.paragraphs, (heading, *inner.path))
            )
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame) is not None:
            said = [t for p in notes.paragraphs if (t := _clean(p.text))]
            sections.append(Section("Notes", number, said, (heading, "Notes")))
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
    (``HED`` with ``PSPACE``) are paragraphs; a table (``GPOTABLE``'s rows, or ``TABLE``) is
    one paragraph. A division's heading path is the divisions it sits in, and a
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
        rows: list[_Row] = []  # a GPOTABLE's rows read so far, one paragraph when they end

        def end_rows() -> None:
            if rows:
                sections[-1].paragraphs.extend(_table_rows([columns] if columns else [], rows))
                rows.clear()

        for child in element:
            tag = child.tag if isinstance(child.tag, str) else ""
            if not tag or tag in _ECFR_DROPPED or tag == "HEAD":
                continue
            if tag != "ROW":
                end_rows()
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
                rows.append(
                    [_Cell(i, 1, _clean("".join(c.itertext()))) for i, c in enumerate(child)]
                )
            elif _tag(child) == "table" and (table := _markup_table(child)) is not None:
                sections[-1].paragraphs.extend(table)
            else:
                walk(child, division_heading, path)
        end_rows()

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
