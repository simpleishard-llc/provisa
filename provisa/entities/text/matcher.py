# Copyright (c) 2026 Kenneth Stott
# Canary: 3a9fd7c3-f766-41f8-9891-62a8d1506c84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 MATCHING: spaCy, on the Provisa server.

* Phrase matching (:class:`PhraseMatcher`) -- spaCy's EntityRuler over the pattern list, matching
  lowercased tokens, so a phrase matches only on token boundaries, exactly or contained in a longer
  text. A blank English pipeline (tokenizer and sentence splitter) runs it: no model, cheap enough
  for any host. A one-word column name is kept only where its table's name is in the same
  sentence.
* The statistical model (:class:`SpacyDetector`) -- the standard entity types a staged spaCy
  model detects, each with the model's confidence (its beam's score). Value types (dates, times,
  money, percentages, quantities and numbers) are never used (:data:`VALUE_TYPES`); what each other
  type does is the org's setting (:mod:`.ner`).

spaCy and its models are an optional install (``provisa[nlp]``; the model is staged by
:mod:`.stage_model`). Without them a scan is refused by name (:class:`TextScanUnavailable`),
never narrowed to fewer patterns.
"""

# Requirements: REQ-2282

from __future__ import annotations

import importlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from provisa.entities.text.patterns import (
    COLUMN,
    CO_OCCURRENCE_SCORE,
    Pattern,
    PatternKey,
    PatternList,
)

#: The statistical model's value types: never offered, never used.
VALUE_TYPES: frozenset[str] = frozenset(
    {"DATE", "TIME", "PERCENT", "MONEY", "QUANTITY", "ORDINAL", "CARDINAL"}
)
#: A span of the model's beam is a detection at or above this score.
BEAM_THRESHOLD = 0.5
_BEAM_WIDTH = 16
_BEAM_DENSITY = 0.0001
_LABEL = "MENTION"

PATTERN = "pattern"
MODEL = "model"


class TextScanUnavailable(RuntimeError):
    """spaCy, or the model a type setting needs, is not installed: the scan is refused, naming
    the install that fixes it."""


def spacy_module() -> Any:
    try:
        import spacy
    except ImportError as exc:
        raise TextScanUnavailable(
            "Text scanning needs spaCy, an optional install: pip install 'provisa[nlp]'"
        ) from exc
    return spacy


@dataclass(frozen=True)
class Mention:
    """A mention in one text: what it links to, the words that matched, its score, its span (the
    character offsets its words start and end at in the text), and whether a phrase pattern or the
    model found it."""

    key: PatternKey
    surface: str
    score: float
    span: tuple[int, int]
    found_by: str = PATTERN


@dataclass(frozen=True)
class Detected:
    """A span the statistical model detected: its text, its type, the model's confidence and the
    character offsets it starts and ends at."""

    text: str
    label: str
    confidence: float
    span: tuple[int, int]


class Detector(Protocol):
    """The statistical model, wherever it runs (the Provisa server, or a paired remote worker)."""

    @property
    def fingerprint(self) -> str: ...

    def detect(self, text: str) -> list[Detected]: ...


def _contains(tokens: list[str], phrase: tuple[str, ...]) -> bool:
    n = len(phrase)
    return any(tuple(tokens[i : i + n]) == phrase for i in range(len(tokens) - n + 1))


class PhraseMatcher:
    """The pattern list as spaCy's EntityRuler. Phrases shared by several keys (a term named as a
    column is) are one ruler pattern standing for each of them."""

    def __init__(self, patterns: PatternList) -> None:
        spacy = spacy_module()
        self._nlp = spacy.blank("en")
        self._nlp.add_pipe("sentencizer")
        self._groups: dict[str, list[Pattern]] = {}
        ids: dict[str, str] = {}
        for p in patterns.patterns:
            gid = ids.setdefault(p.phrase, f"p{len(ids)}")
            self._groups.setdefault(gid, []).append(p)
        if ids:  # a narrowing may leave no pattern: then nothing matches, and no ruler is run
            ruler = self._nlp.add_pipe(
                "entity_ruler", config={"phrase_matcher_attr": "LOWER", "overwrite_ents": True}
            )
            ruler.add_patterns(  # type: ignore[attr-defined]
                [{"label": _LABEL, "pattern": phrase, "id": gid} for phrase, gid in ids.items()]
            )
        self._tables: dict[int, list[tuple[str, ...]]] = {}
        self._patterns = patterns

    def _table_phrases(self, table_id: int) -> list[tuple[str, ...]]:
        held = self._tables.get(table_id)
        if held is None:
            held = [
                tuple(t.lower_ for t in self._nlp.make_doc(p))
                for p in sorted(self._patterns.table_phrases(table_id))
            ]
            self._tables[table_id] = held
        return held

    def match(self, text: str) -> list[Mention]:
        """Every phrase mention in ``text``, one per key at its best score."""
        return dedupe(self.found(text))

    def found(self, text: str) -> list[Mention]:
        """Every phrase mention in ``text``, at each place it stands."""
        if not self._groups:
            return []
        doc = self._nlp(text)
        out: list[Mention] = []
        for span in doc.ents:
            sentence = [t.lower_ for t in span.sent]
            for p in self._groups[span.ent_id_]:
                score = p.score
                if p.key.kind == COLUMN and p.key.one_word:
                    assert p.key.table_id is not None  # a column key names its table
                    if not any(_contains(sentence, t) for t in self._table_phrases(p.key.table_id)):
                        continue
                    score = min(score, CO_OCCURRENCE_SCORE)
                out.append(
                    Mention(p.key, span.text, score, (span.start_char, span.end_char), PATTERN)
                )
        return out


class SpacyDetector:
    """A staged spaCy model on the Provisa server: each standard entity type it detects with the
    score of the model's beam. Value types are dropped here, before any setting is read."""

    def __init__(self, model_name: str) -> None:
        spacy = spacy_module()
        # The model is loaded through its importable package, not spacy.load(name): spacy.load
        # finds a package by its distribution name, and the staged distribution is the upstream
        # wheel renamed for PyPI (stage_model.DISTRIBUTION), importable under the model's name.
        try:
            model = importlib.import_module(model_name)
        except ModuleNotFoundError as exc:
            raise TextScanUnavailable(
                f"The spaCy model {model_name!r} is not staged: run "
                "python -m provisa.entities.text.stage_model"
            ) from exc
        self._nlp = model.load()
        self._ner = self._nlp.get_pipe("ner")
        meta = self._nlp.meta
        self._fingerprint = f"spacy {spacy.__version__} {meta['name']} {meta['version']}"

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def detect(self, text: str) -> list[Detected]:
        docs = list(self._nlp.pipe([text], disable=["ner"]))
        beams = self._ner.beam_parse(docs, beam_width=_BEAM_WIDTH, beam_density=_BEAM_DENSITY)
        scored = self._ner.scored_ents(beams)[0]
        return choose_spans(docs[0], scored)


def choose_spans(doc: Any, scored: dict[tuple[int, int, str], float]) -> list[Detected]:
    """The beam's spans at or above :data:`BEAM_THRESHOLD`, best first, none overlapping a better
    one, value types dropped."""
    taken: set[int] = set()
    out: list[Detected] = []
    for (start, end, label), score in sorted(scored.items(), key=lambda kv: -kv[1]):
        if score < BEAM_THRESHOLD or label in VALUE_TYPES:
            continue
        tokens = set(range(start, end))
        if tokens & taken:
            continue
        taken |= tokens
        span = doc[start:end]
        out.append(Detected(span.text, label, float(score), (span.start_char, span.end_char)))
    return out


def model_fingerprint(detector: Detector | None, settings_fingerprint: str) -> str:
    """What a scan's results depend on besides its text and the pattern list: spaCy, the model
    (none when no type is used) and the org's type settings."""
    spacy = spacy_module()
    model = "no model" if detector is None else detector.fingerprint
    return f"spacy {spacy.__version__}|{model}|{settings_fingerprint}"


def dedupe(mentions: Iterable[Mention]) -> list[Mention]:
    """One mention per key, at its best score."""
    best: dict[PatternKey, Mention] = {}
    for m in mentions:
        held = best.get(m.key)
        if held is None or m.score > held.score:
            best[m.key] = m
    return sorted(best.values(), key=lambda m: (m.key.kind, m.key.key))
