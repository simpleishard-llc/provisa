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
"""

# Requirements: REQ-2282

from __future__ import annotations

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
        self._matchers: dict[frozenset[str] | None, PhraseMatcher] = {}
        self._values = {
            (p.key.entity, p.phrase): p.key.key for p in patterns.patterns if p.key.kind == ENTITY
        }

    def _matcher(self, names: frozenset[str] | None) -> PhraseMatcher:
        held = self._matchers.get(names)
        if held is None:
            held = PhraseMatcher(self._patterns.narrowed(names))
            self._matchers[names] = held
        return held

    def _lookup(self, entity: str, phrase: str) -> str | None:
        return self._values.get((entity, phrase))

    def __call__(self, text: str, names: frozenset[str] | None) -> Scanned:
        mentions = self._matcher(names).match(text)
        used = self._settings.used(names)
        if not used:
            return Scanned(tuple(dedupe(mentions)))
        assert self._detector is not None  # checked at construction
        outcome = handle(self._detector.detect(text), used, self._lookup)
        return Scanned(tuple(dedupe([*mentions, *outcome.mentions])), tuple(outcome.proposals))
