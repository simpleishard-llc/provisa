# Copyright (c) 2027 SimpleIsHard LLC
# Canary: 416a0b26-f9dd-46a2-b28e-99f73dd0c266
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: every language of the ontology page has the English page's sections, settings and
links, says what an identifier in a text matches, and says the text scan's interval is a setting,
by the names the screens show in that language."""

# Requirements: REQ-2282, REQ-2054

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_LOCALES = _ROOT / "provisa-ui" / "src" / "i18n" / "locales"
_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))
_PAGE = "ontology.md"


def _prose(language: str) -> str:
    return re.sub(r"^```.*?^```$", "", (_DOCS / language / _PAGE).read_text(), flags=re.S | re.M)


def _slug(heading: str) -> str:
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


def _sections(language: str) -> list[tuple[str, str, str]]:
    """Each section's heading level, address and text."""
    parts = re.split(r"^(#+) (.+?)(?: \{: #(\S+) \})?$", _prose(language), flags=re.M)
    return [
        (level, anchor or _slug(heading), body)
        for level, heading, anchor, body in zip(
            parts[1::4], parts[2::4], parts[3::4], parts[4::4], strict=True
        )
    ]


def _section(language: str, address: str) -> str:
    (body,) = [body for _, anchor, body in _sections(language) if anchor == address]
    return body


def _label(language: str, catalog: str, key: str) -> str:
    entries = json.loads((_LOCALES / language / f"{catalog}.json").read_text())
    return entries[catalog][key]


def test_there_are_nine_languages() -> None:
    assert len(_LANGUAGES) == 9


@pytest.mark.parametrize("language", _LANGUAGES)
def test_every_english_section_keeps_its_address(language: str) -> None:
    assert [s[:2] for s in _sections(language)] == [s[:2] for s in _sections("")]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_identifiers_in_text_keeps_its_examples_and_the_words_it_matches(language: str) -> None:
    english = _section("", "identifiers-in-text")
    translated = _section(language, "identifiers-in-text")
    assert re.findall(r"`[^`\n]+`", translated) == re.findall(r"`[^`\n]+`", english)
    assert translated.count("\n|") == english.count("\n|")
    # The scan looks for these English words, whatever the page's language.
    for word in ("ticker", "supplier code"):
        assert word in translated


@pytest.mark.parametrize("language", ["", *_LANGUAGES])
def test_the_scan_interval_is_a_setting_listed_on_triggers(language: str) -> None:
    section = _section(language, "placement-and-budget")
    screens = language or "en"
    (paragraph,) = [
        p
        for p in section.split("\n\n")
        if p.strip().startswith(f"**{_label(screens, 'entityTextScan', 'intervalLabel')}**")
    ]
    assert f"**{_label(screens, 'navBar', 'itemScheduler')}**" in paragraph
    assert re.findall(r"\d+", paragraph) == ["1", "525600", "5"]
    # No other paragraph still says how often a cycle starts.
    (budget,) = [p for p in section.split("\n\n") if "5000" in p]
    assert re.findall(r"\d+", budget) == ["1", "200", "5000"]
