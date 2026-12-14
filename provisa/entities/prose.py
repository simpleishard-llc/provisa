# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8adad858-b353-470f-98fc-b04bb318095d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): which
columns of a table being registered read as prose, decided from a sample of their values.

:func:`judge_column` is the one decision, its rules the constants below. It sits beside
:func:`provisa.entities.groundings.is_prose`, which says whether a *registered* column is prose
(tagged, or longer than a length): this one proposes the tag that function reads. :func:`propose`
adds what embedding needs of the table: a key, and a way to follow edits. Nothing is read here;
:mod:`provisa.discovery.text_sample` reads the sample.
"""

# Requirements: REQ-2282, REQ-2147

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from provisa.core.glossary import infer_key, own_key_rank, raw_words
from provisa.core.ir_types import to_ir
from provisa.core.nl_timestamp import DATE_AND_TIME_IR
from provisa.core.registration_tags import suggested_technical
from provisa.entities.groundings import declared_length
from provisa.profiler.classify import Kind, judge
from provisa.security.masking import is_text_type

#: The rows one read of the table samples, and the characters of each value it takes.
SAMPLE_ROWS = 1000
SAMPLE_CHARS = 500
#: A column is judged on its first so many values that are not null, and on no fewer than the least.
JUDGED_VALUES = 100
LEAST_VALUES = 10
#: A text type that declares a length declares at least this many characters.
LEAST_DECLARED_LENGTH = 200
#: The values' median count of words, and the share of them that differ from each other.
LEAST_WORDS = 5.0
LEAST_DIFFERENT = 0.70
#: The line: a column under one of the two but not under these is decided by its name.
LINE_WORDS = 3.0
LINE_DIFFERENT = 0.50
#: The share of the values that are plain language, and of a value's words that are written in
#: letters for it to be so.
LEAST_LANGUAGE = 0.80
LEAST_LETTERED = 0.70

#: The words of a column name that say its values are prose.
PROSE_NAME_WORDS = frozenset(
    {
        "abstract",
        "body",
        "comment",
        "comments",
        "description",
        "descriptions",
        "details",
        "explanation",
        "feedback",
        "instructions",
        "message",
        "narrative",
        "note",
        "notes",
        "remark",
        "remarks",
        "review",
        "summary",
        "text",
        "transcript",
    }
)

#: The words a last-modified time is named by: each word of the name is one of these, and one of
#: them says the row changed.
_CHANGE_WORDS = frozenset(
    {"changed", "edited", "modified", "modstamp", "mtime", "update", "updated"}
)
_AROUND_CHANGE = frozenset(
    {"at", "date", "datetime", "dt", "last", "on", "record", "row", "sys", "system"}
    | {"time", "timestamp", "ts", "utc"}
)

#: The reasons a column is ticked or left unticked; each is worded by the form.
PROSE = "prose"
PROSE_BY_NAME = "prose_by_name"
SENSITIVE = "sensitive"
SHORT_TYPE = "short_type"
TOO_FEW = "too_few"
FEW_WORDS = "few_words"
REPEATS = "repeats"
NOT_LANGUAGE = "not_language"


@dataclass(frozen=True)
class SampledColumn:
    """A column of the table being registered, as its source lists it."""

    name: str
    data_type: str
    native_type: str | None = None
    subtype: str | None = None
    primary_key: bool = False
    #: Where a document source's nested field is read from (REQ-1982); None for a top-level one.
    path: str | None = None
    #: The length its source's catalog states beside the type, which then does not carry it.
    length: int | None = None


@dataclass(frozen=True)
class Judgement:
    """What the sample says of one text column: whether it is prose, why, and what was measured
    (None where it was not judged on it)."""

    column: str
    prose: bool
    reason: str
    values: int = 0
    words: float | None = None
    different: float | None = None
    #: What its values are instead: a classification kind's label, or ``json``, ``markup``,
    #: ``address`` or ``code``.
    found: str | None = None


@dataclass(frozen=True)
class Proposal:
    """What registration proposes for one table's text."""

    columns: tuple[Judgement, ...]
    #: The table's key, as its source or its registration declares it. Without one nothing of the
    #: table can be embedded and no column is ticked.
    key: tuple[str, ...]
    #: The key the sample suggests for a table with none.
    suggested_key: str | None
    #: Whether an edited text is followed as it stands: the source feeds its own changes.
    updates_followed: bool
    #: The column the sample suggests as the row's last-modified time (``nl_timestamp``).
    suggested_timestamp: str | None

    @property
    def ticked(self) -> tuple[str, ...]:
        """The columns registration ticks ``natural_language``."""
        return tuple(j.column for j in self.columns if j.prose) if self.key else ()


def length_declared(column: SampledColumn) -> int | None:
    """The length ``column``'s type declares; None for an unbounded one. A PostgreSQL
    ``varchar(n)`` registers as text and keeps its own type beside it (REQ-1961); MySQL, SQL Server
    and Oracle list a type's name alone."""
    if column.length is not None:
        return column.length
    own = declared_length(column.native_type) if column.native_type else None
    return own if own is not None else declared_length(column.data_type)


def may_hold_prose(column: SampledColumn) -> bool:
    """Whether ``column``'s type allows prose: text with no subtype, of no length or a long one."""
    if not is_text_type(column.data_type) or column.subtype is not None:
        return False
    length = length_declared(column)
    return length is None or length >= LEAST_DECLARED_LENGTH


# -- one value -------------------------------------------------------------------------------------

#: Scripts written with no space between words: a run of them is counted as a word for every two
#: characters (Chinese, Japanese, Thai, Lao, Burmese, Khmer).
_UNSPACED = re.compile("[฀-໿က-႟ក-៿぀-ヿ㐀-鿿]+")
_LETTERED = re.compile(r"[^\W\d_]{1,30}(?:['’\-/][^\W\d_]{1,30})*")
_EDGES = re.compile(r"^[^\w]+|[^\w]+$")
_JSON_START = re.compile(
    r"\{\s*(?:\"|\})|\[\s*(?:[\{\[\]\"]|-?\d+(?:\.\d+)?\s*[,\]]|true|false|null)"
)
_TAG = re.compile(r"</?[a-zA-Z][\w:-]*(?:\s[^<>]*)?/?>|<!--|<!doctype|<\?xml", re.IGNORECASE)
_ADDRESS = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+|[^\s@]+@[^\s@]+\.\w+|(?:[a-z]:)?[\\/]\S+", re.I
)


def word_count(value: str) -> int:
    """The words of ``value``."""
    unspaced = sum((len(run) + 1) // 2 for run in _UNSPACED.findall(value))
    return unspaced + len(_UNSPACED.sub(" ", value).split())


def _is_json(value: str) -> bool:
    if _JSON_START.match(value) is None:
        return False
    if len(value) >= SAMPLE_CHARS:
        return True  # cut short, so it cannot be parsed: it starts as one
    try:
        json.loads(value)
    except ValueError:
        return False
    return True


def other_than_language(value: str) -> str | None:
    """What ``value`` is when it is not plain language: ``json``, ``markup``, ``address`` (web,
    mail or file addresses) or ``code`` (identifiers, numbers, encoded data); None when it is."""
    text = value.strip()
    if _is_json(text):
        return "json"
    tags = _TAG.findall(text)
    if tags and (len(tags) > 1 or _TAG.match(text)):
        return "markup"
    tokens = text.split()
    if 2 * sum(1 for t in tokens if _ADDRESS.fullmatch(t)) >= len(tokens):
        return "address"
    bare = [b for t in _UNSPACED.sub(" ", text).split() if (b := _EDGES.sub("", t))]
    lettered = sum(1 for b in bare if _LETTERED.fullmatch(b))
    unspaced = sum((len(run) + 1) // 2 for run in _UNSPACED.findall(text))
    counted = len(bare) + unspaced
    if counted == 0 or (lettered + unspaced) / counted < LEAST_LETTERED:
        return "code"
    return None


# -- one column ------------------------------------------------------------------------------------


def judge_column(
    column: SampledColumn, values: Sequence[str | None], kinds: tuple[Kind, ...]
) -> Judgement:
    """Whether ``column`` reads as prose, on ``values`` (its sampled values in row order). The type
    allows it, the values have the words and differ, and they are plain language; the name
    decides only a column short of the words or the difference but on the line. ``kinds``: the
    org's classification kinds; a column of a sensitive one is never prose."""
    if not may_hold_prose(column):
        return Judgement(column.name, False, SHORT_TYPE)
    # A value of nothing but spaces holds no text, as a null holds none.
    judged = [v for v in values if v is not None and v.strip()][:JUDGED_VALUES]
    if len(judged) < LEAST_VALUES:
        return Judgement(column.name, False, TOO_FEW, len(judged))
    words = float(statistics.median(word_count(v) for v in judged))
    different = len({v.strip() for v in judged}) / len(judged)

    def decided(prose: bool, reason: str, found: str | None = None) -> Judgement:
        return Judgement(column.name, prose, reason, len(judged), words, different, found)

    matches = judge("text", judged, kinds).matches
    sensitive = next((m.kind for m in matches if m.kind.sensitive), None)
    if sensitive is not None:
        return decided(False, SENSITIVE, sensitive.label)
    if matches:
        return decided(False, NOT_LANGUAGE, matches[0].kind.label)
    others = [o for v in judged if (o := other_than_language(v)) is not None]
    if 1 - len(others) / len(judged) < LEAST_LANGUAGE:
        return decided(False, NOT_LANGUAGE, statistics.mode(others))
    if words >= LEAST_WORDS and different >= LEAST_DIFFERENT:
        return decided(True, PROSE)
    named = bool(PROSE_NAME_WORDS & set(raw_words(column.name)))
    if named and words >= LINE_WORDS and different >= LINE_DIFFERENT:
        return decided(True, PROSE_BY_NAME)
    return decided(False, FEW_WORDS if words < LEAST_WORDS else REPEATS)


# -- the table -------------------------------------------------------------------------------------


def names_a_change(column: SampledColumn) -> bool:
    """Whether ``column`` is named and typed as its row's last-modified time."""
    words = set(raw_words(column.name))
    return (
        to_ir(column.data_type) in DATE_AND_TIME_IR
        and bool(words & _CHANGE_WORDS)
        and words <= _CHANGE_WORDS | _AROUND_CHANGE
        and not suggested_technical(column.name, column.data_type)
    )


def sampled_columns(columns: Sequence[SampledColumn], table_name: str) -> list[SampledColumn]:
    """The columns the one read takes: each whose type allows prose and, when there is one, those
    that may be the table's last-modified time and, for a table with no key, its key. None: no
    column may hold prose, and there is nothing to read."""
    if not any(may_hold_prose(c) for c in columns):
        return []
    keyless = not any(c.primary_key for c in columns)
    return [
        c
        for c in columns
        if may_hold_prose(c)
        or names_a_change(c)
        or (keyless and own_key_rank(c.name, table_name) is not None)
    ]


def propose(
    columns: Sequence[SampledColumn],
    sample: Mapping[str, Sequence[object]],  # object-ok: a source's values, of any type
    table_name: str,
    kinds: tuple[Kind, ...],
    *,
    updates_followed: bool,
) -> Proposal:
    """What registration proposes for ``table_name``: each text column judged on ``sample`` (the
    values read of each column of :func:`sampled_columns`, in row order)."""
    judged = [
        judge_column(c, [None if v is None else str(v) for v in sample.get(c.name, ())], kinds)
        for c in columns
        if is_text_type(c.data_type) and c.subtype is None
    ]
    key = tuple(c.name for c in columns if c.primary_key)
    full = {c: v for c, v in sample.items() if len(v) >= LEAST_VALUES and None not in v}
    unique = {c for c, v in full.items() if len({str(x) for x in v}) == len(v)}
    suggested = None if key else infer_key([c.name for c in columns], unique, table_name)
    changed = next((c.name for c in columns if c.name in full and names_a_change(c)), None)
    return Proposal(
        columns=tuple(judged),
        key=key,
        suggested_key=suggested,
        updates_followed=updates_followed,
        suggested_timestamp=changed,
    )
