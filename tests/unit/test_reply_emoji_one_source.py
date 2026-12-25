# Copyright (c) 2026 Kenneth Stott
# Canary: 5e57bf78-e6a9-4fed-8521-87a541a6d334
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1795 (amended 2026-12-19, A MEANING FOR EACH EMOJI; 2026-12-20, THE MEANINGS TABLE IS THE
ONLY LIST): the reply emoji and their meanings are one file, provisa/api/mcp/reply_emoji.json, that
Polly's prompt and the picker both read. No source carries a second copy of its emoji."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from provisa.api.mcp import chat as chat_mod

ROOT = Path(__file__).resolve().parents[2]
TABLE_FILE = ROOT / "provisa" / "api" / "mcp" / "reply_emoji.json"
TABLE = json.loads(TABLE_FILE.read_text(encoding="utf-8"))
VS16 = "\ufe0f"

# The one emoji in source outside the table: the illustration in Polly's "sparingly" rule.
SPARINGLY_EXAMPLE = "sparingly (a ✅ on a step that worked"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _bare(text: str) -> str:
    """The text without emoji presentation selectors, so a bare ✏ matches ✏️."""
    return text.replace(VS16, "")


def _sources() -> list[Path]:
    py = (ROOT / "provisa").rglob("*.py")
    ui_src = ROOT / "provisa-ui" / "src"
    ui = [p for ext in ("*.ts", "*.tsx") for p in ui_src.rglob(ext)]
    out = []
    for p in [*py, *ui]:
        parts = set(p.relative_to(ROOT).parts)
        if parts & {"__tests__", "locales", "tests"} or re.search(r"\.test\.tsx?$", p.name):
            continue
        out.append(p)
    return out


class TestTheTable:
    def test_rows_are_the_starting_set_each_with_emoji_key_and_meaning(self):
        assert [r["key"] for r in TABLE] == [
            "yes",
            "no",
            "done",
            "cancel",
            "unclear",
            "question",
            "look",
            "thanks",
            "wellDone",
            "later",
            "change",
            "delete",
        ]
        for row in TABLE:
            assert set(row) == {"emoji", "key", "meaning"}
            assert row["emoji"] and row["meaning"]
        assert len({_bare(r["emoji"]) for r in TABLE}) == len(TABLE)

    def test_ok_hand_is_not_in_the_table(self):
        assert all(_bare(r["emoji"]) != "👌" for r in TABLE)


class TestOneSource:
    def test_no_source_carries_a_table_emoji(self):
        emoji = [_bare(r["emoji"]) for r in TABLE]
        found = []
        for path in _sources():
            text = _bare(path.read_text(encoding="utf-8"))
            text = text.replace(_bare(SPARINGLY_EXAMPLE), "")
            found += [f"{path.relative_to(ROOT)}: {e}" for e in emoji if e in text]
        assert found == []

    def test_the_sparingly_example_is_still_where_it_is_exempted(self):
        assert SPARINGLY_EXAMPLE in (ROOT / "provisa" / "api" / "mcp" / "chat.py").read_text(
            encoding="utf-8"
        )


class TestPollyCarriesTheTable:
    def test_every_row_is_in_her_prompt_as_emoji_and_meaning(self):
        s = _flat(chat_mod._SYSTEM)
        for row in TABLE:
            assert f"{row['emoji']} = {row['meaning']}" in s, row

    def test_an_emoji_outside_the_table_is_tone_only(self):
        s = _flat(chat_mod._SYSTEM)
        assert "An emoji not in this table carries no stated meaning" in s
        assert "read it as tone only, never as a yes or a no" in s


class TestTheFileShips:
    def test_the_wheel_carries_it(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        carried = pyproject["tool"]["setuptools"]["package-data"]["provisa.api.mcp"]
        assert "reply_emoji.json" in carried

    def test_each_ui_build_stage_copies_it_where_the_picker_imports_it(self):
        line = "COPY provisa/api/mcp/reply_emoji.json /build/provisa/api/mcp/reply_emoji.json"
        for name in ("Dockerfile", "Dockerfile.dev"):
            assert line in (ROOT / name).read_text(encoding="utf-8"), name

    def test_the_dev_server_may_serve_it(self):
        vite = (ROOT / "provisa-ui" / "vite.config.ts").read_text(encoding="utf-8")
        assert "searchForWorkspaceRoot(process.cwd())" in vite
        assert "provisa/api/mcp/reply_emoji.json" in vite
