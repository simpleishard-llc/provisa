# Copyright (c) 2026 Kenneth Stott
# Canary: 56f03aeb-8c48-4717-af26-6e05b5414eb1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The list of slower cases and the check that each has been taken apart: a run with one nobody
has looked into does not pass."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_paths as np  # noqa: E402
import nested_slower as sl  # noqa: E402

EARLIER = BENCH / "results" / "competitor-timing" / "2026-12-13" / "lean"


def _step(product: str, p50: float, rps: float, **more: object) -> dict[str, object]:
    named = {"setup": "lean", "form": "zone_trips_1", "values_in": "variables", "clients": 1}
    return named | {"product": product, "p50_ms": p50, "rps": rps} | more


def _run(tmp: Path, provisa: float, hasura: float, **parts: object) -> Path:
    steps = [_step("provisa", provisa, 100.0), _step("hasura", hasura, 100.0)]
    (tmp / "nested-lean.json").write_text(json.dumps({"steps": steps}))
    for name, body in parts.items():
        (tmp / f"nested-{name}.json").write_text(json.dumps(body))
    return tmp


def _broken_down(**python: object) -> dict[str, object]:
    steps = [
        {"step": np.ADAPTER_STEP, "language": np.RUST, "ms": 0.1, "cpu_ms": 0.1},
        {"step": "run the statement", "language": np.POSTGRESQL, "ms": 1.0, "cpu_ms": 1.0},
    ]
    if python:
        steps.append({"step": "x", "language": np.PYTHON, "ms": 1.0, "cpu_ms": 1.0, **python})
    row = _step("provisa", 2.0, 100.0)
    return {"rows": [row | {"mean_ms": 2.0, "steps": steps}]}


def test_a_slower_case_with_no_breakdown_fails_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sl.main([str(_run(tmp_path, 2.0, 1.0))]) == 1
    said = capsys.readouterr().out
    assert "MISSING  lean, zone_trips_1 (variables), 1 clients" in said
    assert "no breakdown" in said and "1 slower cases, 1 without" in said


def test_a_slower_case_taken_apart_passes(tmp_path: Path) -> None:
    assert sl.main([str(_run(tmp_path, 2.0, 1.0, paths=_broken_down()))]) == 0


def test_a_python_step_without_a_verdict_is_a_missing_breakdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sl.main([str(_run(tmp_path, 2.0, 1.0, paths=_broken_down(verdict=None)))]) == 1
    assert "x: no verdict on compiling it" in capsys.readouterr().out


def test_a_faster_case_is_not_listed(tmp_path: Path) -> None:
    assert sl.traced(_run(tmp_path, 1.0, 2.0)) == []


def test_fewer_requests_a_second_is_slower_too() -> None:
    key = sl.Key("lean", "f", "variables", 64)
    assert sl.Case(key, 1.0, 1.0, 90.0, 100.0).slower
    assert not sl.Case(key, 1.0, 1.0, 100.0, 100.0).slower


def test_a_case_of_one_product_is_an_error() -> None:
    with pytest.raises(ValueError, match="alone"):
        sl.compared([_step("provisa", 1.0, 1.0)])


def test_the_run_of_2026_12_13_has_its_known_slower_cases() -> None:
    keys = {c.key for c in sl.worst_first(sl.read_earlier([str(EARLIER)]))}
    assert sl.Key("carried", "trips_100000", "uncached", 1) in keys
    assert sl.Key("carried", "trips_1", "cached", 1) in keys
    assert sl.Key("carried", "zone_trips_1", "uncached", 64) in keys
    assert sl.Key("carried", "trips_1", "uncached", 1) not in keys


def test_an_earlier_case_is_settled_by_being_no_longer_slower(tmp_path: Path) -> None:
    key = sl.Key("carried", "trips_1", "cached", 1)
    then = sl.Case(key, 3.5, 1.4, 270.0, 714.0)
    head = {"setup": "carried", "form": "trips_1", "values_in": "cached"}
    for now_ms, lacking in ((1.0, []), (3.0, ["no breakdown"])):
        steps = [_step("provisa", now_ms, 900.0) | head, _step("hasura", 1.4, 714.0) | head]
        (found,) = sl.traced(_run(tmp_path, 1.0, 2.0, carried={"steps": steps}), [then])
        assert found.lacking == lacking


def test_an_earlier_case_not_measured_again_is_missing(tmp_path: Path) -> None:
    then = sl.Case(sl.Key("carried", "trips_1", "cached", 1), 3.5, 1.4, 270.0, 714.0)
    (found,) = sl.traced(_run(tmp_path, 1.0, 2.0), [then])
    assert found.lacking == ["no breakdown"]


def test_a_form_provisa_fails_is_the_first_case_and_needs_its_breakdown(tmp_path: Path) -> None:
    head = {"form": "two_lists_10000"}
    failed = {k: v for k, v in _step("provisa", 0, 0, failed="HTTP 504").items() if k != "p50_ms"}
    steps = [_step("provisa", 2.0, 1.0), _step("hasura", 1.0, 2.0), failed | head]
    steps += [_step("hasura", 90.0, 9.0) | head | {"clients": n} for n in (1, 16)]
    (tmp_path / "nested-lean.json").write_text(json.dumps({"steps": steps}))
    first, second = sl.traced(tmp_path)
    assert first.case.key == sl.Key("lean", "two_lists_10000", "variables", 1)
    assert first.case.failed == "HTTP 504" and first.lacking == ["no breakdown"]
    assert "FAILS (HTTP 504)" in sl.line(first)
    assert second.case.key.form == "zone_trips_1"
