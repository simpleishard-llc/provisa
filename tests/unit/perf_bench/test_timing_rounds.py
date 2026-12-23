# Copyright (c) 2026 Kenneth Stott
# Canary: 8a1f3c57-2e64-4b9d-a0c7-51e9d2f46b83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The tables of the GraphQL comparison in rounds (REQ-2396, amended 2026-12-13 and 2026-12-15):
the mix with drawn variables as the headline and the volume forms, each figure the median of its
rounds with Provisa's difference, its 95% interval and verdict; the best steps with any
client-limited one starred; Redis and the receiver apart. Synthetic rounds, fixed seeds."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import lzma
import random
import sys
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import timing_rounds as tr  # noqa: E402

# Provisa twice as fast as Hasura everywhere.
MIDDLE = {"provisa": 1.0, "hasura": 2.0}


def _took(seed: str, middle: float, n: int = 300) -> list[float]:
    draw = random.Random(seed)
    return sorted(round(max(0.01, draw.gauss(middle, middle / 10)), 3) for _ in range(n))


def _step(product: str, clients: int, n: int, limited: bool = False) -> dict[str, Any]:
    took = _took(f"{product}/{clients}/{n}", MIDDLE[product] * clients)
    return {
        "concurrency": clients,
        "took_ms": took,
        "timeouts": 0,
        "errors": 0,
        "p50_ms": took[len(took) // 2 - 1],
        "rps": 1000 * clients / MIDDLE[product] + n,
        "harness_cpu_share": 0.95 if limited else 0.3,
        "client_limited": limited,
        "cpu_ms_per_request": {product: 0.5, "postgresql": 0.2, "redis": 0.01, "otlp": 0.002},
    }


def _round(n: int, limited: bool = False) -> dict[str, Any]:
    throughput, mixed = [], []
    for product in MIDDLE:
        for form in ("trips_1", "zone_trips_1"):
            throughput.append(
                {
                    "form": form,
                    "product": product,
                    "mode": "uncached",
                    "steps": [
                        _step(product, c, n, limited and product == "provisa" and c == 4)
                        for c in (1, 4)
                    ],
                }
            )
        cells = {k: _took(f"{product}/{k}/{n}", MIDDLE[product]) for k in ("flat/1", "join/10")}
        mixed.append(
            {
                "product": product,
                "rps": 500.0 / MIDDLE[product] + n,
                "timeouts": 0,
                "errors": 0,
                "errors_by_cell": {},
                "distinct_variable_sets": 1234,
                "took_ms": {"mixed": cells, "alone": cells},
            }
        )
    memory = {
        name: {"peak_bytes": 8 * 2**20, "current_bytes": 2**20}
        for name in ("postgresql", "redis", "otlp")
    }
    return {
        "facts": {"cores": {}},
        "throughput": throughput,
        "mixed": mixed,
        "service_memory": dict.fromkeys(MIDDLE, memory),
    }


def _dirs(tmp_path: Path, name: str, limited: bool = False) -> list[Path]:
    out = []
    for n in (1, 2, 3):
        d = tmp_path / f"{name}-{n}"
        d.mkdir()
        text = json.dumps(_round(n, limited))
        if n == 3:  # a results page keeps a round compressed
            (d / "timing.json.xz").write_bytes(lzma.compress(text.encode()))
        else:
            (d / "timing.json").write_text(text)
        out.append(d)
    return out


def test_the_mix_is_the_headline_with_a_verdict_on_each_figure(tmp_path: Path) -> None:
    rounds = tr.read(_dirs(tmp_path, "lean"))
    rows = tr.mix_rows(rounds, ["provisa", "hasura"])
    assert [r[0] for r in rows] == ["Hasura v2 Community Edition"]
    p50_said, rps_said = rows[0][3], rows[0][6]
    assert p50_said.endswith("ahead") and rps_said.endswith("ahead")


def test_each_cell_of_the_mix_is_compared_on_its_p50(tmp_path: Path) -> None:
    rounds = tr.read(_dirs(tmp_path, "lean"))
    rows = tr.mix_cell_rows(rounds, ["provisa", "hasura"])
    assert [r[0] for r in rows] == ["flat/1", "join/10"]
    assert all(r[1] == 900 for r in rows)  # three rounds of 300 answers
    assert all(r[-1].endswith("ahead") for r in rows)


def test_every_volume_case_has_both_figures_compared(tmp_path: Path) -> None:
    rounds = tr.read(_dirs(tmp_path, "lean"))
    rows = tr.volume_rows(rounds, "hasura")
    assert [(r[0], r[1]) for r in rows] == [
        ("trips_1", 1),
        ("zone_trips_1", 1),
        ("trips_1", 4),
        ("zone_trips_1", 4),
    ]
    assert all(r[4].endswith("ahead") and r[7].endswith("ahead") for r in rows)


def test_fewer_than_three_rounds_is_undecided(tmp_path: Path) -> None:
    rounds = tr.read(_dirs(tmp_path, "lean")[:2])
    rows = tr.volume_rows(rounds, "hasura")
    assert all(r[4].endswith("undecided") for r in rows)


def test_a_client_limited_best_step_is_starred(tmp_path: Path) -> None:
    clean = tr.best_rows(tr.read(_dirs(tmp_path, "lean")), ["provisa", "hasura"])
    assert not tr.starred(clean)
    limited = tr.best_rows(tr.read(_dirs(tmp_path, "limited", True)), ["provisa", "hasura"])
    assert {(r[0], r[1]) for r in tr.starred(limited)} == {
        ("Provisa", "trips_1"),
        ("Provisa", "zone_trips_1"),
    }


def test_redis_and_the_receiver_are_reported_apart(tmp_path: Path) -> None:
    rows = tr.service_rows(tr.read(_dirs(tmp_path, "lean")), ["provisa", "hasura"])
    assert rows[0][1:] == [0.01, 0.002, 0.2, 8.0, 8.0, 8.0]


def test_the_report_counts_verdicts_and_names_the_distinct_variable_sets(
    tmp_path: Path, capsys
) -> None:
    lean, bare = _dirs(tmp_path, "lean"), _dirs(tmp_path, "bare")
    argv = ["--indexed", *map(str, lean), "--no-index", *map(str, bare)]
    assert tr.main(argv) == 0
    out = capsys.readouterr().out
    assert "## Indexed: 3 rounds" in out and "## No index: 3 rounds" in out
    assert "Distinct variable sets played a round: 1,234." in out
    assert "| indexed | Hasura" in out
    assert "| p50 | 4 | 0 | 0 | 0 | 0 | 4 | ahead |" in out
    assert "Best steps starred (client-limited): 0." in out


def test_a_case_with_answers_not_the_gates_is_not_compared(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path, "lean")
    first = json.loads((dirs[0] / "timing.json").read_text())
    first["throughput"][0]["steps"][0]["errors"] = 7
    first["mixed"][0]["errors"] = 3
    first["mixed"][0]["errors_by_cell"] = {"flat/1": 3}
    (dirs[0] / "timing.json").write_text(json.dumps(first))
    rounds = tr.read(dirs)
    rows = tr.volume_rows(rounds, "hasura")
    assert rows[0][:2] == ["trips_1", 1]
    assert rows[0][4] == "Provisa: 7 answers not the gate's: uncompared"
    assert all(r[4].endswith("ahead") for r in rows[1:])
    assert tr.mix_rows(rounds, ["provisa", "hasura"])[0][3].endswith("uncompared")
    cells = {r[0]: r[-1] for r in tr.mix_cell_rows(rounds, ["provisa", "hasura"])}
    assert cells["flat/1"].endswith("uncompared") and cells["join/10"].endswith("ahead")
