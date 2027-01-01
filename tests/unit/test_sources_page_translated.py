# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1e7c2a-9d34-4f0e-8a61-3c27d9e4b815
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every language of the sources page is translated from the current English page."""

# Requirements: REQ-2440

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))
_PAGE = "sources.md"


def _page(language: str) -> str:
    return (_DOCS / language / _PAGE).read_text()


def _slug(heading: str) -> str:
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


def _addresses(text: str) -> list[tuple[str, str]]:
    headings = re.findall(
        r"^(#+) (.+?)(?: \{: #(\S+) \})?$",
        re.sub(r"```.*?```", "", text, flags=re.S),
        flags=re.M,
    )
    return [(level, anchor or _slug(heading)) for level, heading, anchor in headings]


def _sections(text: str) -> list[str]:
    return re.split(r"^#+ .*$", re.sub(r"```.*?```", "", text, flags=re.S), flags=re.M)


def _targets(text: str) -> list[str]:
    return sorted(re.findall(r"\]\(([^)]+)\)", re.sub(r"```.*?```", "", text, flags=re.S)))


def test_the_languages_are_found() -> None:
    assert len(_LANGUAGES) == 9


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_translation_is_of_the_current_english_page(language: str) -> None:
    memory = json.loads((_DOCS / "i18n" / language / ".tm.json").read_text())
    assert memory[_PAGE] == hashlib.sha256((_DOCS / _PAGE).read_bytes()).hexdigest()


@pytest.mark.parametrize("language", _LANGUAGES)
def test_every_english_section_keeps_its_address(language: str) -> None:
    assert _addresses(_page(language)) == _addresses(_page(""))


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_code_blocks_are_the_english_ones(language: str) -> None:
    pattern = r"```.*?```"
    assert re.findall(pattern, _page(language), flags=re.S) == re.findall(
        pattern, _page(""), flags=re.S
    )


@pytest.mark.parametrize("language", _LANGUAGES)
def test_every_link_goes_where_the_english_one_goes(language: str) -> None:
    assert _targets(_page(language)) == _targets(_page(""))


@pytest.mark.parametrize("language", _LANGUAGES)
def test_every_section_names_the_same_settings(language: str) -> None:
    english = _sections(_page(""))
    translated = _sections(_page(language))
    assert len(translated) == len(english)
    for number, (theirs, ours) in enumerate(zip(translated, english, strict=True)):
        assert sorted(re.findall(r"`[^`\n]+`", theirs)) == sorted(re.findall(r"`[^`\n]+`", ours)), (
            number
        )


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_firebase_custom_claims_paragraph_that_security_links_to_is_there(
    language: str,
) -> None:
    assert "(sources.md#authentication)" in (_DOCS / language / "security.md").read_text()
    text = _page(language)
    assert text.count(" {: #authentication }\n") == 1
    section = re.split(r"^#+ ", text.split(" {: #authentication }\n", 1)[1], flags=re.M)[0]
    for setting in ("set_custom_user_claims", "create_custom_token", "auth.directory"):
        assert f"`{setting}`" in section
