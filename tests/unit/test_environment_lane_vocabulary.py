# Copyright (c) 2026 Kenneth Stott
# Canary: 9d9f69da-6f73-452b-b470-aaaab635c4f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ENVIRONMENT and LANE stay apart on every surface an operator sees (REQ-1508).

An environment is what an org works in (prod, dev, test); a lane is where its federation engine
runs (shared, isolated, external). The two are independent facts, so no identifier, user-facing
string or CLI text may join or swap them."""

# Requirements: REQ-1508

from __future__ import annotations

import json
import re
from pathlib import Path

from provisa.core import environments

_ROOT = Path(__file__).parents[2]
_JOIN = re.compile(
    r"(environment|\benv\b|\benvs\b)[\w ,/-]{0,24}\blane|\blane[\w ,/-]{0,24}(environment|\benvs?\b)"
    r"|(environment|env)_?lane|lane_?(environment|env)",
    re.IGNORECASE,
)
_LANES = {"shared", "isolated", "external"}


def _lines(paths):
    for path in paths:
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            yield path, n, line


def test_no_api_field_or_identifier_in_the_server_joins_or_swaps_the_two_words():
    hits = [
        f"{p.relative_to(_ROOT)}:{n}: {line.strip()}"
        for p, n, line in _lines(sorted((_ROOT / "provisa").rglob("*.py")))
        if _JOIN.search(line)
    ]
    assert not hits, "\n".join(hits)


def test_no_admin_surface_string_or_cli_text_joins_or_swaps_the_two_words():
    surfaces = sorted((_ROOT / "provisa-ui/src/i18n/locales/en").glob("*.json"))
    surfaces += [_ROOT / "scripts/provisa", _ROOT / "install.sh"]
    hits = [
        f"{p.relative_to(_ROOT)}:{n}: {line.strip()}"
        for p, n, line in _lines(surfaces)
        if _JOIN.search(line)
    ]
    assert not hits, "\n".join(hits)


def test_the_environment_model_names_environments_only_and_no_engine_lane():
    # An environment is a named schema copy; its default is prod. None of the lane values is an
    # environment name the model hands out.
    assert environments.PROD == "prod"
    assert not (_LANES & {environments.PROD})
    source = Path(environments.__file__).read_text()
    assert not re.search(r"\blane\b", source, re.IGNORECASE)


def test_the_ui_locale_describes_lanes_as_engine_placement_never_as_environments():
    pages = json.loads((_ROOT / "provisa-ui/src/i18n/locales/en/pageHelp.json").read_text())
    text = json.dumps(pages)
    for sentence in re.findall(r"[^.\"]*\bengine lane\b[^.\"]*", text, re.IGNORECASE):
        assert "environment" not in sentence.lower(), sentence
