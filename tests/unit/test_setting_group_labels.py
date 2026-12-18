# Copyright (c) 2026 Kenneth Stott
# Canary: 3d6379b0-6f49-44a8-b58e-ccb199f137fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every group the settings page shows has a title in every UI locale (REQ-1913).

The page (``SettingField``) folds a grouped card's settings into panels titled
``adminPage.setting.group.<id>``. The group of a network setting comes from its key by the rule in
``provisa-ui/src/components/admin/settingGroups.ts`` (``networkTransport``); this test reads that
rule's patterns from the file, so a new transport setting without a title in some locale fails here
instead of showing its raw key on the page."""

# Requirements: REQ-1913

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from provisa.core import settings_catalog

_UI = Path(__file__).resolve().parents[2] / "provisa-ui/src"
_LOCALES = _UI / "i18n/locales"
_GROUPS_TS = _UI / "components/admin/settingGroups.ts"


def _transport_patterns() -> list[re.Pattern[str]]:
    """The key patterns ``networkTransport`` tries, in order, as written in settingGroups.ts."""
    source = _GROUPS_TS.read_text()
    body = source[source.index("export function networkTransport") :]
    body = body[: body.index("\n}\n")]
    patterns = [re.compile(p) for p in re.findall(r"/(\^[^/]+\$)/\.exec\(s\.key\)", body)]
    assert patterns, "settingGroups.ts networkTransport names no key pattern"
    return patterns


def _network_groups() -> set[str]:
    patterns = _transport_patterns()
    groups = set()
    for setting in settings_catalog.DECLARED:
        if setting.card != "network":
            continue
        match = next((m for p in patterns if (m := p.match(setting.key))), None)
        groups.add(match.group(1) if match else "general")
    return groups


def _locales() -> list[str]:
    return sorted(p.name for p in _LOCALES.iterdir() if p.is_dir())


def test_the_grouped_cards_are_the_network_card_only():
    """The test derives groups for the network card; a newly grouped card must be added here."""
    source = _GROUPS_TS.read_text()
    table = source[source.index("export const CARD_GROUPS") :]
    table = table[: table.index("};")]
    assert re.findall(r"^\s+(\w+):", table, re.M) == ["network"]


@pytest.mark.parametrize("locale", _locales())
def test_every_setting_group_has_a_title_in_each_locale(locale):
    titles = json.loads((_LOCALES / locale / "adminPage.json").read_text())["adminPage"]["setting"][
        "group"
    ]
    missing = sorted(
        g for g in _network_groups() if not (isinstance(titles.get(g), str) and titles[g].strip())
    )
    assert not missing, f"{locale}/adminPage.json adminPage.setting.group has no {missing}"
