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
Trino): the TPC-H and moderate-analytics queries and where their tables live, the answer check,
the split of the machine, each engine's settings (PostgreSQL's parallel ones among them), Provisa's
config, the proof that both engines read every source live, the per-CPU accounting, the streams'
order, the margins of error and the tables."""

# Requirements: REQ-2396

from __future__ import annotations

import datetime as dt
import json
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


def test_twenty_two_queries_over_eight_tables_in_two_postgresql_sources() -> None:
    assert sorted(tq.QUERIES) == list(range(1, 23))
    assert set(tq.PLACEMENT) == set(SCHEMA)
    assert set(tq.PLACEMENT.values()) == {tq.SALES, tq.SUPPLY}
    used = set().union(*(tq.tables_of(n) for n in tq.QUERIES))
    assert used == set(SCHEMA)


def test_most_queries_join_across_the_two_sources() -> None:
    crossing = {n for n in tq.QUERIES if tq.crosses_sources(n)}
    assert crossing == {2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 18, 20, 21}


def test_the_moderate_set_is_ten_bi_queries_each_across_the_sources() -> None:
    """Filtered aggregates, top-N lists and small joins (REQ-2396, the moderate-analytics set)."""
    assert sorted(tq.MODERATE) == list(range(101, 111))
    assert all(tq.crosses_sources(n) for n in tq.MODERATE)
    assert {tq.query_set(n) for n in tq.MODERATE} == {tq.MODERATE_SET}
    assert tq.query_set(3) == tq.TPCH
    assert tq.label(104) == "M104" and tq.label(4) == "Q4"
    texts = {n: tq.text(n, "", 1).lower() for n in tq.MODERATE}
    top_n = [n for n, t in texts.items() if "\nlimit " in t]
    assert len(top_n) >= 3
    # a top-N list orders on a key after its measure, so its rows are one answer
    for n in top_n:
        order = texts[n].split("order by", 1)[1].split("limit", 1)[0]
        assert "," in order and "key" in order.rsplit(",", 1)[1]
    small = [n for n in tq.MODERATE if tq.tables_of(n) <= {"supplier", "nation", "region"}]
    assert small


@pytest.mark.parametrize("number", sorted(tq.ALL))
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
    for number in sorted(tq.ALL):
        con.execute(tq.text(number, "", 1)).fetchall()


def test_tables_are_made_with_their_keys_in_each_source() -> None:
    assert eb.pg_ddl("orders", SCHEMA["orders"]) == (
        "CREATE TABLE orders (o_orderkey bigint NOT NULL, o_custkey bigint NOT NULL, "
        "o_orderstatus text NOT NULL, o_totalprice numeric(15,2) NOT NULL, "
        "o_orderdate date NOT NULL, o_orderpriority text NOT NULL, o_clerk text NOT NULL, "
        "o_shippriority integer NOT NULL, o_comment text NOT NULL, PRIMARY KEY (o_orderkey))"
    )
    assert eb.tables_in(tq.SUPPLY) == ["lineitem", "part", "partsupp", "supplier"]
    assert eb.tables_in(tq.SALES) == ["customer", "nation", "orders", "region"]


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
    parts = [plan.system, plan.sales, plan.supply, plan.engine, plan.provisa, plan.harness]
    assert [len(p) for p in parts] == [2, 6, 6, 12, 4, 2]
    flat = [c for p in parts for c in p]
    assert len(flat) == len(set(flat)) == 32
    assert plan.engine == (7, 8, 9, 10, 11, 12, 23, 24, 25, 26, 27, 28)


def test_a_split_the_host_cannot_hold_is_refused() -> None:
    with pytest.raises(ValueError, match="needs 17 physical cores"):
        eb.engine_plan(_cores(16), 3, 3, 7, 2, 1)


def test_postgresql_engine_is_sized_as_postgresql_documents_for_its_memory() -> None:
    settings = eb.pg_engine_settings(32 << 30, 5555, 12)
    assert "shared_buffers=8192MB" in settings
    assert "effective_cache_size=24576MB" in settings
    assert "port=5555" in settings


def test_postgresql_engine_runs_parallel_query_on_every_cpu_it_is_given() -> None:
    """max_worker_processes, max_parallel_workers and max_parallel_workers_per_gather set for its
    CPUs (REQ-2396, the all-cores rule): one query alone may take every CPU (its leader and a
    worker on each other CPU), the cluster as many workers as CPUs, and the background workers
    PostgreSQL's default of 8 allows for beside them."""
    settings = eb.pg_engine_settings(32 << 30, 5555, 12)
    assert "max_worker_processes=20" in settings
    assert "max_parallel_workers=12" in settings
    assert "max_parallel_workers_per_gather=11" in settings


def test_postgresql_engine_logs_its_plans_only_while_they_are_read() -> None:
    """auto_explain is loaded and off: the plans pass turns it on (EXPLAIN ANALYZE of every
    statement, its parallel workers and its remote SQL, without per-node timing) and off again
    before any timing; its plans go to a JSON log the run reads."""
    settings = eb.pg_engine_settings(32 << 30, 5555, 12)
    assert "shared_preload_libraries=pg_duckdb,auto_explain" in settings
    # off by its default (-1): a command-line value would outrank ALTER SYSTEM, so the plans pass
    # could not turn it on (the smoke of 2026-12-16 logged no plan)
    assert not any(s.startswith("auto_explain.log_min_duration") for s in settings)
    assert "log_destination=stderr,jsonlog" in settings
    assert "logging_collector=on" in settings
    on = eb.explain_settings(True)
    assert "ALTER SYSTEM SET auto_explain.log_min_duration = 0" in on
    assert "ALTER SYSTEM SET auto_explain.log_analyze = on" in on
    assert "ALTER SYSTEM SET auto_explain.log_timing = off" in on
    assert "ALTER SYSTEM SET auto_explain.log_verbose = on" in on
    assert "ALTER SYSTEM SET auto_explain.log_format = json" in on
    assert on[-1] == "SELECT pg_reload_conf()"
    off = eb.explain_settings(False)
    assert "ALTER SYSTEM SET auto_explain.log_min_duration = -1" in off
    assert off[-1] == "SELECT pg_reload_conf()"


def test_trino_heap_is_its_share_of_the_same_memory() -> None:
    jvm = eb.trino_jvm("-server\n-Xmx64G\n-XX:+UseG1GC\n", 32 << 30)
    assert jvm == f"-server\n-Xmx{int((30 << 30) * 0.8) >> 20}M\n-XX:+UseG1GC\n"
    config = eb.trino_config(7777)
    assert "http-server.http.port=7777" in config
    assert "query.max-memory" not in config  # Trino's defaults


def _ports() -> dict[str, int]:
    return {k: 20000 + i for i, k in enumerate(eb.PORT_NAMES)}


def test_both_engines_get_the_same_cores_and_the_same_memory(tmp_path: Path) -> None:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    services = eb.compose_services(_ports(), plan, tmp_path, "16g", 32 << 30)["services"]
    engine = ",".join(str(c) for c in plan.engine)
    for name in ("engine-pg", "trino", "zaychik"):
        assert services[name]["cpuset"] == engine
        assert services[name]["network_mode"] == "host"
    assert services["engine-pg"]["mem_limit"] == (
        services["trino"]["mem_limit"] + services["zaychik"]["mem_limit"]
    )
    assert "max_parallel_workers=12" in services["engine-pg"]["command"]
    assert services["minio"]["cpuset"] == services["control"]["cpuset"]


def test_two_postgresql_sources_count_their_statements_and_no_clickhouse(tmp_path: Path) -> None:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    services = eb.compose_services(_ports(), plan, tmp_path, "16g", 32 << 30)["services"]
    assert "clickhouse" not in services
    for source in tq.SOURCES:
        svc = services[source]
        assert svc["cpuset"] == ",".join(str(c) for c in getattr(plan, source))
        assert svc["environment"]["POSTGRES_DB"] == source
        assert "shared_preload_libraries=pg_stat_statements" in svc["command"]
        assert svc["mem_limit"] == "16g"


# ---- Provisa's config


def _columns() -> dict[str, list[tuple[str, str]]]:
    return SCHEMA


def test_provisa_reads_both_sources_uncached_unreplicated_and_uncapped() -> None:
    perf = yaml.safe_load((BENCH.parent / "config.yaml").read_text())
    config = eb.provisa_config(perf, "pg", _columns(), 300.0)
    assert config["federation_engine"] == "postgres"
    assert eb.provisa_config(perf, "trino", _columns(), 300.0)["federation_engine"] == "trino"
    assert config["cache"] == {"enabled": False}
    assert [(s["id"], s["type"], s["database"]) for s in config["sources"]] == [
        ("tpch-sales", "postgresql", "sales"),
        ("tpch-supply", "postgresql", "supply"),
    ]
    assert all(s["replicate"] == -1 for s in config["sources"])
    assert config["server"]["limits"]["default_row_limit"] >= 10_000_000
    assert config["server"]["limits"]["request_timeout"] > 300
    assert eb.DOMAIN in {d["id"] for d in config["domains"]}
    tables = {t["table"]: t for t in config["tables"]}
    assert set(tables) == set(SCHEMA)
    for name, table in tables.items():
        assert table["replicate"] == -1
        assert table["source_id"] == eb.SOURCE_ID[tq.PLACEMENT[name]]
        assert table["schema"] == "public"
        assert all(c["visible_to"] == [eb.ROLE] for c in table["columns"])
    lineitem = {c["name"]: c["data_type"] for c in tables["lineitem"]["columns"]}
    assert lineitem["l_extendedprice"] == "numeric(15,2)"
    assert lineitem["l_shipdate"] == "date"
    role = next(r for r in config["roles"] if r["id"] == eb.ROLE)
    assert {"full_results", "ignore_relationships"} <= set(role["capabilities"])


# ---- every table read live


def _stored(table: str, **over: Any) -> dict[str, Any]:
    row = {
        "source_id": eb.SOURCE_ID[tq.PLACEMENT[table]],
        "table_name": table,
        "replicate": -1,
        "source_replicate": -1,
        "materialize": False,
        "row_materialize": False,
    }
    return row | over


def test_replicate_is_read_back_off_for_every_table_before_timing() -> None:
    rows = {t: _stored(t) for t in SCHEMA}
    assert eb.replicate_problems(list(rows.values())) == []
    rows["customer"] = _stored("customer", replicate=None, source_replicate=None)
    rows["lineitem"] = _stored("lineitem", materialize=True)
    del rows["supplier"]
    problems = eb.replicate_problems(list(rows.values()))
    assert len(problems) == 3
    assert any("customer" in p and "replicate" in p for p in problems)
    assert any("lineitem" in p and "materialize" in p for p in problems)
    assert any("supplier" in p and "not in the control plane" in p for p in problems)
    # a table's own -1 wins over its source's value
    assert eb.replicate_problems([_stored(t, source_replicate=0) for t in SCHEMA]) == []


def _node(kind: str, **fields: Any) -> dict[str, Any]:
    return {"Node Type": kind, **fields}


def _log_line(plan: dict[str, Any], query: str = "select 1") -> str:
    doc = {"Query Text": query, "Plan": plan}
    return json.dumps(
        {
            "timestamp": "2026-12-16",
            "error_severity": "LOG",
            "message": "duration: 12.500 ms  plan:\n" + json.dumps(doc, indent=2),
        }
    )


def test_the_plans_auto_explain_logged_are_read_from_the_json_log() -> None:
    plan = _node("Foreign Scan", **{"Relation Name": "lineitem", "Remote SQL": "SELECT 1"})
    lines = [
        json.dumps({"message": "checkpoint starting: time", "error_severity": "LOG"}),
        _log_line(plan, "SELECT * FROM fdw.lineitem"),
        "",
    ]
    plans = eb.logged_plans(lines)
    assert len(plans) == 1
    assert plans[0]["Query Text"] == "SELECT * FROM fdw.lineitem"
    assert plans[0]["Plan"]["Node Type"] == "Foreign Scan"


def _gather(workers: int, launched: int, *children: dict[str, Any]) -> dict[str, Any]:
    return _node(
        "Gather",
        **{"Workers Planned": workers, "Workers Launched": launched, "Plans": list(children)},
    )


def test_a_postgresql_plan_of_foreign_scans_alone_reads_every_source_live() -> None:
    join = _node(
        "Hash Join",
        Plans=[
            _node(
                "Foreign Scan",
                **{
                    "Relation Name": "orders",
                    "Schema": "fdw_tpch_sales",
                    "Remote SQL": "SELECT o_orderkey FROM public.orders",
                },
            ),
            _node(
                "Foreign Scan",
                **{
                    "Relations": "(fdw_tpch_supply.lineitem) INNER JOIN (fdw_tpch_supply.part)",
                    "Remote SQL": "SELECT 1 FROM (public.lineitem r1 INNER JOIN public.part r2 ON ...)",
                },
            ),
        ],
    )
    reading = eb.pg_reading([{"Plan": join}], {"orders", "lineitem", "part"})
    assert reading["reads"] == eb.LIVE
    assert reading["foreign_scans"] == 2
    assert reading["workers_planned"] == 0 and reading["workers_launched"] == 0
    assert reading["local_scans"] == []


def test_parallel_workers_planned_and_launched_are_summed_over_the_plans() -> None:
    scan = _node("Foreign Scan", **{"Relation Name": "orders", "Remote SQL": "SELECT 1"})
    local = _node("Seq Scan", **{"Relation Name": "pg_class"})
    plans = [{"Plan": _gather(4, 3, scan)}, {"Plan": _gather(2, 2, local)}]
    reading = eb.pg_reading(plans, {"orders"})
    assert reading["workers_planned"] == 6 and reading["workers_launched"] == 5
    assert reading["reads"] == eb.LIVE  # pg_class is no source table


def test_a_local_scan_of_a_source_table_is_a_staged_copy() -> None:
    plan = _node(
        "Hash Join",
        Plans=[
            _node("Seq Scan", **{"Relation Name": "lineitem", "Schema": "provisa_replica"}),
            _node("Foreign Scan", **{"Relation Name": "orders", "Remote SQL": "SELECT 1"}),
        ],
    )
    reading = eb.pg_reading([{"Plan": plan}], {"orders", "lineitem"})
    assert reading["reads"] == eb.STAGED
    assert reading["local_scans"] == ["provisa_replica.lineitem"]


def test_a_postgresql_plan_that_does_not_show_every_table_proves_nothing() -> None:
    plan = _node("Foreign Scan", **{"Relation Name": "orders", "Remote SQL": "SELECT 1"})
    assert eb.pg_reading([{"Plan": plan}], {"orders", "lineitem"})["reads"] == eb.NOT_SHOWN
    assert eb.pg_reading([], {"orders"})["reads"] == eb.NO_ENGINE_PLAN


TRINO_EXPLAIN = """Fragment 0 [SINGLE]
    Output layout: [sum]
    Aggregate[type = FINAL]
        └─ RemoteSource[sourceFragmentIds = [1]]
Fragment 1 [SOURCE]
    InnerJoin[criteria = (o_orderkey = l_orderkey)]
    ├─ ScanFilterProject[table = tpch_sales:public.orders public.orders constraint on [o_orderdate], filterPredicate = true]
    └─ TableScan[table = tpch_supply:Query[SELECT l_orderkey FROM "public"."lineitem"] columns=[l_orderkey:bigint:int8]]
"""


def test_a_trino_plan_scanning_the_postgresql_catalogs_alone_reads_every_source_live() -> None:
    connectors = {"tpch_sales": "postgresql", "tpch_supply": "postgresql", "system": "system"}
    reading = eb.trino_reading([TRINO_EXPLAIN], {"orders", "lineitem"}, connectors)
    assert reading["reads"] == eb.LIVE
    assert reading["catalogs"] == ["tpch_sales", "tpch_supply"]
    assert reading["scans"] == 2


def test_a_trino_scan_of_another_catalog_is_a_staged_copy() -> None:
    connectors = {"tpch_sales": "postgresql", "replicas": "iceberg"}
    staged = TRINO_EXPLAIN.replace("tpch_supply:Query", "replicas:Query")
    assert eb.trino_reading([staged], {"orders", "lineitem"}, connectors)["reads"] == eb.STAGED
    assert eb.trino_reading([], {"orders"}, connectors)["reads"] == eb.NO_ENGINE_PLAN


def test_a_query_sent_straight_to_its_source_reads_it_live_when_the_source_ran_it() -> None:
    sources = {
        tq.SALES: {"calls": 2, "rows": 10, "statements": []},
        tq.SUPPLY: {"calls": 0, "rows": 0, "statements": []},
    }
    no_plan = {"reads": eb.NO_ENGINE_PLAN}
    assert eb.read_verdict(no_plan, sources, {tq.SALES}) == eb.LIVE_DIRECT
    assert eb.read_verdict(no_plan, sources, {tq.SALES, tq.SUPPLY}) == eb.NOT_SHOWN
    # a query across both sources is never sent straight to one: without an engine plan it is
    # not shown to read live, whatever the sources ran
    both = {s: {"calls": 3, "rows": 5, "statements": []} for s in tq.SOURCES}
    assert eb.read_verdict(no_plan, both, {tq.SALES, tq.SUPPLY}) == eb.NOT_SHOWN
    assert eb.read_verdict({"reads": eb.LIVE}, sources, {tq.SALES, tq.SUPPLY}) == eb.LIVE
    assert eb.read_verdict({"reads": eb.STAGED}, sources, {tq.SALES}) == eb.STAGED


# ---- the CPUs


STAT_BEFORE = """cpu  100 0 100 1000 0 0 0 0 0 0
cpu0 10 0 10 500 5 1 1 0 0 0
cpu1 20 0 20 500 5 0 0 0 0 0
cpu2 30 0 30 500 5 0 0 0 0 0
intr 1 2 3
"""
STAT_AFTER = """cpu  200 0 200 1000 0 0 0 0 0 0
cpu0 60 0 30 520 9 2 2 1 0 0
cpu1 25 0 20 600 5 0 0 0 0 0
cpu2 130 0 30 500 5 0 0 0 0 0
intr 1 2 3
"""


def test_each_cpus_busy_time_is_read_from_proc_stat_without_idle_or_iowait() -> None:
    before, after = eb.cpu_ticks(STAT_BEFORE), eb.cpu_ticks(STAT_AFTER)
    assert before == {0: 22, 1: 40, 2: 60}
    use = eb.cpu_use(before, after, (0, 1), hz=100)
    # cpu0: user 50 + system 20 + irq 1 + softirq 1 + steal 1 ticks; its idle and iowait are not
    assert use == {0: pytest.approx(0.73), 1: pytest.approx(0.05)}


def test_the_engine_cgroup_is_checked_to_hold_all_the_cpu_its_cpus_were_busy() -> None:
    assert eb.coverage(1.9, {0: 1.0, 1: 1.0}) == pytest.approx(0.95)
    assert eb.coverage(0.0, {0: 0.0, 1: 0.0}) is None
    # the interrupt time on its CPUs (network receive work) is charged to no cgroup
    assert eb.coverage(1.6, {0: 1.0, 1: 1.0}, {0: 0.3, 1: 0.1}) == pytest.approx(1.0)
    assert eb.irq_ticks(STAT_AFTER)[0] == 4 and eb.irq_ticks(STAT_BEFORE)[0] == 2
    assert eb.covered(0.95) and not eb.covered(0.5) and eb.covered(None)


def test_the_processes_busy_count_each_process_once_whatever_its_threads() -> None:
    from cores import Seen

    tasks = [
        Seen(10, 10, "postgres", 50, frozenset({1})),
        Seen(11, 11, "postgres", 30, frozenset({2})),
        Seen(12, 11, "postgres", 3, frozenset({2})),
        Seen(13, 13, "postgres", 0, frozenset()),
    ]
    assert eb.processes_busy(tasks) == 2
    assert eb.cpus_seen(tasks) == [1, 2]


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
    jitter = 1 + 0.01 * round_
    samples = [
        {"query": q, "client": c, "seconds": s * jitter * (1 + 0.001 * c), "rows": 1, "error": None}
        for c in range(clients)
        for q, s in times.items()
    ]
    wall = sum(times.values()) * jitter
    cpu = {"engine": wall * 2, "provisa": 0.1, "sales": 0.5, "supply": 0.5, "client": 0.01}
    return {
        "engine": engine,
        "clients": clients,
        "round": round_,
        "wall_s": wall,
        "samples": samples,
        "cpu_s": cpu,
        "per_cpu_s": {"7": wall, "8": wall * 1.05},
        "coverage": 2 / 2.05 - 0.01 * round_,
        "coverage_less_irq": 1.0 - 0.01 * round_,
    }


def _profile(engine: str, query: int, reads: str = eb.LIVE) -> dict[str, Any]:
    return {
        "engine": engine,
        "query": query,
        "seconds": 1.0,
        "cpu_s": {"engine": 1.0 if engine == "pg" else 6.0},
        "per_cpu_s": {"7": 0.5, "8": 0.5} if engine == "pg" else {"7": 3.0, "8": 3.5},
        "cores_busy": 1.0 if engine == "pg" else 6.0,
        "coverage": 0.98,
        "processes_busy": 1 if engine == "pg" else 1,
        "reading": {"reads": reads, "workers_launched": 0, "workers_planned": 0},
        "reads": reads,
    }


def _result() -> dict[str, Any]:
    plan = eb.engine_plan(_cores(16), 3, 3, 6, 2, 1)
    gate = [
        {
            "engine": e,
            "query": q,
            "seconds": 1.0,
            "verdict": "same",
            "crosses_sources": tq.crosses_sources(q),
            "cpu_s": {"engine": 0.5 if e == "pg" else 1.5},
        }
        for e in eb.ENGINES
        for q in tq.ALL
    ]
    gate[0]["verdict"] = "timeout: not finished in 300 s"  # pg, Q1
    profile = [_profile(e, q) for e in eb.ENGINES for q in (3, 5, 6, 101, 102)]
    profile.append(_profile("trino", 8, eb.STAGED))
    times = {
        "pg": {3: 1.0, 5: 2.0, 6: 0.5, 101: 1.0, 102: 0.5},
        "trino": {3: 3.0, 5: 4.0, 6: 0.25, 101: 1.01, 102: 0.25},
    }
    steps = []
    for r in range(3):
        for engine in eb.ENGINES:
            steps.append(_step(engine, 1, r, times[engine]))
            steps.append(_step(engine, 8, r, {q: 2 * s for q, s in times[engine].items()}))
    return {
        "settings": {"scale": 1},
        "facts": {"plan": {k: list(v) for k, v in asdict(plan).items()}},
        "gate": gate,
        "profile": profile,
        "staging": {"server_start_s": {"pg": 20.0, "trino": 40.0}},
        "steps": steps,
    }


def test_a_query_timed_only_when_both_answered_rightly_and_read_live() -> None:
    result = _result()
    assert eb.timed_queries(result) == [3, 5, 6, 101, 102]
    why = eb.not_timed(result)
    assert why["pg"][1].startswith("timeout")
    assert why["trino"][8] == f"reads: {eb.STAGED}"


def test_margins_decide_each_query_from_the_rounds_with_pg_as_the_side_judged() -> None:
    margins = eb.query_margins(_result())
    # PostgreSQL 1.0 s against Trino's 3.0 s at one client, three rounds: ahead
    assert margins[(3, 1)].verdict == "ahead"
    assert margins[(6, 1)].verdict == "behind"
    # 1.0 against 1.01: the interval holds zero and lies within 5% of Trino's time
    assert margins[(101, 1)].verdict == "tie"
    cells = eb.cell_margins(_result())
    assert cells[1]["rps"].verdict in {"ahead", "behind", "tie", "undecided"}


def test_claims_split_the_sets_and_count_verdicts() -> None:
    claims = eb.claims(_result())
    cross = claims["groups"]["tpch_cross"]["1"]
    assert cross["timed"] == 2  # Q3, Q5
    assert cross["verdicts"]["ahead"] == 2
    assert cross["trino_over_pg_geomean"] == pytest.approx((3.0 * 2.0) ** 0.5, rel=0.02)
    one = claims["groups"]["tpch_one"]["1"]
    assert one["timed"] == 1 and one["verdicts"]["behind"] == 1
    moderate = claims["groups"]["moderate"]["1"]
    assert moderate["timed"] == 2
    assert moderate["verdicts"]["tie"] == 1 and moderate["verdicts"]["behind"] == 1
    assert claims["not_timed"]["trino"] == {8: f"reads: {eb.STAGED}"}
    # the least of the steps' shares, and the plans pass's over all its queries together
    assert claims["coverage"]["pg"]["steps_min"] == pytest.approx(2 / 2.05 - 0.02)
    assert claims["coverage"]["pg"]["steps_min_less_irq"] == pytest.approx(0.98)
    assert claims["coverage"]["pg"]["plans_pass"] == pytest.approx(1.0)
    assert claims["coverage"]["trino"]["plans_pass"] == pytest.approx(6 / 6.5)


def test_tables_show_cpu_a_query_only_beside_the_cores_kept_busy() -> None:
    lines = eb.tables(_result())
    header = next(line for line in lines if line.startswith("| Engine | Clients"))
    assert "Cores kept busy" in header
    cpu_col = header.split("|").index(" Engine CPU s a query ")
    assert header.split("|")[cpu_col + 1] == " Cores kept busy (of 12) "
    assert sum(line.startswith("| pg |") or line.startswith("| trino |") for line in lines) == 4
    q3 = next(line for line in lines if line.startswith("| Q3 |"))
    assert "ahead" in q3 and "live" in q3
    assert any(line.startswith("| M101 |") for line in lines)
    assert any("Q1" in line and "timeout" in line for line in lines)


def test_a_part_using_nearly_all_its_cpus_limited_the_step() -> None:
    step = _step("pg", 8, 0, {3: 2.0})
    step["cpu_s"]["engine"] = step["wall_s"] * 12 * 0.95
    figures = eb.step_figures(
        step, {"engine": 12, "provisa": 4, "sales": 6, "supply": 6, "client": 2}
    )
    assert figures["limited_by"] == ["engine"]
    assert figures["qps"] == pytest.approx(8 / step["wall_s"])
    assert figures["cores_busy"]["engine"] == pytest.approx(12 * 0.95)


def test_no_step_starts_once_the_budget_is_spent_or_too_short_for_it() -> None:
    assert eb.skip_why(None, 600.0) is None
    assert eb.skip_why(300.0, 600.0) is None
    assert eb.skip_why(900.0, 600.0) == "600 s left of the budget, the last took 900 s"
    # the first step of its kind does not start past the budget either
    assert eb.skip_why(None, -5.0) == "the budget ended 5 s ago"
    assert eb.skip_why(None, 0.0) == "the budget ended 0 s ago"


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
    assert int(steps[2].split("--budget-s ")[1].split()[0]) <= 200 * 60
    # the budget is read once the smoke has ended: the run counts it from its own start, so a
    # budget read before the smoke let the last step run past the VM's end (scale 10, 2026-12-16)
    stage = (BENCH / "timing-job.sh").read_text().split("  engines)", 1)[1].split(";;", 1)[0]
    assert stage.index("step smoke-engines") < stage.index("BUDGET=")


def _engine_steps(tmp_path: Path, *asked: str) -> list[str]:
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir(parents=True)
    env = os.environ | {"SPOT_BENCH": "echo", "OUT": str(out)}
    sent = subprocess.run(
        ["bash", str(BENCH / "timing.sh"), "--ref", "abc", "--stages", "engines", *asked],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    ).stdout
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    return [sent.strip(), *(home / "steps").read_text().splitlines()]


def test_a_longer_vm_gives_the_engine_comparison_a_longer_budget(tmp_path: Path) -> None:
    """``timing.sh --hours 7``: the Spot VM is asked for 7 h (spot-bench.sh --hours) and the timed
    rounds stop starting 40 minutes before its end, as at the default 4 h (200 of 240 minutes)."""
    sent, *steps = _engine_steps(tmp_path, "--scale", "10", "--hours", "7")
    assert " --hours 7" in sent
    budget = int(steps[2].split("--budget-s ")[1].split()[0])
    # the budget counts from the host's uptime, as the VM's does from its boot
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    assert abs(budget + uptime - (7 * 60 - 40) * 60) < 60
    sent, *steps = _engine_steps(tmp_path / "default", "--scale", "10")
    assert " --hours 4" in sent
    assert int(steps[2].split("--budget-s ")[1].split()[0]) <= 200 * 60


def test_each_timed_step_is_fetched_as_it_ends(tmp_path: Path) -> None:
    """The engine stage names the VM's rc file: every timed step's results are copied to a
    directory of their own and written to it as a finished step, so sync.sh fetches them at once
    and a preemption loses only the step in progress."""
    _, *steps = _engine_steps(tmp_path, "--scale", "10")
    assert steps[2].split()[-2:] == ["--checkpoint-rc", f"{tmp_path / 'home'}/out/rc"]
    out = tmp_path / "vm" / "out"
    (out / "engines-sf10").mkdir(parents=True)
    result = out / "engines-sf10" / "engines-sf10.json"
    result.write_text('{"steps": [1]}')
    rc = out / "rc"
    eb.checkpoint(result, rc, "r0-pg-x1")
    result.write_text('{"steps": [1, 2]}')
    eb.checkpoint(result, rc, "r0-pg-x8")
    names = [line.split()[0] for line in rc.read_text().splitlines()]
    assert names == ["engines-sf10-r0-pg-x1", "engines-sf10-r0-pg-x8"]
    assert all(" rc=0 end " in line for line in rc.read_text().splitlines())
    # each holds the result as it stood when its step ended
    first = out / "engines-sf10-r0-pg-x1" / "engines-sf10.json"
    assert json.loads(first.read_text()) == {"steps": [1]}
    second = out / "engines-sf10-r0-pg-x8" / "engines-sf10.json"
    assert json.loads(second.read_text()) == {"steps": [1, 2]}


def test_both_engines_run_under_the_same_query_timeout() -> None:
    """Every limit the bench sets is a declared setting's config path, so none is dropped unread:
    ``trino_query_timeout`` was, and Trino ran under the default 120 s engine query timeout while
    the PostgreSQL engine had none (19 queries cut at 8 clients, scale factor 10, 2026-12-18)."""
    from provisa.core import settings_registry

    paths = {s.config_path for s in settings_registry.all_settings() if s.config_path}
    perf = yaml.safe_load((BENCH.parent / "config.yaml").read_text())
    for engine in eb.ENGINES:
        limits = eb.provisa_config(perf, engine, _columns(), 300.0)["server"]["limits"]
        assert {("server", "limits", k) for k in limits} <= paths
        assert limits["engine_query_timeout"] == limits["request_timeout"] == 600


def test_an_engine_that_does_not_settle_names_what_it_still_runs() -> None:
    rows = [
        ("q1", "FINISHED", "provisa", "SELECT 1"),
        ("q2", "RUNNING", "provisa-scheduler", "SELECT l_comment\n  FROM lineitem"),
        ("q3", "FAILED", None, "SELECT 2"),
        ("101", "idle", "psql", "SELECT 3"),
        ("102", "active", None, "SELECT * FROM fdw_tpch_supply.lineitem"),
    ]
    assert eb.unfinished_work(rows) == [
        "q2 RUNNING from provisa-scheduler: SELECT l_comment FROM lineitem",
        "102 active from -: SELECT * FROM fdw_tpch_supply.lineitem",
    ]
