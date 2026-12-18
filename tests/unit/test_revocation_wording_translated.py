# Copyright (c) 2026 Kenneth Stott
# Canary: fa6d3531-34fc-4428-ad84-92cf2cc20bf3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2266: the access review page and every language of the docs say when a revocation holds."""

# Requirements: REQ-2266

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_LOCALES = _ROOT / "provisa-ui" / "src" / "i18n" / "locales"
_DOC_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))
_UI_LANGUAGES = sorted(p.parent.name for p in _LOCALES.glob("*/accessReview.json"))
_PAGES = ["security.md", "environments.md"]
_HOLDS = "when-a-change-takes-hold"
_KEYS = (("help",), ("prompt", "revoked"))


def _review(language: str) -> dict:
    return json.loads((_LOCALES / language / "accessReview.json").read_text())["accessReview"]


def _text(strings: dict, key: tuple[str, ...]) -> str:
    for part in key:
        strings = strings[part]
    assert isinstance(strings, str)
    return strings


def _slug(heading: str) -> str:
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


def _page(language: str, page: str) -> str:
    return (_DOCS / language / page).read_text()


@pytest.mark.parametrize("key", _KEYS)
def test_the_english_review_page_says_a_revocation_holds_within_5_seconds(
    key: tuple[str, ...],
) -> None:
    text = _text(_review("en"), key)
    assert "at once and holds for new requests within 5 seconds" in text
    assert "removes the grant at once" not in text
    assert "removed at once" not in text


@pytest.mark.parametrize("language", [lng for lng in _UI_LANGUAGES if lng != "en"])
@pytest.mark.parametrize("key", _KEYS)
def test_every_language_of_the_review_page_is_translated_from_that_text(
    language: str, key: tuple[str, ...]
) -> None:
    english = _text(_review("en"), key)
    memory = json.loads((_LOCALES / language / ".tm.json").read_text())
    assert memory[f"{language}/accessReview.json::accessReview.{'.'.join(key)}"] == english
    translated = _text(_review(language), key)
    assert "5" in translated
    assert sorted(re.findall(r"\{\{\w+\}\}", translated)) == sorted(
        re.findall(r"\{\{\w+\}\}", english)
    )


@pytest.mark.parametrize("language", _DOC_LANGUAGES)
@pytest.mark.parametrize("page", _PAGES)
def test_the_translation_is_of_the_current_english_page(page: str, language: str) -> None:
    memory = json.loads((_DOCS / "i18n" / language / ".tm.json").read_text())
    assert memory[page] == hashlib.sha256((_DOCS / page).read_bytes()).hexdigest()


@pytest.mark.parametrize("language", _DOC_LANGUAGES)
@pytest.mark.parametrize("page", _PAGES)
def test_every_english_section_keeps_its_address(page: str, language: str) -> None:
    english = re.findall(
        r"^(#+) (.+)$", re.sub(r"```.*?```", "", _page("", page), flags=re.S), flags=re.M
    )
    translated = re.findall(
        r"^(#+) (.+?)(?: \{: #(\S+) \})?$",
        re.sub(r"```.*?```", "", _page(language, page), flags=re.S),
        flags=re.M,
    )
    found = [(level, anchor or _slug(heading)) for level, heading, anchor in translated]
    assert found == [(level, _slug(heading)) for level, heading in english]


def _holds_section(language: str) -> str:
    text = _page(language, "security.md")
    marker = "### When a change takes hold\n" if not language else f" {{: #{_HOLDS} }}\n"
    assert text.count(marker) == 1
    return re.split(r"^#+ ", text.split(marker, 1)[1], maxsplit=1, flags=re.M)[0]


@pytest.mark.parametrize("language", _DOC_LANGUAGES)
def test_the_section_on_when_a_change_holds_gives_the_same_facts(language: str) -> None:
    english = _holds_section("")
    translated = _holds_section(language)
    for fact in (r"`[^`\n]+`", r"\d+", r"\]\([^)]+\)"):
        assert sorted(re.findall(fact, translated)) == sorted(re.findall(fact, english)), fact


@pytest.mark.parametrize("language", _DOC_LANGUAGES)
def test_the_environments_page_links_to_when_a_change_holds(language: str) -> None:
    assert f"(security.md#{_HOLDS})" in _page("", "environments.md")
    assert f"(security.md#{_HOLDS})" in _page(language, "environments.md")
