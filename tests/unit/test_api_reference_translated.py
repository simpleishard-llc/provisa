# Copyright (c) 2026 Kenneth Stott
# Canary: 229f4c71-eb32-49e1-b329-d639cda4490c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every language of the API reference names each setting, value and path the English page names."""

# Requirements: REQ-603, REQ-1400

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))


def _sections(language: str) -> list[str]:
    text = (_DOCS / language / "api-reference.md").read_text()
    return re.split(r"^(?=#+ )", re.sub(r"```.*?```", "", text, flags=re.S), flags=re.M)


def _code(section: str) -> Counter[str]:
    return Counter(re.findall(r"`([^`\n]+)`", section))


def _ask_section(language: str) -> str:
    (section,) = [s for s in _sections(language) if s.startswith("### `POST /query/nl`")]
    return section


@pytest.mark.parametrize("language", ["", *_LANGUAGES])
def test_the_ask_endpoint_names_the_three_choices(language: str) -> None:
    named = _code(_ask_section(language))
    for value in ("strict", '"api"', '"sql_cypher"', '"any_join"', "GET /query/nl/mode"):
        assert named[value], value


@pytest.mark.parametrize("language", _LANGUAGES)
def test_each_section_names_what_the_english_section_names(language: str) -> None:
    english, translated = _sections(""), _sections(language)
    assert len(translated) == len(english)
    for source, target in zip(english, translated, strict=True):
        assert _code(target) == _code(source), source.splitlines()[0]
