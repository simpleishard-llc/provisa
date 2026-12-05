# Copyright (c) 2026 Kenneth Stott
# Canary: 042316e0-4138-48f2-8ebc-b1ce29654445
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every shipped classification kind is named in every UI locale (REQ-2147).

The Classification page reads ``classificationKinds.kind.<id>`` and ``.test.<id>``, and the
profile suggestions read ``.noun.<id>``, for each shipped kind. A kind without them is shown
under its raw dotted key."""

# Requirements: REQ-2147

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_KINDS = _ROOT / "provisa/profiler/classification_kinds.yaml"
_LOCALES = _ROOT / "provisa-ui/src/i18n/locales"
_CATALOGS = sorted(_LOCALES.glob("*/classificationKinds.json"))
_SECTIONS = ("kind", "test", "noun")


def _kind_ids() -> list[str]:
    return [k["id"] for k in yaml.safe_load(_KINDS.read_text())["kinds"]]


def test_every_locale_has_a_classification_kinds_catalog():
    locales = {p.parent.name for p in _CATALOGS}
    expected = {p.stem for p in _LOCALES.glob("*.json")} | {"en"}
    assert sorted(expected - locales) == []


@pytest.mark.parametrize("catalog", _CATALOGS, ids=lambda p: p.parent.name)
def test_each_shipped_kind_is_named_in_every_locale(catalog: Path):
    entries = json.loads(catalog.read_text())["classificationKinds"]
    missing = [
        f"{section}.{kind}"
        for kind in _kind_ids()
        for section in _SECTIONS
        if not (isinstance(entries[section].get(kind), str) and entries[section][kind].strip())
    ]
    assert missing == [], f"{catalog.relative_to(_ROOT)} has no {missing}"
