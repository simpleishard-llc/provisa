# Copyright (c) 2026 Kenneth Stott
# Canary: 83861a7e-daa7-497b-948f-dab25ab7e395
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The mixed-workload bench's pieces that need no stack (REQ-2396 claim 3): each product's spelling
of the small reads and the analytic load, where each product finds the tables, the answer check,
the order of groups and arms, the steps' figures, the load's figures in a window, the CPU a request
with and without the load, and the report's tables."""

# Requirements: REQ-2396

from __future__ import annotations

import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import mixed_analytic as ma  # noqa: E402
import tpch_queries as tq  # noqa: E402

# --------------------------------------------------------------------------------------------
# The reads, the load and each product's spelling of them
# --------------------------------------------------------------------------------------------


def test_small_reads_one_source_and_two() -> None:
    assert ma.sources_of(ma.READS["S1"]) == {tq.SALES}
    assert ma.sources_of(ma.READS["X1"]) == {tq.SALES, tq.SUPPLY}


def test_load_queries_cross_sources() -> None:
    assert ma.LOAD_QUERIES
    for n in ma.LOAD_QUERIES:
        assert tq.crosses_sources(n), n


def test_every_group_has_arms_and_every_product_is_timed() -> None:
    groups = {a.group for a in ma.ARMS}
    assert groups == set(ma.GROUPS)
    names = {a.name for a in ma.ARMS}
    assert {"provisa_direct", "provisa_federated", "trino", "pg_fdw"} <= names
    # Provisa's direct path reads one source, its federated path two
    by = {(a.name, a.read) for a in ma.ARMS}
    assert ("provisa_direct", "S1") in by
    assert ("provisa_federated", "X1") in by
    assert ("trino", "S1") in by and ("trino", "X1") in by
    assert ("pg_fdw", "S1") in by and ("pg_fdw", "X1") in by


def test_each_products_spelling() -> None:
    sql = "select o_orderkey from {s}orders, {s}lineitem where o_orderkey = l_orderkey"
    assert ma.provisa_text(sql) == (
        "select o_orderkey from tpch.orders, tpch.lineitem where o_orderkey = l_orderkey"
    )
    assert ma.source_text("select 1 from {s}orders") == "select 1 from orders"
    catalogs = {tq.SALES: "pg_sales", tq.SUPPLY: "pg_supply"}
    assert ma.trino_text(sql, catalogs) == (
        'select o_orderkey from "pg_sales".public.orders, "pg_supply".public.lineitem '
        "where o_orderkey = l_orderkey"
    )
    schemas = {"orders": "src_sales", "lineitem": "src_supply"}
    assert ma.fdw_text(sql, schemas) == (
        'select o_orderkey from "src_sales".orders, "src_supply".lineitem '
        "where o_orderkey = l_orderkey"
    )


def test_load_text_fills_the_fraction() -> None:
    text = ma.load_text(11, lambda _t: "", 0.1)
    assert "{fraction}" not in text and "{s}" not in text


def test_statement_per_arm() -> None:
    names = {
        "catalogs": {tq.SALES: "a", tq.SUPPLY: "b"},
        "fdw": {t: "f" for t in tq.PLACEMENT},
    }
    arms = {a.name: a for a in ma.ARMS}
    assert ma.statement(arms["provisa_direct"], names).startswith("select")
    assert "tpch.orders" in ma.statement(arms["provisa_direct"], names)
    assert '"a".public.orders' in ma.statement(arms["trino"], names)
    assert '"f".orders' in ma.statement(arms["pg_fdw"], names)
    assert " orders " in ma.statement(arms["source"], names) + " "


# --------------------------------------------------------------------------------------------
# Where each product finds the tables
# --------------------------------------------------------------------------------------------


def test_catalogs_of_picks_the_catalog_holding_each_source() -> None:
    held = {
        "system": [],
        "c1": ["customer", "orders", "nation", "region"],
        "c2": ["lineitem", "part", "partsupp", "supplier"],
    }
    assert ma.catalogs_of(held) == {tq.SALES: "c1", tq.SUPPLY: "c2"}


def test_catalogs_of_refuses_two_or_none() -> None:
    sales = ["customer", "orders", "nation", "region"]
    supply = ["lineitem", "part", "partsupp", "supplier"]
    with pytest.raises(ValueError, match="2 Trino catalogs"):
        ma.catalogs_of({"a": sales, "b": sales, "c": supply})
    with pytest.raises(ValueError, match="0 Trino catalogs"):
        ma.catalogs_of({"c": supply})


def test_fdw_schemas_takes_the_foreign_tables() -> None:
    relations = [
        {"schema": "s1", "name": t, "kind": "f"} for t, s in tq.PLACEMENT.items() if s == tq.SALES
    ] + [
        {"schema": "s2", "name": t, "kind": "f"} for t, s in tq.PLACEMENT.items() if s == tq.SUPPLY
    ]
    # a view over a foreign table is not the foreign table itself
    relations.append({"schema": "tpch", "name": "orders", "kind": "v"})
    schemas = ma.fdw_schemas(relations)
    assert schemas["orders"] == "s1" and schemas["lineitem"] == "s2"
    assert set(schemas) == set(tq.PLACEMENT)


def test_fdw_schemas_refuses_a_missing_or_doubled_table() -> None:
    relations = [{"schema": "s", "name": t, "kind": "f"} for t in tq.PLACEMENT if t != "orders"]
    with pytest.raises(ValueError, match="orders"):
        ma.fdw_schemas(relations)
    doubled = [{"schema": "s", "name": t, "kind": "f"} for t in tq.PLACEMENT]
    doubled.append({"schema": "t", "name": "orders", "kind": "f"})
    with pytest.raises(ValueError, match="orders"):
        ma.fdw_schemas(doubled)


# --------------------------------------------------------------------------------------------
# Answers and routes
# --------------------------------------------------------------------------------------------


def test_answers_compare_across_protocols() -> None:
    # Trino's HTTP protocol sends a decimal as a string and a date as text
    answers = {
        "source": [(7, Decimal("252004.18"), dt.date(1996, 1, 10), "O ")],
        "trino": [[7, "252004.18", "1996-01-10", "O"]],
        "pg_fdw": [(7, Decimal("252004.18"), dt.date(1996, 1, 10), "O")],
        "bad": [(8, Decimal("1"), dt.date(1996, 1, 10), "O")],
        "erred": {"error": "boom"},
    }
    check = ma.answer_check(answers, "source")
    assert check["source"] is None and check["trino"] is None and check["pg_fdw"] is None
    assert check["bad"] is not None
    assert check["erred"] == "error: boom"


def test_answer_check_refuses_an_empty_reference() -> None:
    check = ma.answer_check({"source": [], "trino": []}, "source")
    assert all(v is not None for v in check.values())


def test_route_problems_name_a_wrong_route() -> None:
    routes = {"provisa_direct": {"route": "DIRECT"}, "provisa_federated": {"route": "ENGINE"}}
    assert ma.route_problems(routes) == []
    wrong = {"provisa_direct": {"route": "ENGINE"}, "provisa_federated": {"route": "ENGINE"}}
    assert ma.route_problems(wrong) == ["provisa_direct: route ENGINE, DIRECT wanted"]


def test_explained_reads_one_statement() -> None:
    doc = {
        "statements": [
            {
                "route": "DIRECT",
                "route_reason": "single source",
                "sources": ["tpch-sales"],
                "optimizations": [],
                "stages": {"native": "SELECT 1"},
            }
        ]
    }
    assert ma.explained(doc)["route"] == "DIRECT"
    with pytest.raises(ValueError):
        ma.explained({"statements": []})


# --------------------------------------------------------------------------------------------
# Order and the steps
# --------------------------------------------------------------------------------------------


def test_group_order_rotates() -> None:
    orders = [ma.group_order(r) for r in range(len(ma.GROUPS))]
    assert {o[0] for o in orders} == set(ma.GROUPS)
    for o in orders:
        assert sorted(o) == sorted(ma.GROUPS)


def test_timed_over_needs_the_window_and_the_least() -> None:
    assert not ma.timed_over(5.0, 10.0, 10, 3)
    assert not ma.timed_over(11.0, 10.0, 2, 3)
    assert ma.timed_over(11.0, 10.0, 3, 3)


def test_step_figures_and_rate() -> None:
    parts = [{"took_ms": [1.0, 2.0], "timed_s": 1.0}, {"took_ms": [3.0], "timed_s": 0.5}]
    assert ma.step_rate(parts) == pytest.approx(4.0)
    f = ma.step_figures([1.0, 2.0, 3.0, 4.0], 4.0)
    assert f["p50_ms"] == 2.0 and f["p95_ms"] == 4.0 and f["requests"] == 4
    assert ma.step_figures([], 0.0)["p50_ms"] is None


# --------------------------------------------------------------------------------------------
# The load
# --------------------------------------------------------------------------------------------


def _sample(began: float, seconds: float, error: str | None = None) -> dict[str, Any]:
    return {"query": 3, "client": 0, "began": began, "seconds": seconds, "error": error}


def test_load_window_counts_queries_ended_inside() -> None:
    samples = [
        _sample(0.0, 5.0),  # ends at 5, before the window
        _sample(5.0, 6.0),  # ends at 11
        _sample(8.0, 6.0),  # ends at 14
        _sample(12.0, 2.0, "boom"),  # ends at 14, erred
        _sample(14.0, 9.0),  # ends at 23, after
    ]
    w = ma.load_window(samples, 10.0, 20.0)
    assert w["queries"] == 2
    assert w["errors"] == 1
    assert w["per_s"] == pytest.approx(0.2)
    assert w["median_s"] == pytest.approx(6.0)


def test_load_window_with_nothing_ended() -> None:
    w = ma.load_window([_sample(0.0, 100.0)], 10.0, 20.0)
    assert w == {"queries": 0, "errors": 0, "per_s": 0.0, "median_s": None}


# --------------------------------------------------------------------------------------------
# CPU
# --------------------------------------------------------------------------------------------


def test_settled_allows_an_idle_jvm_but_not_a_query() -> None:
    before = {"engine": 10.0, "provisa": 5.0, tq.SALES: 0.0}
    # Trino's JVM idles near 0.16 CPU (2026-12-18): settled
    assert ma.settled(before, {"engine": 10.32, "provisa": 5.0, tq.SALES: 3.0}, 2.0)
    # a load query keeps the engine busy: not settled
    assert not ma.settled(before, {"engine": 14.0, "provisa": 5.0, tq.SALES: 0.0}, 2.0)
    assert not ma.settled(before, {"engine": 10.0, "provisa": 6.2, tq.SALES: 0.0}, 2.0)


def test_cpu_ms_a_request() -> None:
    cpu = {"engine": 0.5, "provisa": 0.25, tq.SALES: 0.2, tq.SUPPLY: 0.05}
    assert ma.cpu_total(cpu) == pytest.approx(1.0)
    assert ma.cpu_ms_a_request(cpu, 1000) == pytest.approx(1.0)
    assert ma.cpu_ms_a_request(cpu, 0) is None


def test_added_parts_take_out_each_parts_baseline() -> None:
    # idle, Trino's JVM used 0.5 CPU s a second and Provisa none; a 2 s step sent 100 requests
    step = {"engine": 1.2, "provisa": 0.3}
    idle = {"engine": 5.0, "provisa": 0.0}
    got = ma.added_parts_ms(step, 2.0, idle, 10.0, 100)
    assert got == pytest.approx({"engine": 2.0, "provisa": 3.0})
    assert ma.added_cpu_ms(step, 2.0, idle, 10.0, 100) == pytest.approx(5.0)
    assert ma.added_parts_ms(step, 2.0, idle, 10.0, 0) is None


def test_added_cpu_takes_out_the_load_alone() -> None:
    # the load alone used 2 CPU s a second; a 10 s step used 25 s and sent 1,000 requests
    step = {"engine": 20.0, "provisa": 5.0}
    alone = {"engine": 50.0, "provisa": 10.0}
    got = ma.added_cpu_ms(step, 10.0, alone, 30.0, 1000)
    assert got == pytest.approx(5.0)
    assert ma.added_cpu_ms(step, 10.0, alone, 30.0, 0) is None


# --------------------------------------------------------------------------------------------
# Figures over rounds and the report
# --------------------------------------------------------------------------------------------


def _step(arm: str, read: str, clients: int, loaded: bool, round_: int, base: float) -> dict:
    took = [base + 0.01 * i for i in range(50)]
    group = next(a.group for a in ma.ARMS if a.name == arm and a.read == read)
    return {
        "arm": arm,
        "group": group,
        "read": read,
        "clients": clients,
        "loaded": loaded,
        "round": round_,
        "took_ms": took,
        "errors": 0,
        "first_error": None,
        "sent": 60,
        "wall_s": 3.0,
        "began_at": 100.0 * round_,
        "ended_at": 100.0 * round_ + 3.0,
        "cpu_s": {"engine": 0.01, "provisa": 0.02, tq.SALES: 0.03, tq.SUPPLY: 0.0},
        "harness_busy": 0.2,
        "load": {"queries": 1, "errors": 0, "per_s": 0.3, "median_s": 3.0} if loaded else None,
        "added_cpu_ms": 0.5 if loaded else 0.25,
        "added_parts_ms": {"engine": 0.1, "provisa": 0.15, tq.SALES: 0.0, tq.SUPPLY: 0.0},
        **ma.step_figures(took, 100.0),
    }


def _result() -> dict[str, Any]:
    steps = []
    for r in range(3):
        for a in ma.ARMS:
            steps.append(_step(a.name, a.read, 1, False, r, 1.0))
            steps.append(_step(a.name, a.read, 1, True, r, 5.0))
    return {
        "settings": {
            "scale": 1.0,
            "clients": [1],
            "rounds": 3,
            "warm_s": 1.0,
            "window_s": 2.0,
            "load_clients": 4,
            "load_queries": [tq.label(n) for n in ma.LOAD_QUERIES],
            "reads": {k: ma.source_text(v) for k, v in ma.READS.items()},
        },
        "facts": {"cpu_model": "test cpu", "plan": {"engine": [1, 2]}},
        "routes": {"provisa_direct": {"route": "DIRECT"}, "provisa_federated": {"route": "ENGINE"}},
        "gate": {"reads": {}, "load": {}},
        "load_alone": [
            {
                "group": g,
                "round": r,
                "wall_s": 30.0,
                "cpu_s": {"engine": 30.0},
                **{"queries": 9, "errors": 0, "per_s": 0.3, "median_s": 3.0},
            }
            for g in ma.GROUPS
            for r in range(3)
        ],
        "steps": steps,
    }


def test_cell_medians_over_rounds() -> None:
    c = ma.cell(_result(), "trino", "S1", 1, loaded=False)
    assert c is not None
    assert c["p50_ms"] == pytest.approx(1.24)
    assert c["rounds"] == 3
    assert c["cpu_ms"] == pytest.approx(1.0)  # 0.06 s over 60 requests
    assert ma.cell(_result(), "trino", "S1", 16, loaded=False) is None


def test_interference_is_loaded_less_quiet() -> None:
    m = ma.interference(_result(), "trino", "S1", 1)
    assert m is not None
    assert m.point == pytest.approx(4.0)
    assert m.verdict == "behind"


def test_quiet_cpu_is_over_idle() -> None:
    c = ma.cell(_result(), "trino", "S1", 1, loaded=False)
    assert c is not None
    assert c["added_cpu_ms"] == pytest.approx(0.25)
    assert c["parts_ms"]["engine"] == pytest.approx(0.1)
    row = next(
        line
        for line in ma.tables(_result())
        if line.startswith(f"| {ma.ARM_LABEL['trino']} | S1 | 1 | 1.24")
    )
    # the quiet CPU column is the CPU over idle, the loaded one over the load alone
    assert "| 0.25 | 0.50 |" in row


def test_tables_report_every_arm() -> None:
    lines = ma.tables(_result())
    text = "\n".join(lines)
    for a in ma.ARMS:
        assert ma.ARM_LABEL[a.name] in text
    assert "p95" in text
    assert "CPU" in text
    assert "analytic" in text.lower()
    assert ma.INTERNAL in text


def test_the_mixed_workload_is_a_stage_of_the_timed_run(tmp_path: Path) -> None:
    """``timing.sh --stages mixed --scale 1``: one VM whose job smokes the run at a tenth of scale
    1, then runs it at the scale asked for."""
    import os
    import subprocess

    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", "mixed", "--scale", "1"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    # a step's results are fetched from the directory named as the step
    assert [s.split()[0] for s in steps] == ["setup", "smoke-mixed", "mixed-sf1"]
    assert steps[1].startswith("smoke-mixed mixed smoke-mixed --scale 0.1 ")
    assert steps[2] == "mixed-sf1 mixed mixed-sf1 --scale 1"


def test_tables_read_a_kept_xz(tmp_path: Path) -> None:
    import json
    import lzma

    path = tmp_path / "r.json.xz"
    path.write_bytes(lzma.compress(json.dumps(_result()).encode()))
    assert ma.read_result(path)["settings"]["scale"] == 1.0
    plain = tmp_path / "r.json"
    plain.write_text(json.dumps(_result()))
    assert ma.read_result(plain) == ma.read_result(path)
