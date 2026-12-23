# Copyright (c) 2026 Kenneth Stott
# Canary: 8d64aa90-c747-42ae-a981-dc4a0bb38d85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every page that gives the pip quick start gives the one the clean-install check runs.

tests/quickstart/test_pip_quickstart.py installs tests/quickstart/commands.py's requirement in a
fresh venv and starts the demo with it; a page that gives another install line sends a new user to
an install that has not been shown to start. The quick start is the bare ``pip install provisa``
(REQ-2443): an extra adds capability, and a page names it as ``provisa[<extra>]`` beside the
install, not as a second install line.
"""

# Requirements: REQ-1126, REQ-2443

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

from tests.quickstart import commands

_REPO = Path(__file__).resolve().parents[2]

#: The pages that give the pip quick start: the README and its translations, the docs' quick
#: start and the site's home page.
_PAGES = sorted(
    [
        *(p.relative_to(_REPO).as_posix() for p in _REPO.glob("README*.md")),
        "docs/quickstart.md",
        "site/index.html",
    ]
)

# A pip install of the server package: `provisa` with or without extras, never provisa-client,
# provisa-sdk or the like.
_SERVER_INSTALL = re.compile(r"""pip\s+install\s+(["']?)(provisa(?:\[[^\]]*\])?)\1(?=\s|$)""")


def _text(page: str) -> str:
    raw = (_REPO / page).read_text()
    if page.endswith(".html"):
        return html.unescape(re.sub(r"<[^>]+>", "", raw))
    return raw


@pytest.mark.parametrize("page", _PAGES)
def test_page_installs_the_checked_requirement(page: str) -> None:
    text = _text(page)
    installs = [m.group(2) for m in _SERVER_INSTALL.finditer(text)]
    assert installs, f"{page} gives no pip install of provisa"
    wrong = sorted({i for i in installs if i != commands.REQUIREMENT})
    assert not wrong, f"{page} installs {wrong}; the clean-install check runs {commands.INSTALL}"


@pytest.mark.parametrize("page", _PAGES)
def test_page_gives_the_venv_and_the_demo(page: str) -> None:
    text = _text(page)
    for line in (commands.VENV, commands.ACTIVATE, commands.INSTALL, commands.RUN):
        assert line in text, f"{page} does not give `{line}`"
    assert commands.TORCH_CPU_INDEX in text, f"{page} does not give the Linux CPU torch index"
