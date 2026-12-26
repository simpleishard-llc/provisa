# Copyright (c) 2026 Kenneth Stott
# Canary: 3c7e9a12-5b40-4d8f-a6e1-0f2b9d7c4e58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The BI tools' data queries captured in CI (REQ-2404; docs/arch/pgwire-adapter-design.md
section 11, job 6): Metabase's saved questions and dashboard and Grafana's dashboard, filtered by
date, run through the recording proxy against PostgreSQL 17 with the conformance fixture, every
statement kept. The files are written into the lane's results (uploaded with the lane), from where
they are committed to scripts/conformance/bi_tools/data/."""

# Requirements: REQ-2404

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "conformance"))  # the scripts' sibling imports

from bi_tools import capture  # noqa: E402

pytestmark = [pytest.mark.integration]

#: The lane uploads results/ as its artifact.
OUT = REPO / "results" / "bi_tools_data"


def _reads_of_orders(statements: list[dict]) -> list[dict]:
    return [s for s in statements if "bi_order" in s["sql"]]


def test_bi_tools_data_queries_are_captured_with_every_statement_kept(tmp_path):
    written = capture.data(["metabase", "grafana"], tmp_path / "bi-data.jsonl", OUT)
    assert [p.name for p in written] == ["metabase.yaml", "grafana.yaml"]
    docs = {p.stem: yaml.safe_load(p.read_text()) for p in written}

    for tool, doc in docs.items():
        statements = doc["statements"]
        assert [s["id"] for s in statements] == list(range(1, len(statements) + 1))
        assert {s["step"] for s in statements} <= set(doc["steps"])
        # every step sent something: a run that sent nothing was answered from somewhere else
        assert {s["step"] for s in statements} == set(doc["steps"]), tool
        # repeats are kept: the same read, opened again, is there each time it was sent
        repeats = Counter(capture.statement_key(s) for s in _reads_of_orders(statements))
        assert max(repeats.values()) >= capture.REPEATS, (tool, repeats.most_common(3))

    metabase = docs["metabase"]["statements"]
    for kind in ("saved question", "ad hoc question", "dashboard"):
        assert _reads_of_orders([s for s in metabase if kind in s["step"]]), kind
    assert any(
        "2026-01-01" in str(s.get("params")) + s["sql"] for s in _reads_of_orders(metabase)
    ), "the date filter's value is in the reads"

    grafana = docs["grafana"]["statements"]
    assert all("dashboard" in s["step"] for s in grafana)
    assert any("2026-01-01" in s["sql"] for s in _reads_of_orders(grafana)), (
        "$__timeFilter writes the range into the text"
    )
    assert any("types_fixture" in s["sql"] for s in grafana)
