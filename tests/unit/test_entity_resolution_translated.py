# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f6a9c1e-58b2-4d07-a4e3-c2d91b7f0e65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: every documentation language has the Entity Resolution page, with the English page's
sections, examples and links, and its ontology page has the sections the Entity Resolution page
links to, so a link between the two pages reaches its section in every language."""

# Requirements: REQ-2281, REQ-1923

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))
_PAGE = "entity-resolution.md"
_ONTOLOGY = "ontology.md"


def _read(language: str, page: str) -> str:
    return (_DOCS / language / page).read_text()


def _slug(heading: str) -> str:
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


def _fences(text: str) -> list[str]:
    return re.findall(r"^```.*?^```$", text, flags=re.S | re.M)


def _prose(text: str) -> str:
    return re.sub(r"^```.*?^```$", "", text, flags=re.S | re.M)


def _targets(text: str) -> list[str]:
    return re.findall(r"\]\(([^)\s]+)\)", _prose(text))


def _anchors(text: str) -> set[str]:
    return set(re.findall(r"^#+ .+ \{: #(\S+) \}$", _prose(text), flags=re.M))


def test_the_page_is_in_the_translation_manifest() -> None:
    manifest = json.loads((_DOCS / "i18n" / "manifest.json").read_text())
    assert _PAGE in manifest["files"]


def test_there_are_nine_languages() -> None:
    assert len(_LANGUAGES) == 9


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_page_keeps_every_section_and_its_address(language: str) -> None:
    english = re.findall(r"^(#+) (.+)$", _prose(_read("", _PAGE)), flags=re.M)
    translated = re.findall(r"^(#+) .+ \{: #(\S+) \}$", _prose(_read(language, _PAGE)), flags=re.M)
    assert translated == [(level, _slug(heading)) for level, heading in english]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_page_keeps_its_examples_and_links(language: str) -> None:
    english = _read("", _PAGE)
    translated = _read(language, _PAGE)
    assert _fences(translated) == _fences(english)
    # A translation may reorder the links of one sentence.
    assert sorted(_targets(translated)) == sorted(_targets(english))


@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(("page", "other"), [(_PAGE, _ONTOLOGY), (_ONTOLOGY, _PAGE)])
def test_links_between_the_two_pages_reach_their_section(
    language: str, page: str, other: str
) -> None:
    text = _read(language, page)
    own = [t[1:] for t in _targets(text) if t.startswith("#")]
    across = [t.split("#", 1)[1] for t in _targets(text) if t.startswith(f"{other}#")]
    assert across, f"{language}/{page} links to no section of {other}"
    assert set(own) <= _anchors(text)
    assert set(across) <= _anchors(_read(language, other))


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_ontology_page_links_to_the_page(language: str) -> None:
    english = [t for t in _targets(_read("", _ONTOLOGY)) if t.startswith(_PAGE)]
    translated = [t for t in _targets(_read(language, _ONTOLOGY)) if t.startswith(_PAGE)]
    assert sorted(translated) == sorted(english)
