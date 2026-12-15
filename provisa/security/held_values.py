# Copyright (c) 2026 Kenneth Stott
# Canary: a0c41e87-fbee-44ec-9ee4-c33ff472b3cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Finding held values in text (REQ-2087), at a cost that follows the text and not how many values
are held.

A value is looked for as a whole token only: an edge of it that can be part of an identifier has no
identifier character beside it, so ``provisa`` inside ``provisa_cache`` is none. The text is cut
into its words, and each is looked up in a table of the values by one word of each; a word of the
table is then compared with the value it stands for.

The text is read as written, and again as each form it carries decodes to (:func:`readings`): a
URL's or a form's ``%XX`` and ``+``, the escapes of JSON and of a Python ``repr``, SQL's doubled
quotes, and the NULs of UTF-16 text. Base64 is decoded token by token (an ``Authorization: Basic``
header, a SASL answer). So a value is found however a driver, a header or a log line wrote it, and
an escape beside it is no part of its word."""

# Requirements: REQ-2087

from __future__ import annotations

import binascii
import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import NamedTuple

_WORD = re.compile(r"\w+")
#: A value with no word in it is looked up by its first characters, this many.
_PUNCTUATION_KEY = 4
_PUNCTUATION = re.compile(r"\W{4,}")

# --- the table of the values --------------------------------------------------------------------


class Index(NamedTuple):
    """The values held, each by its longest word: word -> (the word's offset in the value, the
    value). Never changed: :func:`changed` makes the next one, and a reader keeps the one it has."""

    by_word: dict[str, tuple[tuple[int, str], ...]]
    #: Values of punctuation alone, by their first characters.
    wordless: dict[str, tuple[str, ...]]


NOTHING = Index({}, {})


def _key(value: str) -> tuple[str, int] | None:
    """The word ``value`` is looked up by, and where in it the word stands."""
    longest = max(_WORD.finditer(value), key=lambda m: len(m.group()), default=None)
    return None if longest is None else (longest.group(), longest.start())


def changed(index: Index, added: Iterable[str], removed: Iterable[str]) -> Index:
    """``index`` with the values ``added`` and without those ``removed``."""
    by_word, wordless = dict(index.by_word), dict(index.wordless)
    for value in removed:
        key = _key(value)
        if key is None:
            rest = tuple(v for v in wordless.pop(value[:_PUNCTUATION_KEY], ()) if v != value)
            if rest:
                wordless[value[:_PUNCTUATION_KEY]] = rest
        else:
            kept = tuple(entry for entry in by_word.pop(key[0], ()) if entry[1] != value)
            if kept:
                by_word[key[0]] = kept
    for value in added:
        key = _key(value)
        if key is None:
            start = value[:_PUNCTUATION_KEY]
            wordless[start] = (*wordless.get(start, ()), value)
        else:
            by_word[key[0]] = (*by_word.get(key[0], ()), (key[1], value))
    return Index(by_word, wordless)


def is_word(char: str) -> bool:
    return char == "_" or char.isalnum()


def _is_whole(text: str, start: int, end: int) -> bool:
    """Whether no neighbour makes ``text[start:end]`` part of a longer identifier."""
    if start > 0 and is_word(text[start]) and is_word(text[start - 1]):
        return False
    return not (end < len(text) and is_word(text[end - 1]) and is_word(text[end]))


class Found(NamedTuple):
    start: int
    end: int
    value: str


def _written(text: str, indexes: Sequence[Index]) -> Iterator[Found]:
    """Where a value of ``indexes`` stands in ``text`` as it is written."""
    words: list[str] = _WORD.findall(text)
    for index in indexes:
        if not index.by_word.keys().isdisjoint(words):
            for word in _WORD.finditer(text):
                for offset, value in index.by_word.get(word.group(), ()):
                    start = word.start() - offset
                    end = start + len(value)
                    if start >= 0 and text.startswith(value, start) and _is_whole(text, start, end):
                        yield Found(start, end, value)
        if index.wordless:
            for run in _PUNCTUATION.finditer(text):
                for start in range(run.start(), run.end() - _PUNCTUATION_KEY + 1):
                    for value in index.wordless.get(text[start : start + _PUNCTUATION_KEY], ()):
                        if text.startswith(value, start):
                            yield Found(start, start + len(value), value)


# --- the forms a value is written in ------------------------------------------------------------


class Reading(NamedTuple):
    """``text``, and where each part of it stands in the text it was decoded from: from
    ``here[i]`` on, the character at ``d`` came from ``there[i] + d - here[i]``."""

    text: str
    here: list[int]
    there: list[int]
    source: Reading | None

    def origin(self, at: int) -> int:
        """Where ``at`` is in the text first given."""
        reading: Reading | None = self
        while reading is not None and reading.source is not None:
            i = bisect_right(reading.here, at) - 1
            at = reading.there[i] + at - reading.here[i]
            reading = reading.source
        return at


#: What an escape decodes to: each piece, and how many characters it was written in.
_Pieces = Iterable[tuple[str, int]]


def _bytes_as_text(raw: bytes, width: int) -> _Pieces:
    """``raw``, each byte written in ``width`` characters, as UTF-8 text; a byte that is no UTF-8
    as the character of its number."""
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return [(chr(byte), width) for byte in raw]
    return [(char, width * len(char.encode("utf-8"))) for char in decoded]


def _percent(written: str) -> _Pieces:
    return _bytes_as_text(bytes.fromhex(written.replace("%", "")), 3)


def _form(written: str) -> _Pieces:
    return [(" ", 1)] if written == "+" else _percent(written)


_CONTROLS = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def _escape(written: str) -> _Pieces:
    """A backslash escape of JSON, of SQL or of a Python ``repr``."""
    kind = written[1]
    if len(written) > 2 and kind == "x":
        return _bytes_as_text(bytes.fromhex(written.replace("\\x", "")), 4)
    if len(written) > 2 and kind == "u":
        units = bytes.fromhex(written.replace("\\u", "")).decode("utf-16-be", "replace")
        return [(char, 12 if ord(char) > 0xFFFF else 6) for char in units]
    if len(written) > 2 and kind == "U":
        number = int(written[2:], 16)
        return [(chr(number) if number <= 0x10FFFF else "�", len(written))]
    if kind in "01234567":  # not every digit Unicode knows is one of these
        return [(chr(int(written[1:], 8)), len(written))]
    return [(_CONTROLS.get(kind, kind), 2)]


class _Form(NamedTuple):
    marks: tuple[str, ...]  # a text holding none of them carries nothing in this form
    unit: re.Pattern[str]
    decode: Callable[[str], _Pieces]


_PERCENTS = r"(?:%[0-9A-Fa-f]{2})+"
_FORMS = (
    _Form(("%",), re.compile(_PERCENTS), _percent),
    _Form(("+",), re.compile(rf"{_PERCENTS}|\+"), _form),
    _Form(
        ("\\",),
        re.compile(
            r"(?:\\x[0-9A-Fa-f]{2})+|(?:\\u[0-9A-Fa-f]{4})+|\\U[0-9A-Fa-f]{8}"
            r"|\\[0-7]{1,3}|\\[^0-9]"
        ),
        _escape,
    ),
    _Form(("''", '""'), re.compile("''|\"\""), lambda written: [(written[0], 2)]),
    _Form(("\0",), re.compile("\0+"), lambda written: [("", len(written))]),
)
#: How deep one form is read inside another: UTF-16 text in a ``repr``, an address in an address.
_DEPTH = 2


def _decoded(reading: Reading, form: _Form) -> Reading:
    text = reading.text
    parts: list[str] = []
    here, there = [0], [0]
    at = last = 0
    for unit in form.unit.finditer(text):
        start = unit.start()
        parts.append(text[last:start])
        at += start - last
        for piece, width in form.decode(unit.group()):
            here.append(at)
            there.append(start)
            parts.append(piece)
            at += len(piece)
            start += width
        last = unit.end()
        here.append(at)
        there.append(last)
    parts.append(text[last:])
    return Reading("".join(parts), here, there, reading)


def readings(text: str) -> list[Reading]:
    """``text`` as written, then as each form it carries decodes to, each text once."""
    return readings_of(Reading(text, [0], [0], None))


def readings_of(read: Reading) -> list[Reading]:
    """``read``, then as each form its text carries decodes to, each text once: as
    :func:`readings`, of a text already read from another."""
    found = [read]
    seen = {read.text}
    level = found
    for _ in range(_DEPTH):
        deeper: list[Reading] = []
        for reading in level:
            for form in _FORMS:
                if any(mark in reading.text for mark in form.marks):
                    decoded = _decoded(reading, form)
                    if decoded.text not in seen:
                        seen.add(decoded.text)
                        deeper.append(decoded)
        if not deeper:
            break
        found = [*found, *deeper]
        level = deeper
    return found


#: A token that may be base64, in either alphabet: six characters hold the shortest value matched.
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_\-])[A-Za-z0-9+/_\-]{6,}")
_ONE_ALPHABET = str.maketrans("-_", "+/")


def from_base64(token: str) -> str:
    """What ``token`` says as base64 text; empty when it is no base64."""
    length = len(token) % 4
    if length == 1:
        return ""
    padded = token.translate(_ONE_ALPHABET) + "=" * (-len(token) % 4)
    return binascii.a2b_base64(padded).decode("utf-8", "replace")


def _in_base64(text: str, indexes: Sequence[Index]) -> Iterator[Found]:
    """Each base64 token of ``text`` that says a value: the whole token, as no part of it is the
    value's alone."""
    tokens = [(m.start(), m.end(), from_base64(m.group())) for m in _BASE64.finditer(text)]
    together = "\n".join(said for _, _, said in tokens if said)
    # One look at what they all say, as almost no text says a value this way.
    if not any(_said(together, indexes)):
        return
    for start, end, said in tokens:
        for found in _said(said, indexes):
            yield Found(start, end, found.value)


def _said(decoded: str, indexes: Sequence[Index]) -> Iterator[Found]:
    yield from _written(decoded, indexes)
    if "\0" in decoded:  # UTF-16 text
        yield from _written(decoded.replace("\0", ""), indexes)


def found_in(read: Sequence[Reading], indexes: Sequence[Index]) -> list[Found]:
    """Where the values of ``indexes`` stand in a text, in every form it is read in
    (:func:`readings`), in no order; two may overlap."""
    if not any(index.by_word or index.wordless for index in indexes):
        return []
    found: list[Found] = []
    for reading in read:
        for start, end, value in [
            *_written(reading.text, indexes),
            *_in_base64(reading.text, indexes),
        ]:
            found.append(Found(reading.origin(start), reading.origin(end), value))
    return found
