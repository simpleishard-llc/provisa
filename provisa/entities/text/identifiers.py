# Copyright (c) 2026 Kenneth Stott
# Canary: 04839d11-7671-4b16-9e68-7706c0af0ce7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 IDENTIFIERS IN TEXT: a known record's identifier (LEI, CIK, TIN, ticker and the like)
found in a text is a mention of that record, whatever name the text gives it.

The identifiers are those the entities' hub rows hold, each of its kind (the name its grounding gives
it: ``lei``, ``sec_cik``, ``us_ein``). One is compared without its case, spaces and punctuation, so
``12-3456789`` and ``123456789`` are one; a CIK also without its leading zeros.

* One that reads as an identifier by itself -- an email address, or eight or more characters mixing
  letters and digits, as an LEI or a VAT number does -- matches wherever it stands.
* Any other (digits alone, a ticker, a short code) is an ordinary number or word too, so it matches
  only right after what its kind is called: ``CIK 320193``, ``EIN: 12-3456789``, ``NASDAQ: AAPL``,
  ``$AAPL``. A ticker matches only in capitals.
"""

# Requirements: REQ-2282

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from provisa.entities.text.matcher import Mention
from provisa.entities.text.patterns import EXACT_SCORE, Identifier, PatternKey

#: What a kind is called in prose, by the words of its name that say it. A kind named by none of
#: them is called by its own name.
_TAX = ("tax id", "taxpayer id", "tax identification", "taxpayer identification", "tin")
CALLED: dict[str, tuple[str, ...]] = {
    "lei": ("lei", "legal entity identifier"),
    "cik": ("cik", "central index key"),
    "ein": ("ein", "fein", "employer identification", "employer id", *_TAX),
    "itin": ("itin", *_TAX),
    "tin": _TAX,
    "ssn": ("ssn", "social security", *_TAX),
    "vat": ("vat", "vat id", "vat reg", "vat registration"),
    "duns": ("duns", "d-u-n-s"),
    "gln": ("gln", "global location"),
    "bic": ("bic", "swift", "swift/bic", "bic/swift"),
    "swift": ("bic", "swift", "swift/bic", "bic/swift"),
    "isin": ("isin",),
    "cusip": ("cusip",),
    "figi": ("figi",),
    "ticker": ("ticker", "ticker symbol", "stock symbol", "trading symbol"),
    "symbol": ("ticker", "ticker symbol", "stock symbol", "trading symbol"),
    "qid": ("qid", "wikidata", "wikidata id"),
    "ror": ("ror", "ror id"),
    "npi": ("npi", "national provider identifier"),
}
_TICKER_WORDS = frozenset({"ticker", "symbol"})
#: The exchanges a ticker is written after, with a colon: ``NYSE: F``.
_EXCHANGE = (
    r"(?:nyse(?:\s+(?:american|arca))?|nasdaq(?:gs|gm|cm)?|amex|otc(?:qb|qx|mkts)?|cboe|lse|tsxv?|asx"
    r"|hkex|sehk|sgx|jse|nse|bse|tyo|tse|six|xetra|euronext)\s*:\s*"
)
#: What may stand between a kind's name and its value.
_BETWEEN = r"(?:\s+(?:number|no\.?|num\.?|code|id|is))*\s*[:#=(\-]*\s*"
#: The pieces an identifier may be written in (``5493 00 84``), and how far back its kind is read.
_PIECES = 6
_BEFORE = 48
#: The fewest characters one that mixes letters and digits reads as an identifier by itself.
_TELLING = 8

_TOKEN = re.compile(r"[^\s,;()\[\]{}<>\"']+")
_EDGE = ".:!?#=-/\u2013\u2014"
_NOT_ALNUM = re.compile(r"[^0-9A-Za-z]+")


def compared(kind_words: frozenset[str], value: str) -> str:
    """``value`` as it is compared: an email address lowercased, any other identifier's letters and
    digits in capitals, a CIK's without leading zeros."""
    if "@" in value:
        return value.strip().lower()
    plain = _NOT_ALNUM.sub("", value).upper()
    return plain.lstrip("0") if "cik" in kind_words else plain


def telling(form: str) -> bool:
    """Whether a :func:`compared` value reads as an identifier with nothing naming its kind."""
    if "@" in form:
        return True
    return (
        len(form) >= _TELLING and any(c.isdigit() for c in form) and any(c.isalpha() for c in form)
    )


def _called(kind: str, words: frozenset[str]) -> re.Pattern[str]:
    """What stands right before a value of ``kind``: one of the names it goes by."""
    names = {" ".join(kind.split("_"))}
    for word in words:
        names.update(CALLED.get(word, ()))
    spelled = "|".join(
        r"\s+".join(re.escape(w) for w in n.split()) for n in sorted(names, key=len, reverse=True)
    )
    before = rf"(?<![0-9A-Za-z])(?:{spelled}){_BETWEEN}$"
    if words & _TICKER_WORDS:
        before = rf"(?:{before}|(?<![0-9A-Za-z]){_EXCHANGE}$|(?<![0-9A-Za-z$])\$$)"
    return re.compile(before, re.IGNORECASE)


@dataclass(frozen=True)
class _Kind:
    words: frozenset[str]
    called: re.Pattern[str]
    #: The records each value of the kind is an identifier of.
    records: dict[str, list[PatternKey]]


class IdentifierMatcher:
    """The identifiers known records hold, looked for in texts."""

    def __init__(self, identifiers: Iterable[Identifier]) -> None:
        self._kinds: dict[str, _Kind] = {}
        for i in identifiers:
            kind = self._kinds.get(i.kind)
            if kind is None:
                words = frozenset(i.kind.split("_"))
                kind = self._kinds[i.kind] = _Kind(words, _called(i.kind, words), {})
            form = compared(kind.words, i.value)
            if form:
                kind.records.setdefault(form, []).append(i.key)

    def found(self, text: str) -> list[Mention]:
        """Every identifier of a known record in ``text``, at each place it stands."""
        if not self._kinds:
            return []
        spans = [_trimmed(text, m.start(), m.end()) for m in _TOKEN.finditer(text)]
        spans = [(s, e) for s, e in spans if s < e]
        out: list[Mention] = []
        for at, (start, _) in enumerate(spans):
            for end in self._ends(text, spans, at):
                out.extend(self._read(text, start, end))
        return out

    @staticmethod
    def _ends(text: str, spans: list[tuple[int, int]], at: int) -> list[int]:
        """Where a value starting at the token ``at`` may end: the token alone, and with each of the
        next ones while every piece holds a digit and only spaces part them."""
        ends = [spans[at][1]]
        for n in range(at, min(at + _PIECES, len(spans)) - 1):
            (s, e), (after, after_end) = spans[n], spans[n + 1]
            pieces = (text[s:e], text[after:after_end])
            if text[e:after].strip() or not all(any(c.isdigit() for c in p) for p in pieces):
                break
            ends.append(after_end)
        return ends

    def _read(self, text: str, start: int, end: int) -> list[Mention]:
        written = text[start:end]
        out: list[Mention] = []
        for kind in self._kinds.values():
            # A ticker written with its dollar sign: the sign names its kind, and is no part of it.
            ticker = bool(kind.words & _TICKER_WORDS)
            at = start + 1 if ticker and written.startswith("$") else start
            value = text[at:end]
            form = compared(kind.words, value)
            keys = kind.records.get(form)
            if not keys or (ticker and value != value.upper()):
                continue
            if (ticker or not telling(form)) and not kind.called.search(
                text, max(0, at - _BEFORE), at
            ):
                continue
            out.extend(Mention(key, value, EXACT_SCORE, (at, end)) for key in keys)
        return out


def _trimmed(text: str, start: int, end: int) -> tuple[int, int]:
    """The token's span without the punctuation around it."""
    while start < end and text[start] in _EDGE:
        start += 1
    while end > start and text[end - 1] in _EDGE:
        end -= 1
    return start, end
