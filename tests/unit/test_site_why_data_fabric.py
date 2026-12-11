# Copyright (c) 2026 Kenneth Stott
# Canary: e1bf6c45-54a5-4d4d-8bab-a1427fc0d136
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2388: /why/data-fabric states the target state at a high level. It leads with sovereignty,
then hybrid placement, then the cost settings. Those settings are the customer's: the page says
Provisa lets you optimize, never that it optimizes for you, and states no cost figure."""

from __future__ import annotations

import html
import re
from pathlib import Path

_PAGE = Path(__file__).resolve().parents[2] / "site" / "why" / "data-fabric.html"


def _body_text() -> str:
    body = re.search(
        r'<div class="doc-body">(.*?)</div>\s*<div class="doc-next">', _PAGE.read_text(), re.S
    )
    assert body, "page has no doc-body"
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body.group(1))))


def _h2_ids() -> list[str]:
    return re.findall(r'<h2 id="([^"]+)"', _PAGE.read_text())


def test_page_exists_with_its_canonical_url():
    text = _PAGE.read_text()
    assert '<link rel="canonical" href="https://provisa.dev/why/data-fabric" />' in text
    assert "<title>" in text and 'name="description"' in text


def test_sections_lead_with_sovereignty_then_hybrid_then_cost():
    assert _h2_ids()[:3] == ["sovereignty", "hybrid", "cost"]


def test_sovereignty_states_each_target_state_rule():
    text = _body_text().lower()
    for claim in (
        "one model across clusters",
        "home region builds its replica",
        "only the rows their rules allow",
        "refused",
        "names the region that answered",
        "no call home",
        "egress rule",
        "leaving a provider is configuration",
    ):
        assert claim in text, claim


def test_hybrid_places_each_workload_on_four_factors():
    text = _body_text().lower()
    for factor in ("performance", "cost", "security", "sovereignty"):
        assert factor in text, factor
    assert "the rules stay the same everywhere" in text


def test_cost_section_names_each_setting():
    text = _body_text().lower()
    for claim in (
        "compute runs where the data is",
        "crosses a region once",
        "cheapest engine that serves",
        "caching",
        "replicas",
        "switching cost",
    ):
        assert claim in text, claim


def test_provisa_lets_you_optimize_and_never_optimizes_for_you():
    text = _body_text().lower()
    assert "lets you optimize" in text
    for claim in ("optimizes for you", "automatically optimiz", "provisa optimizes", "optimizer"):
        assert claim not in text, claim


def test_page_states_no_cost_figure():
    text = _body_text()
    assert not re.search(r"[$€£]\s?\d|\d+(\.\d+)?\s?%|\d+\s?x\b|\b\d+\s?times\b", text), re.search(
        r"[$€£]\s?\d|\d+(\.\d+)?\s?%|\d+\s?x\b|\b\d+\s?times\b", text
    )
