# Copyright (c) 2026 Kenneth Stott
# Canary: 42b845b2-fe3b-445f-b809-e880c47de8b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every reason a refresh copied a table whole is worded in every UI locale (REQ-874, REQ-926).

A replica's status line reads ``replicaBuild.delta.skip.<code>`` for the ``delta_skipped`` code
its build recorded. A code without text is shown under its raw dotted key."""

# Requirements: REQ-874, REQ-926

from __future__ import annotations

import json
from pathlib import Path

import pytest

from provisa.federation import delta

_ROOT = Path(__file__).resolve().parents[2]
_LOCALES = _ROOT / "provisa-ui/src/i18n/locales"
_LNGS = sorted(p.stem for p in _LOCALES.glob("*.json"))
_CODES = {value for name, value in vars(delta).items() if name.startswith("SKIP_")}


def test_the_codes_and_locales_are_found():
    assert {delta.SKIP_NO_KEY, delta.SKIP_PREFLIGHT} <= _CODES
    assert {"en", "de", "es"} <= set(_LNGS)


@pytest.mark.parametrize("lng", _LNGS)
def test_each_whole_rebuild_reason_has_text(lng: str):
    catalog = json.loads((_LOCALES / lng / "replicaBuild.json").read_text(encoding="utf-8"))
    texts = catalog["replicaBuild"]["delta"]["skip"]
    worded = {code for code, text in texts.items() if text.strip()}
    assert sorted(_CODES - worded) == [], f"{lng} has no text for these codes"
    assert sorted(worded - _CODES) == [], f"{lng} words codes no build records"
