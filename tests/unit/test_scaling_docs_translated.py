# Copyright (c) 2026 Kenneth Stott
# Canary: 0f8ce685-6c9a-4f5d-9d4e-9410d27fe284
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every language of the docs says how many connections a source receives, and links to it."""

# Requirements: REQ-1882

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.core.sync_pool import SOURCE_POOL_MAX

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_LANGUAGES = sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))
_ANCHOR = "connections-to-a-source"


def _page(language: str, page: str) -> str:
    return (_DOCS / language / page).read_text()


def _slug(heading: str) -> str:
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", heading).strip().lower())


def _section(text: str, heading: str) -> str:
    assert text.count(heading) == 1
    return re.split(r"^---$", text.split(heading, 1)[1], maxsplit=1, flags=re.M)[0]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_scaling_page_keeps_every_section_and_its_address(language: str) -> None:
    english = re.findall(
        r"^(#+) (.+)$",
        re.sub(r"```.*?```", "", _page("", "how-to-scale.md"), flags=re.S),
        flags=re.M,
    )
    translated = re.sub(r"```.*?```", "", _page(language, "how-to-scale.md"), flags=re.S)
    found = re.findall(r"^(#+) .+ \{: #(\S+) \}$", translated, flags=re.M)
    assert found == [(level, _slug(heading)) for level, heading in english]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_section_gives_the_same_numbers_and_settings(language: str) -> None:
    english = _section(_page("", "how-to-scale.md"), "## Connections to a source\n")
    translated = _section(_page(language, "how-to-scale.md"), f" {{: #{_ANCHOR} }}\n")
    assert re.findall(r"```.*?```", translated, flags=re.S) == re.findall(
        r"```.*?```", english, flags=re.S
    )
    # A translation may reorder a sentence, and may write a number out ("nine") as the English does.
    for fact in (r"`[^`\n]+`", r"\d+"):
        assert sorted(re.findall(fact, translated)) == sorted(re.findall(fact, english)), fact
    assert str(SOURCE_POOL_MAX) in translated.split("\n\n")[1]


@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("page", ["configuration.md", "sources.md"])
def test_the_pool_size_row_links_to_the_section_by_its_name(page: str, language: str) -> None:
    heading = re.search(
        rf"^## (.+) \{{: #{_ANCHOR} \}}$", _page(language, "how-to-scale.md"), flags=re.M
    )
    assert heading is not None
    (row,) = [
        line
        for line in _page(language, page).splitlines()
        if line.startswith("| `pool_m") and "`pool_max`" in line
    ]
    assert f"[{heading[1]}](how-to-scale.md#{_ANCHOR})" in row
