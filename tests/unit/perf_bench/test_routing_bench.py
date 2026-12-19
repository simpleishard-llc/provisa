# Copyright (c) 2026 Kenneth Stott
# Canary: 48b888a3-d584-40fd-8206-9ef0b64c2125
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The routing bench's pieces that need no stack: the three query groups and the sources they read,
each arm's text of a query, the Trino catalogs, the answer check across arms, the route explained
and observed, the steps' figures, the added time on each path and the chart-ready JSON."""

# Requirements: REQ-2396

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import engine_bench as eb  # noqa: E402
import routing_bench as rb  # noqa: E402
import tpch_queries as tq  # noqa: E402

from tests.unit.perf_bench.test_engine_bench import SCHEMA, _cores, _ports  # noqa: E402


# ---- the queries


def test_three_groups_each_with_queries() -> None:
    assert {q.group for q in rb.QUERIES.values()} == set(rb.GROUPS)
    for group in rb.GROUPS:
        assert len(rb.group_queries(group)) >= 4


def test_single_source_queries_read_one_database_each_of_the_two() -> None:
    sources = {rb.single_source(q) for q in rb.group_queries(rb.SINGLE)}
    assert sources == set(tq.SOURCES)


def test_cross_source_queries_join_both_databases() -> None:
    for q in rb.group_queries(rb.CROSS):
        assert rb.QUERIES[q].sources == set(tq.SOURCES), q
        with pytest.raises(ValueError, match="not one source"):
            rb.single_source(q)


def test_hot_queries_read_a_supply_fact_enriched_only_by_hot_sales_dimensions() -> None:
    """With nation and region inlined, every hot-table query reads supply alone: the route that
    can change from the engine to direct."""
    for q in rb.group_queries(rb.HOT):
        query = rb.QUERIES[q]
        assert query.sources == set(tq.SOURCES), q
        sales = {t for t in query.tables if tq.PLACEMENT[t] == tq.SALES}
        assert sales and sales <= set(rb.HOT_TABLES), q
        assert {t for t in query.tables if tq.PLACEMENT[t] == tq.SUPPLY}, q


def test_every_query_runs_on_tpch_tables_in_postgresql_form() -> None:
    con = duckdb.connect()
    for table, columns in SCHEMA.items():
        con.execute(eb.pg_ddl(table, columns).replace("numeric", "DECIMAL"))
    for q in rb.QUERIES:
        con.execute(rb.source_text(q)).fetchall()


def test_each_arm_writes_the_tables_its_own_way() -> None:
    assert rb.provisa_text("S1").endswith("from tpch.orders where o_orderkey = 1")
    assert rb.source_text("S1").endswith("from orders where o_orderkey = 1")
    trino = rb.trino_text("X1", {tq.SALES: "tpch_sales", tq.SUPPLY: "tpch_supply"})
    assert '"tpch_sales".public.orders' in trino
    assert '"tpch_supply".public.lineitem' in trino
    for q in rb.QUERIES:
        assert "{s}" not in rb.trino_text(q, {tq.SALES: "a", tq.SUPPLY: "b"})
        sqlglot.parse_one(rb.trino_text(q, {tq.SALES: "a", tq.SUPPLY: "b"}), read="trino")


def test_each_source_has_the_one_catalog_holding_its_tables() -> None:
    held = {
        "tpch_sales": ["customer", "orders", "nation", "region"],
        "tpch_supply": ["lineitem", "part", "partsupp", "supplier"],
        "bench_postgresql": ["registered_tables"],
    }
    assert rb.catalogs_of(held) == {tq.SALES: "tpch_sales", tq.SUPPLY: "tpch_supply"}


def test_a_source_with_no_catalog_or_two_is_refused() -> None:
    with pytest.raises(ValueError, match="source sales: 0 Trino catalogs"):
        rb.catalogs_of({"s": ["lineitem", "part", "partsupp", "supplier"]})
    with pytest.raises(ValueError, match="source sales: 2 Trino catalogs"):
        rb.catalogs_of(
            {
                "a": ["customer", "orders", "nation", "region"],
                "b": ["customer", "orders", "nation", "region"],
                "c": ["lineitem", "part", "partsupp", "supplier"],
            }
        )


# ---- the answers


def test_trino_decimals_as_text_answer_the_same_as_postgresql_decimals() -> None:
    answers = {
        "source": [(1, Decimal("172799.49"), "O", __import__("datetime").date(1996, 1, 2))],
        "trino": [[1, "172799.49", "O", "1996-01-02"]],
        "provisa": [(1, Decimal("172799.49"), "O  ", "1996-01-02")],
    }
    assert rb.answer_check(answers, "source") == {"source": None, "trino": None, "provisa": None}


def test_a_different_answer_or_an_error_is_named() -> None:
    check = rb.answer_check(
        {"trino": [[1, "2.00"]], "provisa": [(1, Decimal("3.00"))], "x": {"error": "boom"}},
        "trino",
    )
    assert check["trino"] is None
    assert "wanted" in check["provisa"]
    assert check["x"] == "error: boom"


def test_no_arm_is_timed_when_the_reference_answered_no_rows() -> None:
    check = rb.answer_check({"source": [], "provisa": []}, "source")
    assert check == {
        "source": "reference source answered no rows",
        "provisa": "reference source answered no rows",
    }


# ---- the routes


def _explain(route: str, optimizations: list[str] | None = None) -> dict[str, Any]:
    return {
        "language": "sql",
        "statements": [
            {
                "route": route,
                "route_reason": "why",
                "sources": ["tpch-supply"],
                "optimizations": optimizations or [],
                "stages": {"semantic": "", "governed": "", "optimized": "", "native": "SELECT 1"},
            }
        ],
    }


def test_the_route_explained_carries_its_reason_optimizations_and_native_statement() -> None:
    said = rb.explained(_explain("DIRECT", ["hot-table inline: nation"]))
    assert said == {
        "route": "DIRECT",
        "route_reason": "why",
        "sources": ["tpch-supply"],
        "optimizations": ["hot-table inline: nation"],
        "native": "SELECT 1",
    }


def test_the_route_observed_is_the_engine_when_trino_ran_a_statement() -> None:
    assert rb.observed_route(1, {"sales": 1, "supply": 1}) == rb.ROUTE_ENGINE
    assert rb.observed_route(0, {"sales": 0, "supply": 1}) == rb.ROUTE_DIRECT
    assert rb.observed_route(0, {"sales": 0, "supply": 0}) == "nothing ran"


def test_an_explained_route_the_run_did_not_take_is_a_problem() -> None:
    routes = {
        "S1/provisa": {"explained": {"route": "DIRECT"}, "observed": "DIRECT"},
        "H1/provisa_hot": {"explained": {"route": "DIRECT"}, "observed": "ENGINE"},
    }
    assert rb.route_problems(routes) == ["H1/provisa_hot: explained DIRECT, observed ENGINE"]


# ---- the steps


def test_arms_take_turns_to_go_first_by_round_and_query() -> None:
    arms = ("source", "trino", "provisa")
    assert rb.arm_order(arms, 0, 0) == ["source", "trino", "provisa"]
    assert rb.arm_order(arms, 1, 0) == ["trino", "provisa", "source"]
    assert rb.arm_order(arms, 0, 2) == ["provisa", "source", "trino"]
    firsts = {rb.arm_order(arms, r, 0)[0] for r in range(3)}
    assert firsts == set(arms)


def test_a_steps_figures_are_its_requests_p50_p95_and_rate() -> None:
    took = [float(i) for i in range(1, 101)]
    assert rb.step_figures(took, 20.0) == {
        "p50_ms": 50.0,
        "p95_ms": 95.0,
        "rps": 20.0,
        "requests": 100,
    }
    assert rb.step_figures([], 0.0)["p50_ms"] is None


def test_a_client_is_timed_for_the_window_and_at_least_its_least_requests() -> None:
    assert not rb.timed_over(9.0, 10.0, 50, 3)  # inside the window
    assert rb.timed_over(10.0, 10.0, 50, 3)  # past it, enough requests
    assert not rb.timed_over(30.0, 10.0, 2, 3)  # past it, a slow query timed too few times


def test_the_steps_rate_sums_each_clients_requests_over_its_own_timed_seconds() -> None:
    parts = [
        {"took_ms": [1.0] * 10, "timed_s": 5.0},
        {"took_ms": [1.0] * 3, "timed_s": 6.0},
        {"took_ms": [], "timed_s": 0.0},
    ]
    assert rb.step_rate(parts) == pytest.approx(2.0 + 0.5)


def _step(query: str, arm: str, clients: int, round_: int, base: float) -> dict[str, Any]:
    took = sorted(base + 0.01 * i for i in range(200))
    return {
        "query": query,
        "arm": arm,
        "clients": clients,
        "round": round_,
        "took_ms": took,
        "errors": 0,
        "warm": 10,
        # sent straight to supply, sales runs nothing; through Trino, both sources run statements
        "source_calls": {tq.SALES: 0 if arm == rb.PROVISA_HOT else 3, tq.SUPPLY: 210},
        "cpu_s": {"engine": 0.0 if arm == rb.PROVISA_HOT else 2.1, "provisa": 0.42},
        **rb.step_figures(took, 40.0),
    }


def _result() -> dict[str, Any]:
    base = {
        rb.SOURCE: 1.0,
        rb.TRINO: 60.0,
        rb.PROVISA: 1.5,
        rb.PROVISA_HOT: 2.0,
        rb.SOURCE_HOT: 1.2,
    }
    steps = []
    for q, query in rb.QUERIES.items():
        arms = [*rb.ARMS_OFF[query.group], *rb.ARMS_ON.get(query.group, ())]
        for arm in arms:
            b = base[arm]
            if query.group != rb.SINGLE and arm == rb.PROVISA:
                b = 65.0  # federated: Trino's time and Provisa's on top
            for clients in (1, 8):
                for r in range(3):
                    steps.append(_step(q, arm, clients, r, b + 0.1 * r))
    routes = {}
    for q, query in rb.QUERIES.items():
        routes[f"{q}/provisa"] = {
            "explained": {"route": "DIRECT" if query.group == rb.SINGLE else "ENGINE"},
            "observed": "DIRECT" if query.group == rb.SINGLE else "ENGINE",
        }
        if query.group == rb.HOT:
            routes[f"{q}/provisa_hot"] = {
                "explained": {"route": "DIRECT"},
                "observed": "DIRECT",
            }
    return {
        "settings": {"scale": 1, "clients": [1, 8], "rounds": 3},
        "steps": steps,
        "routes": routes,
    }


def test_a_cell_is_the_median_of_its_rounds() -> None:
    c = rb.cell(_result(), "S1", rb.SOURCE, 1)
    assert c is not None
    assert c["rounds"] == 3
    assert c["p50_ms"] == pytest.approx(2.09)  # the middle round's p50: 1.1 + 0.99
    assert rb.cell(_result(), "S1", rb.PROVISA_HOT, 1) is None


def test_provisas_added_time_on_the_direct_path_is_provisa_less_the_source() -> None:
    a = rb.added(_result(), "S1", rb.PROVISA, rb.SOURCE, 1)
    assert a is not None
    assert a["p50_ms"] == pytest.approx(0.5, abs=1e-9)
    assert a["verdict"] == "behind"
    assert a["share"] == pytest.approx(0.5 / a["mine_p50_ms"])


def test_the_added_summary_reports_every_path_at_each_client_count() -> None:
    summary = rb.added_summary(_result())
    names = {(a["name"], a["clients"]) for a in summary}
    assert names == {(name, n) for name, *_ in rb.ADDED for n in (1, 8)}
    single = next(a for a in summary if a["mine"] == rb.PROVISA and a["group"] == rb.SINGLE)
    assert single["median_p50_ms"] == pytest.approx(0.5)
    federated = next(a for a in summary if a["group"] == rb.CROSS)
    assert federated["median_p50_ms"] == pytest.approx(5.0)
    hot_saving = next(a for a in summary if a["other"] == rb.PROVISA and a["group"] == rb.HOT)
    assert hot_saving["median_p50_ms"] == pytest.approx(-63.0)


def test_the_chart_holds_each_query_on_each_arm_with_its_group_and_route() -> None:
    doc = rb.chart(_result())
    by_query = {q["query"]: q for q in doc["queries"]}
    assert set(by_query) == set(rb.QUERIES)
    assert set(by_query["S1"]["arms"]) == {rb.SOURCE, rb.TRINO, rb.PROVISA}
    assert set(by_query["S1"]["arms"][rb.SOURCE]) == {"1", "8"}
    assert by_query["S1"]["group"] == rb.SINGLE
    assert by_query["H1"]["route"] == {rb.PROVISA: "ENGINE", rb.PROVISA_HOT: "DIRECT"}
    assert {a["name"] for a in doc["added"]} == {name for name, *_ in rb.ADDED}


def test_the_tables_show_each_group_and_each_added_time() -> None:
    text = "\n".join(rb.tables(_result()))
    for group in rb.GROUPS:
        assert f"### {group}" in text
    for name, *_ in rb.ADDED:
        assert name in text
    assert "provisa: ENGINE, provisa_hot: DIRECT" in text


@pytest.mark.parametrize("name", ["routing-sf1.json", "routing-sf1.json.xz"])
def test_the_tables_command_reads_a_run_or_the_xz_a_results_page_keeps(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import lzma

    text = json.dumps(_result())
    path = tmp_path / name
    if name.endswith(".xz"):
        path.write_bytes(lzma.compress(text.encode()))
    else:
        path.write_text(text)
    monkeypatch.setattr(sys, "argv", ["routing_bench.py", "tables", str(path)])
    assert rb.main() == 0
    assert capsys.readouterr().out.strip() == "\n".join(rb.tables(_result()))


# ---- the servers and the stack


def _base_config() -> dict[str, Any]:
    perf = yaml.safe_load((BENCH.parent / "config.yaml").read_text())
    return eb.provisa_config(perf, "trino", SCHEMA, 300.0)


def test_the_two_servers_differ_only_in_the_hot_flag_of_nation_and_region() -> None:
    off = rb.server_config(_base_config(), False)
    on = rb.server_config(_base_config(), True)
    assert off["cache"] == on["cache"] == {"enabled": True}
    hot_on = {t["table"]: t.get("hot") for t in on["tables"]}
    hot_off = {t["table"]: t.get("hot") for t in off["tables"]}
    assert {t for t, h in hot_on.items() if h} == set(rb.HOT_TABLES)
    assert {t for t, h in hot_off.items() if h is False} == set(rb.HOT_TABLES)
    for t in (*rb.HOT_TABLES,):
        hot_off[t] = hot_on[t]
    assert hot_on == hot_off
    off_rest = {k: v for k, v in off.items() if k != "tables"}
    on_rest = {k: v for k, v in on.items() if k != "tables"}
    assert off_rest == on_rest
    assert all(t["replicate"] == -1 for t in on["tables"])
    assert on["federation_engine"] == "trino"


def test_the_routing_stack_runs_trino_as_its_only_engine(tmp_path: Path) -> None:
    stack = rb._stack_class().__new__(rb._stack_class())
    stack.ports = _ports()
    stack.plan = eb.engine_plan(_cores(16), 3, 3, 5, 2, 2)
    stack.etc = tmp_path
    stack.engine_mem = 32 << 30

    class Args:
        source_mem = "16g"

    stack.args = Args()
    services = stack.services()["services"]
    assert "engine-pg" not in services
    assert {"trino", "zaychik", tq.SALES, tq.SUPPLY} <= set(services)
    assert "engine-pg" not in stack.PLACED


def test_the_statements_each_source_ran_are_summed_over_provisas_steps() -> None:
    rows = {(r["query"], r["arm"]): r for r in rb.source_statements(_result())}
    assert set(rows) == {
        (q, arm)
        for q, query in rb.QUERIES.items()
        for arm in (*rb.ARMS_OFF[query.group], *rb.ARMS_ON.get(query.group, ()))
        if arm in (rb.PROVISA, rb.PROVISA_HOT)
    }
    hot = rows[("H1", rb.PROVISA_HOT)]
    assert hot == {
        "query": "H1",
        "arm": rb.PROVISA_HOT,
        "requests": 6 * 210,
        tq.SALES: 0,
        tq.SUPPLY: 6 * 210,
        "provisa_cpu_ms": pytest.approx(2.0),
        "engine_cpu_ms": 0.0,
    }
    assert rows[("H1", rb.PROVISA)][tq.SALES] == 6 * 3
    assert rows[("H1", rb.PROVISA)]["engine_cpu_ms"] == pytest.approx(10.0)


def test_the_cpu_a_step_used_leaves_out_the_clients() -> None:
    before = {"engine": 1.0, "provisa": 2.0, "sales": 0.5, "supply": 0.25, "client": 9.0}
    after = {"engine": 1.5, "provisa": 2.75, "sales": 0.5, "supply": 1.0, "client": 9.5}
    assert rb.cpu_used(before, after) == {
        "engine": 0.5,
        "provisa": 0.75,
        "sales": 0.0,
        "supply": 0.75,
    }
    assert "### Statements the sources ran and the CPU" in "\n".join(rb.tables(_result()))
