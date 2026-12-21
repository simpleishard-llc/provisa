# Copyright (c) 2026 Kenneth Stott
# Canary: e04cc671-46b1-4955-a60d-2c06082830b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tier a demo's tour is walked on (tests/integration/demo_tour_tier.py) reaches the sandbox AI
as the demos site's does (REQ-2006, REQ-2201): banksecrecy's find_terms step starts a scan, and a
sandbox with no model for finding terms has its Start refused, so the walk stalled on that step."""

# Requirements: REQ-2006, REQ-2201

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]


def _cloud_sandbox_ai() -> dict[str, str]:
    """The sandbox AI variables deploy-cloud.sh writes into the tier's compose overlay, as the tier
    reads them: the heredoc's escaped dollar and compose's doubled one each unescaped."""
    text = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    found = dict(re.findall(r'^\s+(PROVISA_SANDBOX_AI_\w+): "(.*)"$', text, re.MULTILINE))
    return {name: value.replace("\\$\\$", "$") for name, value in found.items()}


def test_the_tour_tier_names_the_cloud_tiers_sandbox_ai(monkeypatch):
    from tests.integration.demo_tour_tier import sandbox_ai_env

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-not-a-real-key")
    cloud = _cloud_sandbox_ai()
    assert set(cloud) == {"PROVISA_SANDBOX_AI_BASE_URL", "PROVISA_SANDBOX_AI_API_KEY"}
    assert sandbox_ai_env() == cloud


def test_the_tour_tier_refuses_to_start_without_the_key(monkeypatch):
    from tests.integration.demo_tour_tier import sandbox_ai_env

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY is unset"):
        sandbox_ai_env()
