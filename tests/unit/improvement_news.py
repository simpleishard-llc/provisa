# Copyright (c) 2026 Kenneth Stott
# Canary: 483c4891-fe52-44af-acd1-eb83b5621411
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A chat turn's stand-in state holds no control plane to read a person's improvement requests
from. Imported by a module of such turns, this fixture says nobody has asked for anything."""

# Requirements: REQ-2467

from __future__ import annotations

from typing import Any

import pytest

from provisa.api.mcp import improvement_tools


@pytest.fixture(autouse=True)
def no_improvement_news(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none(state: Any, _person: str | None) -> improvement_tools.News:
        return improvement_tools.News(state, [])

    monkeypatch.setattr(improvement_tools.News, "of", _none)
