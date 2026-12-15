# Copyright (c) 2026 Kenneth Stott
# Canary: 368a5a93-6032-40a5-b780-2ca4754b1b72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The engine comparison's pieces that need no stack (REQ-2396, PostgreSQL as the engine against
Trino): the TPC-H queries and where their tables live, the answer check, the split of the machine,
each engine's settings, Provisa's config, the streams' order and the tables."""

# Requirements: REQ-2396

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml
from sqlglot import exp

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import engine_bench as eb  # noqa: E402
import tpch_queries as tq  # noqa: E402

# TPC-H's schema as DuckDB's dbgen types it.
D = "DECIMAL(15,2)"
SCHEMA: dict[str, list[tuple[str, str]]] = {
    "region": [("r_regionkey", "INTEGER"), ("r_name", "VARCHAR"), ("r_comment", "VARCHAR")],
    "nation": [
        ("n_nationkey", "INTEGER"),
        ("n_name", "VARCHAR"),
        ("n_regionkey", "INTEGER"),
        ("n_comment", "VARCHAR"),
    ],
    "customer": [
        ("c_custkey", "BIGINT"),
        ("c_name", "VARCHAR"),
        ("c_address", "VARCHAR"),
        ("c_nationkey", "INTEGER"),
        ("c_phone", "VARCHAR"),
        ("c_acctbal", D),
        ("c_mktsegment", "VARCHAR"),
        ("c_comment", "VARCHAR"),
    ],
    "orders": [
        ("o_orderkey", "BIGINT"),
        ("o_custkey", "BIGINT"),
        ("o_orderstatus", "VARCHAR"),
        ("o_totalprice", D),
        ("o_orderdate", "DATE"),
        ("o_orderpriority", "VARCHAR"),
        ("o_clerk", "VARCHAR"),
        ("o_shippriority", "INTEGER"),
        ("o_comment", "VARCHAR"),
    ],
    "lineitem": [
        ("l_orderkey", "BIGINT"),
        ("l_partkey", "BIGINT"),
        ("l_suppkey", "BIGINT"),
        ("l_linenumber", "BIGINT"),
        ("l_quantity", D),
        ("l_extendedprice", D),
        ("l_discount", D),
        ("l_tax", D),
        ("l_returnflag", "VARCHAR"),
        ("l_linestatus", "VARCHAR"),
        ("l_shipdate", "DATE"),
        ("l_commitdate", "DATE"),
        ("l_receiptdate", "DATE"),
        ("l_shipinstruct", "VARCHAR"),
        ("l_shipmode", "VARCHAR"),
        ("l_comment", "VARCHAR"),
    ],
    "part": [
        ("p_partkey", "BIGINT"),
        ("p_name", "VARCHAR"),
        ("p_mfgr", "VARCHAR"),
        ("p_brand", "VARCHAR"),
        ("p_type", "VARCHAR"),
        ("p_size", "INTEGER"),
        ("p_container", "VARCHAR"),
        ("p_retailprice", D),
        ("p_comment", "VARCHAR"),
    ],
    "partsupp": [
        ("ps_partkey", "BIGINT"),
        ("ps_suppkey", "BIGINT"),
        ("ps_availqty", "BIGINT"),
        ("ps_supplycost", D),
        ("ps_comment", "VARCHAR"),
    ],
    "supplier": [
        ("s_suppkey", "BIGINT"),
        ("s_name", "VARCHAR"),
        ("s_address", "VARCHAR"),
        ("s_nationkey", "INTEGER"),
        ("s_phone", "VARCHAR"),
        ("s_acctbal", D),
        ("s_comment", "VARCHAR"),
    ],
}


# ---- the queries


def test_twenty_two_queries_over_eight_tables_in_two_sources() -> None:
    assert sorted(tq.QUERIES) == list(range(1, 23))
    assert set(tq.PLACEMENT) == set(SCHEMA)
    assert set(tq.PLACEMENT.values()) == {tq.POSTGRESQL, tq.CLICKHOUSE}
    used = set().union(*(tq.tables_of(n) for n in tq.QUERIES))
    assert used == set(SCHEMA)


def test_most_queries_join_across_the_two_sources() -> None:
    crossing = {n for n in tq.QUERIES if tq.crosses_sources(n)}
    assert crossing == {2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 18, 20, 21}


@pytest.mark.parametrize("number", sorted(tq.QUERIES))
def test_every_table_a_query_reads_is_in_the_bench_domain(number: int) -> None:
    """Parsed as PostgreSQL, every table the query reads is ``tpch.<table>``: none is left
    unqualified, where Provisa would not find it."""
    tree = sqlglot.parse_one(tq.text(number, eb.DOMAIN, 1), read="postgres")
    ctes = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    read = {(t.db, t.name) for t in tree.find_all(exp.Table) if t.name not in ctes}
    assert read == {(eb.DOMAIN, t) for t in tq.tables_of(number)}


def test_query_eleven_fraction_follows_the_scale() -> None:
    assert "* 0.0001\n" in tq.text(11, "", 1)
    assert "* 0.00001\n" in tq.text(11, "", 10)


def test_every_query_runs_on_the_reference_database() -> None:
    """DuckDB, the reference, runs each query's PostgreSQL text over TPC-H's tables (empty here)."""
    con = duckdb.connect()
    for table, columns in SCHEMA.items():
        con.execute(eb.pg_ddl(table, columns).replace("numeric", "DECIMAL"))
    for number in sorted(tq.QUERIES):
        con.execute(tq.text(number, "", 1)).fetchall()


def test_tables_are_made_with_their_keys_in_each_source() -> None:
    assert eb.pg_ddl("orders", SCHEMA["orders"]) == (
        "CREATE TABLE orders (o_orderkey bigint NOT NULL, o_custkey bigint NOT NULL, "
        "o_orderstatus text NOT NULL, o_totalprice numeric(15,2) NOT NULL, "
        "o_orderdate date NOT NULL, o_orderpriority text NOT NULL, o_clerk text NOT NULL, "
        "o_shippriority integer NOT NULL, o_comment text NOT NULL, PRIMARY KEY (o_orderkey))"
    )
    assert eb.clickhouse_ddl("partsupp", SCHEMA["partsupp"]) == (
        "CREATE TABLE partsupp (ps_partkey Int64, ps_suppkey Int64, ps_availqty Int64, "
        "ps_supplycost Decimal(15,2), ps_comment String) ENGINE = MergeTree "
        "ORDER BY (ps_partkey, ps_suppkey)"
    )


# ---- the answer check


def test_same_rows_in_another_order_are_the_same_answer() -> None:
    want = [("A", Decimal("1.50"), 3), ("B", Decimal("2.25"), 4)]
    got = [("B", 2.25, 4), ("A", 1.5, 3)]
    assert eb.answer_difference(want, got) is None


def test_numbers_within_a_cent_are_the_same_answer_and_beyond_are_not() -> None:
    assert eb.answer_difference([("x", 25.5012)], [("x", Decimal("25.50"))]) is None
    assert eb.answer_difference([("x", 1234567890.12)], [("x", 1234567890.4)]) is None
    why = eb.answer_difference([("x", 25.52)], [("x", 25.50)])
    assert why is not None and "25.5" in why


def test_a_missing_row_or_a_wrong_key_is_a_different_answer() -> None:
    assert eb.answer_difference([("a", 1)], []) == "0 rows, 1 wanted"
    why = eb.answer_difference([("a", 1), ("b", 2)], [("a", 1), ("c", 2)])
    assert why == "missing [['b']], unexpected [['c']]"


def test_dates_and_padded_text_compare_as_their_text() -> None:
    want = [(dt.date(1995, 3, 15), "BUILDING")]
    assert eb.answer_difference(want, [("1995-03-15", "BUILDING  ")]) is None


# ---- the machine and the engines


def _cores(n: int) -> list[tuple[int, ...]]:
    return [(i, i + n) for i in range(n)]


def test_each_part_has_whole_cores_of_its_own() -> None:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    parts = [plan.system, plan.postgresql, plan.clickhouse, plan.engine, plan.provisa, plan.harness]
    assert [len(p) for p in parts] == [2, 6, 6, 12, 4, 2]
    flat = [c for p in parts for c in p]
    assert len(flat) == len(set(flat)) == 32
    assert plan.engine == (7, 8, 9, 10, 11, 12, 23, 24, 25, 26, 27, 28)


def test_a_split_the_host_cannot_hold_is_refused() -> None:
    with pytest.raises(ValueError, match="needs 17 physical cores"):
        eb.engine_plan(_cores(16), 3, 3, 7, 2, 1)


def test_postgresql_engine_is_sized_as_postgresql_documents_for_its_memory() -> None:
    settings = eb.pg_engine_settings(32 << 30, 5555)
    assert "shared_buffers=8192MB" in settings
    assert "effective_cache_size=24576MB" in settings
    assert "port=5555" in settings
    assert "shared_preload_libraries=pg_duckdb" in settings


def test_trino_heap_is_its_share_of_the_same_memory() -> None:
    jvm = eb.trino_jvm("-server\n-Xmx64G\n-XX:+UseG1GC\n", 32 << 30)
    assert jvm == f"-server\n-Xmx{int((30 << 30) * 0.8) >> 20}M\n-XX:+UseG1GC\n"
    config = eb.trino_config(7777)
    assert "http-server.http.port=7777" in config
    assert "query.max-memory" not in config  # Trino's defaults


def test_both_engines_get_the_same_cores_and_the_same_memory(tmp_path: Path) -> None:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    ports = {
        k: 20000 + i
        for i, k in enumerate(
            (
                "control",
                "postgresql",
                "clickhouse",
                "engine-pg",
                "trino",
                "zaychik",
                "minio",
                "minio-console",
            )
        )
    }
    services = eb.compose_services(ports, plan, tmp_path, "16g", 32 << 30)["services"]
    engine = ",".join(str(c) for c in plan.engine)
    for name in ("engine-pg", "trino", "zaychik"):
        assert services[name]["cpuset"] == engine
        assert services[name]["network_mode"] == "host"
    assert services["engine-pg"]["mem_limit"] == (
        services["trino"]["mem_limit"] + services["zaychik"]["mem_limit"]
    )
    assert services["postgresql"]["cpuset"] == ",".join(str(c) for c in plan.postgresql)
    assert services["clickhouse"]["cpuset"] == ",".join(str(c) for c in plan.clickhouse)
    assert services["minio"]["cpuset"] == services["control"]["cpuset"]


# ---- Provisa's config


def _columns() -> dict[str, list[tuple[str, str]]]:
    return SCHEMA


def test_provisa_reads_both_sources_uncached_unreplicated_and_uncapped() -> None:
    perf = yaml.safe_load((BENCH.parent / "config.yaml").read_text())
    config = eb.provisa_config(perf, "pg", _columns(), 300.0)
    assert config["federation_engine"] == "postgres"
    assert eb.provisa_config(perf, "trino", _columns(), 300.0)["federation_engine"] == "trino"
    assert config["cache"] == {"enabled": False}
    assert {s["type"] for s in config["sources"]} == {"postgresql", "clickhouse"}
    assert config["server"]["limits"]["default_row_limit"] >= 10_000_000
    assert config["server"]["limits"]["request_timeout"] > 300
    assert eb.DOMAIN in {d["id"] for d in config["domains"]}
    tables = {t["table"]: t for t in config["tables"]}
    assert set(tables) == set(SCHEMA)
    for name, table in tables.items():
        assert table["replicate"] == -1
        assert table["source_id"] == eb.SOURCE_ID[tq.PLACEMENT[name]]
        assert all(c["visible_to"] == [eb.ROLE] for c in table["columns"])
    lineitem = {c["name"]: c["data_type"] for c in tables["lineitem"]["columns"]}
    assert lineitem["l_extendedprice"] == "numeric(15,2)"
    assert lineitem["l_shipdate"] == "date"
    role = next(r for r in config["roles"] if r["id"] == eb.ROLE)
    assert {"full_results", "ignore_relationships"} <= set(role["capabilities"])


# ---- the streams


def test_each_client_runs_every_query_once_in_an_order_both_engines_share() -> None:
    queries = [1, 3, 5, 7, 9]
    first = eb.stream_order(queries, 1, 0, 0)
    assert sorted(first) == queries
    assert first == eb.stream_order(queries, 1, 0, 0)
    orders = {tuple(eb.stream_order(queries, 1, r, c)) for r in range(3) for c in range(8)}
    assert len(orders) > 10


def test_rounds_alternate_which_engine_goes_first() -> None:
    assert [eb.engine_order(r)[0] for r in range(4)] == ["pg", "trino", "pg", "trino"]


# ---- the tables


def _step(engine: str, clients: int, round_: int, times: dict[int, float]) -> dict[str, Any]:
    samples = [
        {"query": q, "client": 0, "seconds": s, "rows": 1, "error": None} for q, s in times.items()
    ]
    wall = sum(times.values()) / clients
    cpu = {"engine": wall * 2, "provisa": 0.1, "postgresql": 0.5, "clickhouse": 0.5, "client": 0.01}
    return {
        "engine": engine,
        "clients": clients,
        "round": round_,
        "wall_s": wall,
        "samples": samples * clients,
        "cpu_s": cpu,
    }


def _result() -> dict[str, Any]:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    gate = [
        {
            "engine": e,
            "query": q,
            "seconds": 1.0,
            "verdict": "same",
            "crosses_sources": True,
            "cpu_s": {"engine": 0.5 if e == "pg" else 1.5},
        }
        for e in eb.ENGINES
        for q in tq.QUERIES
    ]
    gate[0]["verdict"] = "timeout: not finished in 300 s"  # pg, Q1
    steps = []
    for r in range(3):
        steps.append(_step("pg", 1, r, {3: 1.0, 5: 2.0, 6: 0.5}))
        steps.append(_step("trino", 1, r, {3: 3.0, 5: 4.0, 6: 0.25}))
        steps.append(_step("pg", 8, r, {3: 2.0, 5: 4.0, 6: 1.0}))
        steps.append(_step("trino", 8, r, {3: 4.0, 5: 8.0, 6: 0.5}))
    return {
        "settings": {"scale": 1},
        "facts": {"plan": {k: list(v) for k, v in asdict(plan).items()}},
        "gate": gate,
        "steps": steps,
    }


def test_claims_split_queries_that_cross_sources_and_name_where_trino_wins() -> None:
    claims = eb.claims(_result())
    cross = claims["cross_source"]
    assert cross["timed"] == 2  # Q3, Q5
    assert cross["pg_faster"] == 2
    assert cross["trino_over_pg_geomean"] == pytest.approx((3.0 * 2.0) ** 0.5)
    one = claims["one_source"]
    assert one["timed"] == 1 and one["trino_faster"] == [6]
    # eight streams each: pg's take 7 s of work over 8 clients, Trino's 12.5 s
    assert claims["throughput"]["8"] == pytest.approx(12.5 / 7)
    assert claims["not_timed"]["pg"] == {1: "timeout: not finished in 300 s"}
    assert claims["not_timed"]["trino"] == {}


def test_tables_show_every_engine_client_count_and_query() -> None:
    lines = eb.tables(_result())
    assert sum(line.startswith("| pg |") or line.startswith("| trino |") for line in lines) == 4
    assert any(
        line.startswith("| Q3 | yes | same | same | 0.500, 1.500 | 1.000 | 3.000 | 3.00 |")
        for line in lines
    )
    assert any(line.startswith("| Q1 | no | timeout") for line in lines)


def test_a_part_using_nearly_all_its_cpus_limited_the_step() -> None:
    step = _step("pg", 8, 0, {3: 2.0})
    step["cpu_s"]["engine"] = step["wall_s"] * 12 * 0.95
    figures = eb.step_figures(
        step, {"engine": 12, "provisa": 4, "postgresql": 6, "clickhouse": 6, "client": 2}
    )
    assert figures["limited_by"] == ["engine"]
    assert figures["qps"] == pytest.approx(8 / step["wall_s"])


def test_the_engine_comparison_is_a_stage_of_the_timed_run(tmp_path: Path) -> None:
    """``timing.sh --stages engines --scale 10``: one VM whose job smokes the comparison at a
    tenth of scale 1, then runs it at the scale asked for, within the VM's four hours."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", "engines", "--scale", "10"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    # A step's results are fetched from the directory named as the step: each writes to its own.
    assert [s.split()[0] for s in steps] == ["setup", "smoke-engines", "engines-sf10"]
    assert steps[1].startswith("smoke-engines engine smoke-engines --scale 0.1 ")
    assert steps[2].startswith("engines-sf10 engine engines-sf10 --scale 10 --budget-s ")
    assert int(steps[2].split()[-1]) <= 200 * 60
