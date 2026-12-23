# Copyright (c) 2026 Kenneth Stott
# Canary: 1dbead03-16c8-4deb-b9cb-a4bce8e559f5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The nested comparison on a database without an index on the child keys: which indexes go, what
both products are told of the many parents, how a timeout is told, and the tables of the rounds."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_volume as cv  # noqa: E402
import nested_bench as nb  # noqa: E402
import nested_forms as nf  # noqa: E402
import nested_index as ni  # noqa: E402
import nested_rounds as nr  # noqa: E402
import statements as st  # noqa: E402


def _index(table: str, name: str, leads: str | None) -> dict[str, Any]:
    return {"table_name": table, "index_name": name, "leads": leads, "definition": name}


HELD = [
    _index("taxi_trips", "taxi_trips_pkey", "trip_id"),
    _index("taxi_trips", "taxi_trips_pickup_zone_id_idx", "pickup_zone_id"),
    _index("taxi_trips", "bench_zone_time", "pickup_zone_id"),
    _index("taxi_trips", "bench_dropoff", "dropoff_zone_id"),
    _index("taxi_zones", "taxi_zones_pkey", "location_id"),
    _index("bench_parents", "bench_parents_rank_idx", "rank"),
    _index("bench_children", "bench_children_pkey", "child_id"),
    _index("bench_children", "bench_children_of_parent_idx", "of_parent"),
    _index("bench_children", "on_an_expression", None),
]
CHILD_KEYS = [
    "taxi_trips_pickup_zone_id_idx",
    "bench_zone_time",
    "bench_dropoff",
    "bench_children_of_parent_idx",
]


def test_only_the_indexes_on_the_child_keys_are_dropped() -> None:
    held, ran = list(HELD), []

    def execute(sql: str) -> None:
        ran.append(sql)
        held[:] = [i for i in held if f'"{i["index_name"]}"' not in sql]

    assert ni.drop(lambda _: held, execute) == CHILD_KEYS
    assert [i["index_name"] for i in held] == [
        i["index_name"] for i in HELD if i["index_name"] not in CHILD_KEYS
    ]
    with pytest.raises(RuntimeError, match="nothing to take away"):
        ni.drop(lambda _: held, execute)


def test_an_index_that_stays_stops_the_run() -> None:
    with pytest.raises(RuntimeError, match="still on a child key"):
        ni.drop(lambda _: HELD, lambda _: None)


def test_the_many_parents_are_read_by_a_range_of_their_rank() -> None:
    keys = nf.Keys((), 0, None, 0)  # type: ignore[arg-type]
    assert [c.size for c in nf.cells(nf.WIDE)] == [1, 20, 2_000, 200_000]
    for cell in nf.cells(nf.WIDE):
        for asked in nf.alone(cell, keys, "timed", 50):
            first, last = asked.values["first"], asked.values["last"]
            assert last - first == cell.size and 1 <= first and last <= nf.PARENTS + 1


def test_both_products_spell_the_many_parents() -> None:
    kind = nf.FORMS["parents_children"]
    values = {"first": 5, "last": 25}
    assert nf.spelled("provisa", kind, values, True)["query"] == (
        "query { pb__benchParents(where: {rank: {gte: 5, lt: 25}}, order_by: {parentId: asc}) "
        "{ parentId rank name children(order_by: {childId: asc}) { childId amount label } } }"
    )
    assert nf.spelled("hasura", kind, values, True)["query"] == (
        "query { bench_parents(where: {rank: {_gte: 5, _lt: 25}}, order_by: {parent_id: asc}) "
        "{ parent_id rank name children(order_by: {child_id: asc}) { child_id amount label } } }"
    )
    assert nf.spelled("postgraphile", kind, values, True)["query"] == (
        "query { allBenchParents(filter: {rank: {greaterThanOrEqualTo: 5, lessThan: 25}}, "
        "orderBy: [PARENT_ID_ASC]) { nodes { parentId rank name benchChildrenByOfParent("
        "orderBy: [CHILD_ID_ASC]) { nodes { childId amount label } } } } }"
    )


def test_the_tables_of_every_form_and_the_mix_have_none_of_the_many_parents() -> None:
    assert not set(nf.WIDE) & {c.kind for c in nf.cells()}


def test_both_products_are_told_of_the_parents_and_their_children() -> None:
    perf = yaml.safe_load((cc.PERF / "config.yaml").read_text())
    config = copy.deepcopy(cv.provisa_tlc_config(perf))
    ni.declare_provisa(config)
    tables = {t["table"]: t for t in config["tables"]}
    assert [c["name"] for c in tables["bench_children"]["columns"]] == [
        "child_id",
        "of_parent",
        "amount",
        "label",
    ]
    relationship = config["relationships"][-1]
    assert (relationship["source_column"], relationship["target_column"]) == (
        "parent_id",
        "of_parent",
    )
    metadata = json.loads(cc.HASURA_METADATA.read_text())
    ni.declare_hasura(metadata)
    parents = next(
        t for t in metadata["sources"][0]["tables"] if t["table"]["name"] == "bench_parents"
    )
    using = parents["array_relationships"][0]["using"]["manual_configuration"]
    assert using["column_mapping"] == {"parent_id": "of_parent"}


def test_a_row_is_counted_with_and_without_a_space_before_the_colon() -> None:
    marker = nf.marker("provisa", nf.KINDS["zones_page"])
    for answer in (b'[{"tripId":1,"zone":"a"}]', b'[{"tripId" : 1, "zone" : "a"}]'):
        assert answer.count(marker) == 1


@pytest.mark.parametrize(
    "wrong", [{"superuser": True}, {"relations_owned": 1}, {"member_of": 1}, {"may_change": True}]
)
def test_a_role_that_may_do_more_than_read_is_no_reader(wrong: dict[str, Any]) -> None:
    reads = {"superuser": False, "relations_owned": 0, "member_of": 0}
    reads |= {"may_select": True, "may_change": False}
    assert ni.only_reads(reads)
    assert not ni.only_reads(reads | wrong)
    assert not ni.only_reads(reads | {"may_select": False})


def test_a_statement_that_never_ended_is_read_from_the_line_it_began_with() -> None:
    entry = {"dbname": "bench", "application_name": "", "session_id": "a.1"}
    lines = [
        json.dumps(entry | {"message": "execute s1: SELECT $1", "detail": "Parameters: $1 = '7'"}),
        json.dumps(entry | {"message": "canceling statement due to user request"}),
    ]
    assert st.parsed(lines, "bench") == []
    assert st.parsed(lines, "bench", st._BEGAN) == [st.Statement("SELECT $1", ("7",), True)]  # noqa: SLF001


def test_a_percentile_among_the_timeouts_is_none() -> None:
    answers = [(n, float(n), 1, 1) for n in range(1, 7)]
    assert nb.with_timeouts({"timeouts": 0}, answers)["p95_ms"] == 6.0
    some = nb.with_timeouts({"timeouts": 4}, answers)
    assert some == {"p50_ms": 5.0, "p95_ms": None, "p99_ms": None}
    assert nb.with_timeouts({"timeouts": 3}, [])["p50_ms"] is None


def test_the_largest_answers_are_read_by_fewer_clients() -> None:
    assert nb.clients_of(nf.Cell("parents_children", 200_000), (1, 16, 64)) == [1, 16]
    assert nb.clients_of(nf.Cell("parents_children", 2_000), (1, 16, 64)) == [1, 16, 64]


# ---- the tables of the rounds


def _step(product: str, p50: float | None, rps: float, form: str = "zone_trips_1", **more: Any):
    held = {"product": product, "form": form, "values_in": "variables", "clients": 1}
    held |= {"p50_ms": p50, "p95_ms": p50, "rps": rps, "limit_s": 30.0, "requests": 5}
    held |= {"timeouts": 0, "errors": 0, "error_samples": []}
    held |= {"cpu_ms_per_request": {"product": 0.1, "postgresql": 0.2}} | more
    # every answer took the step's p50: the rounds alone make the margin of error
    return {"took_ms": [] if p50 is None else [p50] * held["requests"]} | held


CORES = {
    "provisa": {
        "product": "provisa",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "configured",
        "setting": "PROVISA_WORKERS=4: one uvicorn worker process a CPU",
        "unit": "process",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
    "hasura": {
        "product": "hasura",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "automatic",
        "setting": "GHC RTS -N, built in (-N -I2)",
        "unit": "cpu",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
}
CORES_LINES = (
    "- Cores, Provisa: CPUs 2,3,18,19 (4); configured: PROVISA_WORKERS=4: one uvicorn worker "
    "process a CPU; 4 busy processes in the warm-up",
    "- Cores, Hasura v2 Community Edition: CPUs 2,3,18,19 (4); automatic: GHC RTS -N, built in "
    "(-N -I2); 4 busy cpus in the warm-up",
)


def _round(at: Path, steps: list[dict[str, Any]], gate: list[dict[str, Any]] | None = None) -> Path:
    at.mkdir()
    part = {"part": "lean", "steps": steps, "gate": gate or [], "cores": CORES}
    (at / "nested-lean.json").write_text(json.dumps(part))
    return at


def test_the_report_has_the_median_the_spread_and_each_timeout(tmp_path: Path) -> None:
    indexed = [
        _round(tmp_path / f"i{n}", [_step("provisa", p, 100 * n), _step("hasura", 3.0, 90)])
        for n, p in ((1, 1.0), (2, 2.0), (3, 4.0))
    ]
    late = _step("hasura", None, 0.0, requests=0, timeouts=2)
    gate = [{"form": "zone_trips_1", "draws": [], "failed": {"hasura": "no answer"}, "late": []}]
    without = [_round(tmp_path / "n1", [_step("provisa", 20.0, 50), late], gate)]
    said = nr.report({"indexed": indexed, "no index": without})
    assert "Rounds: indexed 3, no index 1. A request has 30 s. Provisa against Hasura." in said
    # ahead on the rate, but the latency's interval holds zero and reaches past 5%: undecided
    assert "| Hasura | indexed | 1 | 0 | 1 | 0 | 1 |" in said
    # one round without the index: undecided, however clear the difference
    assert "| Hasura | no index | 1 | 0 | 1 | 0 | 1 |" in said
    assert (
        "| zone_trips_1 | 1 | 2.00 (1.00 to 4.00) | 3.00 (3.00 to 3.00) | "
        "-1.00 [-2.00, +1.00] undecided | 200 (100 to 300) | 90.0 (90.0 to 90.0) | "
        "+110 [+10.0, +210] ahead | 20.0 (20.0 to 20.0) | no answer within limit | "
        "no answer within limit | 50.0 (50.0 to 50.0) | no answer within limit | "
        "no answer within limit |"
    ) in said
    assert "| indexed: Provisa less Hasura p50 ms [95%] |" in said
    assert "| no index | lean 1 | zone_trips_1 | 1 | Hasura | 0 | 2 | 0 |  |" in said
    assert "| no index | lean 1 | zone_trips_1 | Hasura |" in said


WIDEST = "parents_children_200000"


def _failed(product: str, said: str) -> dict[str, Any]:
    """The one step nested_bench.py writes of a product that failed a form at the gate."""
    head = {"setup": "lean", "product": product, "form": WIDEST, "kind": "parents_children"}
    return head | {"size": 200_000, "values_in": "variables", "clients": 1, "failed": said}


def _wide_round(at: Path, late: bool = True) -> Path:
    """One round as nested_bench.py writes it when Apollo gives no answer to the widest form
    within the limit at the gate: Apollo's one step says so, and is not timed."""
    lean = [_step(p, 1.0 if p == "provisa" else 2.0, 100) for p in ("provisa", "hasura", "apollo")]
    _round(at, lean)
    wide = [_step(p, 900.0, 1.0, WIDEST, clients=n) for p in ("provisa", "hasura") for n in (1, 16)]
    wide.append(_failed("apollo", "no answer in 30 s"))
    gate = [{"form": WIDEST, "draws": [], "failed": {"apollo": "no answer in 30 s"}}]
    gate[0]["late"] = ["apollo"] if late else []
    part = {"part": "wide", "steps": wide, "gate": gate, "cores": CORES}
    (at / "nested-wide.json").write_text(json.dumps(part))
    return at


def test_a_product_with_no_answer_within_the_limit_is_shown_for_that_case(tmp_path: Path) -> None:
    """REQ-2396 (amended 2026-12-16): a product that gives no answer within the time limit for a
    case is shown as "no answer within limit" for that case, at every client count the others
    played it at, never dropped from the comparison."""
    indexed = [_wide_round(tmp_path / f"i{n}") for n in range(3)]
    without = [_wide_round(tmp_path / f"n{n}") for n in range(3)]
    said = nr.report({"indexed": indexed, "no index": without})
    wide = said.split("## Some or all of")[1].split("##")[0]
    for clients in (1, 16):
        row = f"| {WIDEST} | {clients} | 900 (900 to 900) | 900 (900 to 900) | no answer within limit |"
        assert row in wide
    assert wide.count("no answer within limit") == 2 * 2 * 2 * 2
    assert f"| indexed | wide 1 | {WIDEST} | Apollo Server + Prisma |" in said


def test_a_product_that_failed_at_the_gate_for_another_reason_stops_the_report(
    tmp_path: Path,
) -> None:
    indexed = [_wide_round(tmp_path / f"i{n}", late=False) for n in range(3)]
    without = [_wide_round(tmp_path / f"n{n}") for n in range(3)]
    with pytest.raises(ValueError, match="apollo failed: no answer in 30 s"):
        nr.report({"indexed": indexed, "no index": without})


def test_no_answer_within_the_limit_is_level_or_behind_once_three_rounds_say_so(
    tmp_path: Path,
) -> None:
    def played(rounds: int, silent: str) -> nr.Played:
        parts = []
        for _ in range(rounds):
            steps = [_step(p, 900.0, 1.0, WIDEST) for p in ("provisa", "apollo") if p != silent]
            steps.append(_failed(silent, "no answer in 30 s"))
            gate = [{"form": WIDEST, "draws": [], "failed": {silent: "late"}, "late": [silent]}]
            parts.append({"steps": steps, "gate": gate})
        (held,) = nr.cases(parts).values()
        return held

    assert played(3, "apollo").standing("apollo") == nr.LEVEL
    assert played(3, "provisa").standing("apollo") == nr.BEHIND
    assert played(2, "apollo").standing("apollo") == "undecided"


def test_the_report_is_of_the_products_the_rounds_played(tmp_path: Path) -> None:
    def three(at: str, provisa: float) -> Path:
        steps = [_step("provisa", provisa, 100), _step("hasura", 2.0, 90)]
        return _round(tmp_path / at, [*steps, _step("postgraphile", 3.0, 120)])

    indexed = [three(f"i{n}", 1.0) for n in range(3)]
    said = nr.report({"indexed": indexed, "no index": [three(f"n{n}", 9.0) for n in range(3)]})
    assert "Provisa against Hasura and PostGraphile." in said
    assert (
        "| indexed: Provisa p50 ms | indexed: Hasura p50 ms | indexed: PostGraphile p50 ms |"
        " indexed: Provisa less Hasura p50 ms [95%] | indexed: Provisa less PostGraphile p50 ms"
        " [95%] |"
    ) in said
    assert "| Hasura | indexed | 1 | 1 | 0 | 0 | 1 |" in said
    assert "| PostGraphile | indexed | 1 | 0 | 0 | 1 | 1 |" in said
    # behind PostGraphile on its requests a second alone with the index, behind both without
    assert (
        "| zone_trips_1 | 1 | PostGraphile |  | 1.00 (1.00 to 1.00) | 2.00 (2.00 to 2.00) | "
        "3.00 (3.00 to 3.00) | -1.00 [-1.00, -1.00] ahead | -2.00 [-2.00, -2.00] ahead |"
    ) in said
    assert (
        "| zone_trips_1 | 1 | Hasura, PostGraphile |  | 9.00 (9.00 to 9.00) | 2.00 (2.00 to 2.00) "
        "| 3.00 (3.00 to 3.00) | +7.00 [+7.00, +7.00] behind | +6.00 [+6.00, +6.00] behind |"
    ) in said


def test_a_case_of_one_product_alone_is_an_error(tmp_path: Path) -> None:
    part = {"steps": [_step("provisa", 1.0, 1.0)]}
    with pytest.raises(ValueError, match="alone"):
        nr.cases([part])
    both = {"steps": [_step("provisa", 1.0, 1.0), _step("hasura", 1.0, 1.0)]}
    missing = {"steps": [_step("postgraphile", 1.0, 1.0, form="zone_trips_100")]}
    with pytest.raises(ValueError, match="alone"):
        nr.cases([both, missing])


def _three(product: str, p50: float | None, rps: float) -> list[dict[str, Any]]:
    late = {"requests": 0, "timeouts": 2} if p50 is None else {}
    return [_step(product, p50, rps, **late) for _ in range(3)]


def test_level_is_neither_figure_behind_by_its_verdict() -> None:
    def standing(p: tuple[float | None, float], h: tuple[float | None, float]) -> str:
        return nr.Played(
            {"provisa": _three("provisa", *p), "hasura": _three("hasura", *h)}
        ).standing("hasura")

    # equal rates over three rounds are a tie, so level; a request that never ends is behind
    assert standing((1.0, 10), (2.0, 10)) == nr.LEVEL
    assert standing((5.0, 1), (None, 0)) == nr.LEVEL
    assert standing((1.0, 9), (2.0, 10)) == nr.BEHIND
    assert standing((None, 0), (5.0, 1)) == nr.BEHIND
    # ahead on the median of both figures, but one round only: not counted as level
    once = {"provisa": [_step("provisa", 1.0, 20)], "hasura": [_step("hasura", 2.0, 10)]}
    assert nr.Played(once).standing("hasura") == "undecided"
    assert not nr.Played(once).ahead("hasura")


def test_a_plan_says_how_often_a_table_is_read_whole() -> None:
    plan = (
        "Nested Loop  (actual time=1..2 rows=9 loops=1)\n"
        "  ->  Seq Scan on taxi_trips t  (cost=0..1 rows=1) (actual time=0.1..9 rows=3 loops=265)\n"
        "  ->  Parallel Seq Scan on taxi_trips u  (cost=0..1) (actual time=1..9 rows=3 loops=3)\n"
        "Execution Time: 1234.50 ms"
    )
    assert nr.plan_said(plan) == ("1,234.50 ms", "taxi_trips x268")
    given_up = "Not finished in 30 s: the plan alone\nSeq Scan on bench_children  (cost=0..1)"
    assert nr.plan_said(given_up) == ("Not finished in 30 s: the plan alone", "bench_children")


def test_only_the_statements_that_read_a_table_have_their_plan_shown() -> None:
    row = {
        "sql": [
            "BEGIN",
            "SELECT 1",
            "SELECT * FROM taxi_trips",
            "COMMIT",
            "SELECT pg_cancel_backend(7)",
        ],
        "parameters": [[], [], ["5"], [], []],
        "plans": ["Result", "Seq Scan on taxi_trips", "Result"],
    }
    assert nr.read_plans(row) == [("SELECT * FROM taxi_trips", ["5"], "Seq Scan on taxi_trips")]


def test_the_cases_that_were_slower_are_found_by_their_rate() -> None:
    before = {"steps": [_step("provisa", 1.0, 100), _step("provisa", 1.0, 100, "mix")]}
    after = {"steps": [_step("provisa", 1.0, 89), _step("provisa", 1.0, 95, "mix")]}
    assert nr.slower_then(before, after) == {("zone_trips_1", "variables", 1): (100, 89)}


def test_every_table_of_the_rounds_states_each_products_cores(tmp_path: Path) -> None:
    """REQ-2396 (amended 2026-12-15): the cores line under every table of the rounds."""
    indexed = [_round(tmp_path / "i1", [_step("provisa", 1.0, 100), _step("hasura", 3.0, 90)])]
    without = [_round(tmp_path / "n1", [_step("provisa", 2.0, 50), _step("hasura", 4.0, 40)])]
    said = nr.report({"indexed": indexed, "no index": without})
    tables = said.count("\n|---")
    assert tables >= 5
    for line in CORES_LINES:
        assert said.count(line) == tables


def test_a_round_without_its_cores_stops_the_report(tmp_path: Path) -> None:
    held = _round(tmp_path / "i1", [_step("provisa", 1.0, 100), _step("hasura", 3.0, 90)])
    part = json.loads((held / "nested-lean.json").read_text())
    del part["cores"]
    (held / "nested-lean.json").write_text(json.dumps(part))
    other = _round(tmp_path / "n1", [_step("provisa", 2.0, 50), _step("hasura", 4.0, 40)])
    with pytest.raises(KeyError, match="cores"):
        nr.report({"indexed": [held], "no index": [other]})


def test_a_plan_gives_the_shared_buffers_of_its_run_not_of_its_planning() -> None:
    plan = (
        "Aggregate  (cost=1..2 rows=1 width=32) (actual time=0.1..0.2 rows=1 loops=1)\n"
        "  Buffers: shared hit=120 read=7\n"
        "  ->  Index Scan using t_pkey on taxi_trips  (actual time=0.1..0.1 rows=3 loops=1)\n"
        "        Buffers: shared hit=100 read=7\n"
        "Planning:\n"
        "  Buffers: shared hit=178\n"
        "Planning Time: 0.611 ms\n"
        "Execution Time: 0.250 ms"
    )
    assert nr.plan_buffers(plan) == (120, 7)
    assert nr.plan_buffers(
        "Result  (actual time=0..0 rows=1 loops=1)\nExecution Time: 0.01 ms"
    ) == (
        0,
        0,
    )


def _plans_round(at: Path, rows: list[dict[str, Any]]) -> None:
    part = {"part": "plans", "rows": rows, "cores": CORES}
    (at / "nested-plans.json").write_text(json.dumps(part))


def _planned(product: str, form: str, times: list[tuple[float, int, int]]) -> dict[str, Any]:
    plans = [
        f"Aggregate  (actual time=0..1 rows=1 loops=1)\n  Buffers: shared hit={hit} read={read}\n"
        f"Planning:\n  Buffers: shared hit=9\nExecution Time: {ms} ms"
        for ms, hit, read in times
    ]
    sql = [f"SELECT {n} FROM taxi_trips" for n in range(len(times))]
    return {"product": product, "form": form, "values": {}, "timed_out": False, "sql": sql} | {
        "parameters": [[] for _ in times],
        "plans": plans,
    }


def test_postgresql_s_cpu_and_buffers_a_request_are_set_side_by_side(tmp_path: Path) -> None:
    """two_lists_100 and three_levels_100: each product's PostgreSQL CPU a request over the
    rounds beside the statements it sent, their time of one run and their shared buffers."""
    form = "two_lists_100"
    indexed = []
    for n, pg in enumerate((0.5, 0.6, 0.7), 1):
        provisa = _step(
            "provisa", 1.0, 100, form, cpu_ms_per_request={"product": 1, "postgresql": pg}
        )
        hasura = _step(
            "hasura", 2.0, 50, form, cpu_ms_per_request={"product": 1, "postgresql": 0.4}
        )
        indexed.append(_round(tmp_path / f"i{n}", [provisa, hasura]))
    _plans_round(
        indexed[0],
        [
            _planned("provisa", form, [(0.25, 120, 7)]),
            _planned("hasura", form, [(0.5, 40, 0), (0.25, 10, 1)]),
        ],
    )
    without = [_round(tmp_path / "n1", [_step("provisa", 2.0, 50), _step("hasura", 4.0, 40)])]
    said = nr.report({"indexed": indexed, "no index": without})
    table = said.split("## PostgreSQL a request, side by side")[1].split("\n## ")[0]
    assert (
        "| indexed | two_lists_100 | 1 | Provisa | 0.60 (0.50 to 0.70) | 1 | 0.25 | 120 | 7 |"
        in (table)
    )
    assert "| indexed | two_lists_100 | 1 | Hasura | 0.40 (0.40 to 0.40) | 2 | 0.75 | 50 | 1 |" in (
        table
    )
    assert "zone_trips_1 |" not in table
    for line in CORES_LINES:
        assert line in table


def test_a_round_kept_compressed_is_read_like_one_kept_plain(tmp_path: Path) -> None:
    import lzma

    plain, kept = tmp_path / "plain", tmp_path / "kept"
    plain.mkdir()
    kept.mkdir()
    part = {"rows": [{"form": "two_lists_100"}]}
    (plain / "nested-lean.json").write_text(json.dumps(part))
    (kept / "nested-lean.json.xz").write_bytes(lzma.compress(json.dumps(part).encode()))
    assert nr.read([plain, kept], "lean") == [part | {"run": "lean 1"}, part | {"run": "lean 2"}]


def _more_rounds(
    tmp_path: Path, *products: str, stage: str = "nested-index-more"
) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(tmp_path / "out")}
    asked = ["--ref", "366348cffa", "--stages", stage]
    asked += [a for p in products for a in ("--product", p)]
    command = ["bash", str(BENCH / "timing.sh"), *asked]
    return subprocess.run(command, capture_output=True, text=True, env=env, check=False)


def test_the_more_rounds_of_2026_12_14_play_its_bench_with_its_windows(tmp_path: Path) -> None:
    """``timing.sh --stages nested-index-more``: on one VM, the rounds the run of 2026-12-14 did
    not fit (two more of the table by CPUs, more without the child keys' indexes), with the window
    of its rounds 2 and 3 (1.5 s, warm-up 1 s). The bench it plays (366348cffa) takes no
    --product, so none reaches a step."""
    home = tmp_path / "home"
    home.mkdir()
    assert _more_rounds(tmp_path, "hasura").returncode == 0
    (home / "step.sh").write_text('step() { echo "$* |$PRODUCTS" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(tmp_path / "out" / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = [s.split(" |") for s in (home / "steps").read_text().splitlines()]
    names = [s[0].split()[0] for s in steps]
    assert names[:5] == ["setup", "smoke-nested-scaling", "scaling-2", "no-index-2", "scaling-3"]
    assert names[5:] in ([], ["no-index-3"])  # the third without the index while time is left
    for step, products in steps[2:]:
        assert products == ""
        # after the stage's own 2.5 s, so it wins
        assert step.index("--window-s 2.5") < step.index("--window-s 1.5 --warm-s 1")
        assert "--limit-s 30" in step and "--mix-warm-s 5" in step
    timed = dict((s[0].split()[0], s[0]) for s in steps)
    for name in ("scaling-2", "scaling-3"):
        assert (
            "--parts scaling --postgresql-cores 7 --product-cores 4 --harness-cores 4"
            in timed[name]
        )
        assert "--no-child-index" not in timed[name]
    no_index = timed["no-index-2"]
    assert "--parts lean --gate-draws 1" in no_index
    assert "--no-child-index --mix-window-s 35" in no_index


def test_the_third_round_of_the_table_by_cpus_is_a_stage_of_its_own(tmp_path: Path) -> None:
    """``timing.sh --stages nested-index-cpus``: the third round of the table by CPUs, whole, on a
    VM of its own, as nested-index-more plays it."""
    home = tmp_path / "home"
    home.mkdir()
    assert _more_rounds(tmp_path, "hasura", stage="nested-index-cpus").returncode == 0
    (home / "step.sh").write_text('step() { echo "$* |$PRODUCTS" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(tmp_path / "out" / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = [s.split(" |") for s in (home / "steps").read_text().splitlines()]
    assert [s[0].split()[0] for s in steps] == ["setup", "scaling-3"]
    step, products = steps[1]
    assert products == ""
    assert "--parts scaling --postgresql-cores 7 --product-cores 4 --harness-cores 4" in step
    assert step.index("--window-s 2.5") < step.index("--window-s 1.5 --warm-s 1")


@pytest.mark.parametrize("stage", ["nested-index-more", "nested-index-cpus"])
def test_the_more_rounds_are_of_hasura_alone(tmp_path: Path, stage: str) -> None:
    assert _more_rounds(tmp_path, stage=stage).returncode == 2
    refused = _more_rounds(tmp_path, "postgraphile", stage=stage)
    assert refused.returncode == 2 and "of Hasura alone" in refused.stdout
