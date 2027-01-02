# Copyright (c) 2026 Kenneth Stott
# Canary: 84b29630-97c5-4d38-9633-5c2f0875c09c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: one text's analysis under one cycle's pattern list, model and type settings.

Phrase matching over the patterns the target's tag searches, then the statistical model's
detections of the types the target uses, each handled by its setting (:mod:`.ner`). The model is
needed only when a type is used: with every type ignored no model is loaded.

A KNOWN ENTITY WINS OVER A GUESS (amended 2026-12-26). Where a text names a known entity, nothing
the model found on any of the same words is kept, whatever its score: neither its detection in this
text, nor a name an entity holds only because a scan added it, which is a pattern by now
(``Pattern.guess``). So the known things are matched first, by themselves: a
guessed name, however long, never hides one. A term or a table named on the same words is no
rival: it says what the text is about, not which record it names.
"""

# Requirements: REQ-2282

from __future__ import annotations

from dataclasses import replace

from provisa.entities.text.identifiers import IdentifierMatcher
from provisa.entities.text.matcher import Detector, PhraseMatcher, dedupe
from provisa.entities.text.ner import TextScanSettings, handle
from provisa.entities.text.patterns import ENTITY, PatternList
from provisa.entities.text.scanner import Scanned


class Analyzer:
    def __init__(
        self, patterns: PatternList, detector: Detector | None, settings: TextScanSettings
    ) -> None:
        if settings.used(None) and detector is None:
            raise ValueError("a type setting uses the statistical model, and none was given")
        self._patterns = patterns
        self._detector = detector
        self._settings = settings
        self._matchers: dict[
            frozenset[str] | None, tuple[PhraseMatcher, PhraseMatcher, IdentifierMatcher]
        ] = {}
        self._values = {
            (p.key.entity, p.phrase): p.key.key for p in patterns.patterns if p.key.kind == ENTITY
        }

    def _matcher(
        self, names: frozenset[str] | None
    ) -> tuple[PhraseMatcher, PhraseMatcher, IdentifierMatcher]:
        """The matcher of the known things ``names`` searches, that of the names the model found
        before, and that of the known records' identifiers."""
        held = self._matchers.get(names)
        if held is None:
            listed = self._patterns.narrowed(self._settings.widened(names))
            known = tuple(p for p in listed.patterns if not p.guess)
            guessed = tuple(p for p in listed.patterns if p.guess)
            held = (
                PhraseMatcher(replace(listed, patterns=known)),
                PhraseMatcher(replace(listed, patterns=guessed)),
                IdentifierMatcher(listed.identifiers),
            )
            self._matchers[names] = held
        return held

    def _lookup(self, entity: str, phrase: str) -> str | None:
        return self._values.get((entity, phrase))

    def __call__(self, text: str, names: frozenset[str] | None) -> Scanned:
        known, guessed, identifiers = self._matcher(names)
        mentions = [*known.found(text), *identifiers.found(text)]
        taken = [m.span for m in mentions if m.key.kind == ENTITY]

        def free(span: tuple[int, int]) -> bool:
            return not any(span[0] < end and start < span[1] for start, end in taken)

        mentions += [m for m in guessed.found(text) if free(m.span)]
        used = self._settings.used(names)
        if not used:
            return Scanned(tuple(dedupe(mentions)))
        assert self._detector is not None  # checked at construction
        detected = [d for d in self._detector.detect(text) if free(d.span)]
        outcome = handle(
            detected,
            used,
            self._lookup,
            self._settings.handling_of,
            self._settings.given_to,
        )
        return Scanned(tuple(dedupe([*mentions, *outcome.mentions])), tuple(outcome.proposals))
