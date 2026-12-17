# Copyright (c) 2026 Kenneth Stott
# Canary: 6e1d4b87-9a23-4f5c-b8e0-2c7f3a9d5e14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The channel notices an MCP call's person is owed (REQ-2411), stood in for a test whose state
has no model store to read them from. Every tools/call reads them; what they say and when is held
in test_channels.py and test_mcp_channels.py, on a control plane."""

from __future__ import annotations

from typing import Any


def owing(monkeypatch: Any, lines: tuple[str, ...] = ()) -> None:
    """Every call's person is owed ``lines`` (none: nothing to act on)."""

    async def _owed(_state: Any, _user_id: str) -> list[str]:
        return list(lines)

    monkeypatch.setattr("provisa.channels.service.owed_notices", _owed)
