# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e5f21-9c4a-4d7e-a6b0-52f1c8d9e374
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every server.limits key a shipped config sets is a declared setting (REQ-1913).

A key no setting reads is silently ignored: the demos asked for
server.limits.trino_query_timeout, which nothing reads, so gleif's 180 s ran at the 120 s default
of limits.engine_query_timeout.
"""

# Requirements: REQ-1913

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.core.settings_catalog import DECLARED

ROOT = Path(__file__).resolve().parents[2]

SHIPPED = sorted(
    [
        *ROOT.glob("config/*.yaml"),
        *ROOT.glob("demo/named/*/config.yaml"),
        ROOT / "scripts/new_demo_template/config.yaml",
    ]
)

DECLARED_LIMITS = {
    s.config_path[2]
    for s in DECLARED
    if s.config_path is not None
    and len(s.config_path) == 3
    and s.config_path[:2] == ("server", "limits")
}


def test_shipped_configs_found() -> None:
    assert len(SHIPPED) > 10
    assert "engine_query_timeout" in DECLARED_LIMITS


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: str(p.relative_to(ROOT)))
def test_shipped_config_limits_are_declared(path: Path) -> None:
    config = yaml.safe_load(path.read_text())
    limits = (config.get("server") or {}).get("limits") or {}
    undeclared = sorted(set(limits) - DECLARED_LIMITS)
    assert not undeclared, (
        f"{path.relative_to(ROOT)} sets server.limits keys no setting declares: {undeclared}; "
        f"declared: {sorted(DECLARED_LIMITS)}"
    )
