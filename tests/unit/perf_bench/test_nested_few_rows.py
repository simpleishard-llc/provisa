# Copyright (c) 2026 Kenneth Stott
# Canary: 1a7c167e-24a8-467d-86c3-0298c82394dd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The nested forms for parents with few rows, against another product: the draw, the cells it is
played at, the first requests after a restart, the stage and its tables."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_bench as nb  # noqa: E402
import nested_forms as nf  # noqa: E402
import nested_rounds as nr  # noqa: E402
import pytest  # noqa: E402

ZONES = (
    nf.ZoneKey(1, 0, 0),
    nf.ZoneKey(2, 3, 4),
    nf.ZoneKey(3, 9, 30),
    nf.ZoneKey(4, 40, 49),
    nf.ZoneKey(5, 0, 5),  # nothing began there
    nf.ZoneKey(6, 10, 700),
    nf.ZoneKey(7, 90_000, 80_000),
)
FORMS = ["zone_trips", "two_lists"]


def _keys(sparse: bool) -> nf.Keys:
    return nf.Keys(ZONES, 3_000_000, datetime(2024, 1, 1), 31, sparse)


def test_a_limit_is_the_limit_of_each_list_a_form_reads() -> None:
    cells = nf.cells_at(FORMS, [10, 50])
    assert [c.key for c in cells] == [
        "zone_trips_10",
        "zone_trips_50",
        "two_lists_20",
        "two_lists_100",
    ]
    for sparse in (False, True):
        drawn = [nf.alone(c, _keys(sparse), "timed", 1)[0].values["n"] for c in cells]
        assert drawn == [10, 50, 10, 50]


@pytest.mark.parametrize(
    ("cell", "zones"),
    [
        (nf.Cell("zone_trips", 10), {2, 3}),
        (nf.Cell("zone_trips", 50), {2, 3, 4, 6}),
        (nf.Cell("two_lists", 20), {2}),
        (nf.Cell("two_lists", 100), {2, 3, 4}),
    ],
)
def test_the_zones_with_few_rows_have_some_and_fewer_than_the_limit(
    cell: nf.Cell, zones: set[int]
) -> None:
    drawn = nf.alone(cell, _keys(True), "timed", 400)
    assert {a.values["zone"] for a in drawn} == zones
    assert drawn == nf.alone(cell, _keys(True), "timed", 400)
    # each as likely as another, not by its trips
    counts = [sum(a.values["zone"] == z for a in drawn) for z in zones]
    assert min(counts) > 400 / len(zones) / 2


def test_the_busy_draw_is_as_it_was() -> None:
    for cell in nf.cells_at(FORMS, [10, 50]):
        assert {a.values["zone"] for a in nf.alone(cell, _keys(False), "timed", 50)} == {7}


def _args(**more: Any) -> argparse.Namespace:
    given = {"sparse_zone": True, "forms": FORMS, "limits": [10, 50], "largest": None}
    return argparse.Namespace(**(given | {"restarts": 2} | more))


class _Stack:
    """A stack whose products answer at once, noting each restart and request."""

    def __init__(self, out: Path) -> None:
        self.out, self.cores, self.products = out, {}, ("provisa", "hasura")
        self.did: list[tuple[str, str]] = []
        self.cpu = 0.0

    def rows(self, sql: str) -> list[dict[str, Any]]:
        if "percentile_disc" in sql:
            day = datetime(2024, 1, 1)
            return [{"last": 3_000_000, "first": day, "until": day}]
        if "GROUP BY" not in sql:
            return [{"id": z.id} for z in ZONES]
        name = "dropoffs" if nf.DROPOFF_ZONE in sql else "pickups"
        return [{"id": z.id, "n": getattr(z, name)} for z in ZONES]

    def restart(self, product: str) -> None:
        self.did.append(("restart", product))

    def settle(self, product: str) -> None: ...

    def run_alone(self, product: str) -> None: ...

    def thaw(self) -> None: ...

    def url(self, product: str) -> str:
        return product

    def cpu_seconds(self, product: str) -> float:
        self.cpu += 0.001
        return self.cpu

    def postgresql_cpu_seconds(self) -> float:
        return 2 * self.cpu


def _run(tmp_path: Path, args: argparse.Namespace) -> tuple[nb.Run, _Stack]:
    stack = _Stack(tmp_path)
    return nb.Run(args, stack, tmp_path / "loadgen"), stack  # type: ignore[arg-type]


def test_every_part_draws_from_the_keys_of_the_run_and_its_file_names_the_zones(
    tmp_path: Path,
) -> None:
    run, _ = _run(tmp_path, _args())
    assert run.keys(False).sparse
    run.write("lean", {"steps": []})
    held = json.loads((tmp_path / "nested-lean.json").read_text())
    assert held["sparse_zones"]["two_lists_20"] == [{"id": 2, "pickups": 3, "dropoffs": 4}]
    assert [z["id"] for z in held["sparse_zones"]["zone_trips_10"]] == [2, 3]
    busy, _ = _run(tmp_path, _args(sparse_zone=False))
    assert not busy.keys(False).sparse
    busy.write("lean", {"steps": []})
    assert "sparse_zones" not in json.loads((tmp_path / "nested-lean.json").read_text())


def test_each_of_the_runs_cells_is_first_asked_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, stack = _run(tmp_path, _args())
    monkeypatch.setattr(run, "up", lambda how: None)

    def answered(client: Any, url: str, body: Any, headers: Any) -> tuple[float, int, bytes]:
        stack.did.append(("ask", url))
        return 5.0, 200, b"{}"

    monkeypatch.setattr(nb.ct, "timed_request", answered)
    run.compile()
    once = [("restart", "provisa"), *[("ask", "provisa")] * 4]
    assert stack.did[: 5 * 8] == once * 8  # four cells, two restarts of each
    rows = json.loads((tmp_path / "nested-compile.json").read_text())["rows"]
    assert len(rows) == 2 * 4 * 2
    assert rows[0]["ms"] == [5.0] * 4
    assert rows[0]["cpu_ms"][0] == pytest.approx({"product": 1.0, "postgresql": 2.0})


def test_the_stage_plays_both_draws_in_turn(tmp_path: Path) -> None:
    (tmp_path / "step.sh").write_text('step() { shift; "$@"; }\nfinish() { :; }\n')
    stub = tmp_path / "spot.sh"
    stub.write_text("#!/bin/bash\nexit 0\n")
    stub.chmod(0o755)
    out = tmp_path / "out"
    env = os.environ | {"SPOT_BENCH": str(stub), "OUT": str(out), "HOME": str(tmp_path)}
    asked = ["--ref", "abc", "--stages", "nested-few-rows", "--product", "hasura"]
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    job = (out / "timing-job.sh").read_text().replace("step setup setup\n", "")
    # the steps' own command is noted in place of run
    job = job.replace("for stage in $STAGES", 'bench() { echo "$@"; }\nfor stage in $STAGES', 1)
    said = subprocess.run(["bash", "-c", job], check=True, env=env, capture_output=True, text=True)
    lines = said.stdout.splitlines()
    names = [line.split()[1] for line in lines]
    assert names == [
        *("smoke-busy", "smoke-few"),
        *("busy-1", "few-1", "few-2", "busy-2", "busy-3", "few-3"),
        *("busy-first", "few-first"),
    ]
    for name, line in zip(names, lines, strict=True):
        assert ("--sparse-zone" in line) == ("few" in name)
        assert "--forms zone_trips two_lists --limits 10 50" in line
    assert "--parts lean plans" in lines[2] and "--parts compile" in lines[-1]


def _step(product: str, p50: float) -> dict[str, Any]:
    held = {"product": product, "form": "zone_trips_10", "values_in": "variables", "clients": 1}
    held |= {"p50_ms": p50, "p95_ms": p50, "rps": 1000 / p50, "limit_s": 30.0, "requests": 5}
    held |= {"timeouts": 0, "errors": 0, "error_samples": [], "took_ms": [p50] * 5}
    return held | {"cpu_ms_per_request": {"product": 0.1, "postgresql": 0.2}}


def _round(at: Path, sparse: bool, zones: Any = None, cached: bool = False) -> Path:
    at.mkdir()
    steps = [_step("provisa", 1.0), _step("hasura", 2.0)]
    lean: dict[str, Any] = {"steps": steps, "gate": [], "cores": {}}
    if sparse:
        lean["sparse_zones"] = {"zone_trips_10": zones or [nb.asdict(z) for z in ZONES[1:3]]}
    sql = 'SELECT * FROM "taxi_trips"'
    plan = "Index Scan on taxi_trips\nExecution Time: 0.5 ms"
    asked = {"form": "zone_trips_10", "sql": [sql], "parameters": [[]], "plans": [plan]}
    mine = asked | ({"sql": [], "parameters": [], "plans": []} if cached else {})
    plans = [mine | {"product": "provisa"}, asked | {"product": "hasura"}]
    cpu = [{"product": 9.0, "postgresql": 3.0}]
    first = {"form": "zone_trips_10", "ms": [40.0, 1.0], "cpu_ms": cpu}
    (at / "nested-lean.json").write_text(json.dumps(lean))
    (at / "nested-plans.json").write_text(json.dumps({"rows": plans, "cores": {}}))
    held = {"rows": [first | {"product": p} for p in ("provisa", "hasura")], "cores": {}}
    (at / "nested-compile.json").write_text(json.dumps(held))
    return at


def test_the_tables_of_the_draws(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    busy = [str(_round(tmp_path / f"b{n}", False)) for n in range(3)]
    few = [str(_round(tmp_path / f"f{n}", True, cached=True)) for n in range(3)]
    assert nr.main(["--busy", *busy, "--few", *few]) == 0
    said = capsys.readouterr().out
    assert "Rounds: busy 3, few rows 3." in said
    assert "| zone_trips_10 | 2 | pickups | 3 | 6.00 | 9 |" in said
    assert "| Hasura | few rows | 1 | 1 | 0 | 0 | 1 |" in said
    assert "few rows: Hasura PG CPU ms" in said
    assert "| zone_trips_10 | busy | Provisa | 1 | no | 0.50 (0.50 to 0.50) |" in said
    assert "| zone_trips_10 | few rows | Provisa | 0 | YES |" in said
    assert "| zone_trips_10 | few rows | Hasura | 3 | 40.0 (40.0 to 40.0) | 9.00" in said


def test_rounds_of_other_zones_are_no_rounds_of_one_draw(tmp_path: Path) -> None:
    few = [_round(tmp_path / "f1", True), _round(tmp_path / "f2", True, [{"pickups": 1}])]
    with pytest.raises(ValueError, match="different zones"):
        nr.report_draws({"busy": [_round(tmp_path / "b", False)], "few rows": few})


@pytest.mark.parametrize("asked", [["--busy", "a"], ["--busy", "a", "--no-index", "b"], []])
def test_the_report_is_asked_for_both_sides(asked: list[str]) -> None:
    with pytest.raises(SystemExit):
        nr.main(asked)
