# Copyright (c) 2026 SimpleIsHard LLC
# Canary: f22c535c-d660-4762-8ab5-243e63ab76a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The repository's security policy (soft-launch prerequisite, maintainer 2026-11-02).

GitHub's community profile reads SECURITY.md at the repository root. Reports go only through
GitHub's private vulnerability reporting, so the policy names that route and carries no email
address and no promised response time.
"""

from __future__ import annotations

import re
from pathlib import Path

POLICY = Path(__file__).resolve().parents[2] / "SECURITY.md"


def _text() -> str:
    assert POLICY.is_file(), f"{POLICY} is missing"
    return POLICY.read_text(encoding="utf-8")


def test_policy_names_private_reporting_route() -> None:
    text = _text()
    assert "Report a vulnerability" in text
    assert "https://github.com/simpleishard-llc/provisa/security/advisories/new" in text
    assert "public issue" in text


def test_policy_has_no_email_and_no_response_time() -> None:
    text = _text()
    assert re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text) is None
    assert re.search(r"\bwithin\b|\bbusiness days?\b|\bhours\b", text, re.IGNORECASE) is None


def test_policy_states_what_to_include_and_supported_versions() -> None:
    text = _text()
    assert "image tag" in text
    assert "latest release" in text
    assert "fixed forward" in text
