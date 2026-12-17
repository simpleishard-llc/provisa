# Copyright (c) 2026 Kenneth Stott
# Canary: e4a81c3f-5d29-4b6e-9f07-2c8d1b5a7e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The raw comparison on MySQL, SQL Server, Oracle and PostgreSQL as the engine, the pieces that
need no stack (REQ-2396, REQ-2404): what each database logged read back as the statements and
values Provisa sent, the raw client's spec and log, Provisa's config for each target, the tables,
and the stage of the timed run."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))
RESULTS = BENCH / "results"

import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import local_proof as lp  # noqa: E402
import raw_bench as rb  # noqa: E402
import raw_sources as rs  # noqa: E402
import source_client as sc  # noqa: E402
import statements as st  # noqa: E402

# --------------------------------------------------------------------------------------------
# What each database logged
# --------------------------------------------------------------------------------------------


def test_mysql_s_log_is_the_other_threads_queries_as_logged() -> None:
    rows = [
        (7, "Query", "SET GLOBAL general_log = 'OFF'"),
        (12, "Query", "SELECT `trip_id` FROM `trips_mysql` LIMIT 100"),
        (12, "Ping", ""),
        (13, "Connect", "root@localhost on provisa"),
        (13, "Query", "SELECT `trip_id` FROM `trips_mysql` LIMIT 100"),
    ]
    got = rs.mysql_statements(rows, mine=7)
    assert got == [rs.Sent("SELECT `trip_id` FROM `trips_mysql` LIMIT 100")] * 2
    with pytest.raises(ValueError, match="Execute"):
        rs.mysql_statements([(12, "Execute", "SELECT 1")], mine=7)


def test_sql_server_s_rpc_is_its_statement_with_each_value_typed_as_declared() -> None:
    text = (
        "exec sp_executesql N'SELECT TOP (@P1) [trip_id], N''it''''s'' AS [x] "
        "FROM [dbo].[trips_sqlserver] WHERE [fare] > @P2 AND [z] = @P3',"
        "N'@P1 bigint,@P2 decimal(10,2),@P3 nvarchar(4000)',100,1.50,N'a, b'"
    )
    (got,) = rs.sqlserver_statements([("rpc_completed", text, 55)])
    assert got.sql == (
        "SELECT TOP (@P1) [trip_id], N'it''s' AS [x] FROM [dbo].[trips_sqlserver] "
        "WHERE [fare] > @P2 AND [z] = @P3"
    )
    assert got.values == (100, Decimal("1.50"), "a, b")
    assert [type(v) for v in got.values] == [int, Decimal, str]


def test_a_prepared_call_is_the_statement_it_prepared_and_its_reuse_runs_it_again() -> None:
    prepexec = (
        "declare @p1 int\nset @p1=NULL\nexec sp_prepexec @p1 output,N'@P1 int',"
        "N'SELECT TOP (@P1) [trip_id] FROM [trips_sqlserver]',@P1=1\nselect @p1"
    )
    events = [
        ("rpc_completed", prepexec, 60),
        ("rpc_completed", "exec sp_execute 1,1", 60),
        ("rpc_completed", "exec sp_unprepare 1", 60),
        ("sql_batch_completed", "SELECT 1", 61),
    ]
    got = rs.sqlserver_statements(events)
    prepared = rs.Sent("SELECT TOP (@P1) [trip_id] FROM [trips_sqlserver]", (1,))
    assert got == [prepared, prepared, rs.Sent("SELECT 1")]
    with pytest.raises(ValueError, match="sp_execute"):
        rs.sqlserver_statements([("rpc_completed", "exec sp_execute 1,1", 70)])
    with pytest.raises(ValueError, match="2 values for 1 parameters"):
        rs.sqlserver_statements(
            [("rpc_completed", "exec sp_executesql N'SELECT @P1',N'@P1 int',1,2", 70)]
        )
    with pytest.raises(ValueError, match="sp_cursoropen"):
        rs.sqlserver_statements([("rpc_completed", "exec sp_cursoropen 1", 70)])


def test_sql_server_s_ring_buffer_is_read_in_the_order_its_events_completed() -> None:
    xml = (
        "<RingBufferTarget>"
        '<event name="rpc_completed" timestamp="2026-12-16T10:00:00.002Z">'
        '<data name="statement"><value>exec sp_unprepare 1</value></data>'
        '<action name="session_id"><value>52</value></action></event>'
        '<event name="sql_batch_completed" timestamp="2026-12-16T10:00:00.001Z">'
        '<data name="batch_text"><value>SELECT 1 &lt; 2</value></data>'
        '<action name="session_id"><value>51</value></action></event>'
        "</RingBufferTarget>"
    )
    assert rs.sqlserver_events(xml) == [
        ("sql_batch_completed", "SELECT 1 < 2", 51),
        ("rpc_completed", "exec sp_unprepare 1", 52),
    ]


def test_oracle_s_binds_are_read_by_their_lengths_and_typed_as_their_cursor_parsed_them() -> None:
    assert rs.oracle_binds(" #1(3):100 #2(4):a #3 #3(0):") == ["100", "a #3", None]
    assert rs.oracle_binds(None) == []
    with pytest.raises(ValueError, match="out of place"):
        rs.oracle_binds(" #2(1):1")
    assert rs.oracle_typed("NUMBER", "100") == 100
    assert rs.oracle_typed("NUMBER", "1.5") == Decimal("1.5")
    assert rs.oracle_typed("VARCHAR2(32)", "x") == "x"
    assert rs.oracle_typed("NUMBER", None) is None
    with pytest.raises(ValueError, match="DATE"):
        rs.oracle_typed("DATE", "16-DEC-26")


def test_every_request_must_have_sent_the_same_statements() -> None:
    one = rs.Sent("SELECT 1", (1,))
    assert rb.one_request([one, one, one], 3) == [one]
    with pytest.raises(RuntimeError, match="different statements"):
        rb.one_request([one, rs.Sent("SELECT 1", (2,))], 2)
    with pytest.raises(RuntimeError, match="0 statements logged"):
        rb.one_request([], 2)


# --------------------------------------------------------------------------------------------
# The raw client
# --------------------------------------------------------------------------------------------


def test_a_spec_keeps_each_value_s_type() -> None:
    for value in (100, Decimal("1.50"), 2.5, "x", None):
        decoded = sc.decode(sc.encode(value))
        assert decoded == value and type(decoded) is type(value)
    with pytest.raises(ValueError, match="bool"):
        sc.encode(True)
    spec = rs.client_spec(
        "mysql", {"host": "h"}, [rs.Sent("SELECT ?", (Decimal("2"),))], 16, 8.5, Path("/w/tx")
    )
    assert spec["statements"] == [{"sql": "SELECT ?", "values": [["decimal", "2"]]}]
    assert (spec["clients"], spec["seconds"], spec["log_prefix"]) == (16, 8.5, "/w/tx")


def test_sql_server_s_named_parameters_are_sent_as_pyodbc_s_marks_in_their_order() -> None:
    sql, at = sc.sqlserver_text("SELECT TOP (@P2) a FROM t WHERE b = @P1 OR c = @P10", 10)
    assert sql == "SELECT TOP (?) a FROM t WHERE b = ? OR c = ?"
    assert at == [1, 0, 9]
    with pytest.raises(ValueError, match="@P3"):
        sc.sqlserver_text("SELECT @P3", 2)


def test_the_client_s_log_is_read_as_pgbench_s() -> None:
    lines = [
        sc.log_line(0, 0, 900, 99_500_000_000),
        sc.log_line(0, 1, 1500, 100_250_000_000),
        sc.log_line(1, 0, None, 100_500_000_000),
        sc.log_line(1, 1, 2500, 100_750_000_000),
        sc.log_line(1, 2, 700, 101_500_000_000),
    ]
    got = rb.window_figures([line.strip() for line in lines], 100.0, 101.0)
    assert got["took_ms"] == [1.5, 2.5]
    assert got["errors"] == 1
    assert rb.pgbench_errors("client 3 aborted: OperationalError: gone\n") == 1


def test_each_client_runs_as_long_as_pgbench_does_past_its_open() -> None:
    assert rs.client_seconds(2.0, 5.0) == 2.0 + 5.0 + rb.TAIL_S


# --------------------------------------------------------------------------------------------
# Provisa's side
# --------------------------------------------------------------------------------------------


def _governed() -> dict[str, Any]:
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    return cf.provisa_config(perf, cf.configuration("provisa", cf.GOVERNANCE))


@pytest.mark.parametrize("target", ["mysql", "sqlserver", "oracle"])
def test_a_source_s_table_is_governed_as_the_trips_and_read_directly(target: str) -> None:
    config = _governed()
    rs.declare(config, target, 41_000)
    assert config["federation_engine"] == "pg"
    source = next(s for s in config["sources"] if s["id"] == f"bench-{target}")
    assert (source["type"], source["port"]) == (target, 41_000)
    table = next(t for t in config["tables"] if t["table"] == f"trips_{target}")
    assert table["source_id"] == f"bench-{target}"
    assert table["replicate"] == -1  # never moved onto a replica: a direct read
    trips = next(t for t in config["tables"] if t["table"] == "taxi_trips")
    # the form's columns, and the one the row rule reads
    assert [c["name"] for c in table["columns"]] == [*cv.TRIP_FORM_COLUMNS, cf.FILTER_COLUMN]
    by_name = {c["name"]: c for c in trips["columns"]}
    for column in table["columns"]:
        assert column == by_name[column["name"]]
    masked = next(c for c in table["columns"] if c["name"] == cf.MASKED_COLUMN)
    assert cf.RESTRICTED_ROLE in str(masked["masks"])
    (rule,) = [r for r in config["rls_rules"] if r["table_id"] == f"trips_{target}"]
    assert rule["role_id"] == cf.RESTRICTED_ROLE
    assert rule["filter"] == f"{cf.FILTER_COLUMN} = {cf.FILTER_VALUE}"


@pytest.mark.parametrize(
    ("target", "spelled"),
    [
        ("mysql", "CREATE TABLE `trips_mysql` (`trip_id` int NOT NULL PRIMARY KEY, "),
        ("sqlserver", "CREATE TABLE [trips_sqlserver] ([trip_id] int NOT NULL PRIMARY KEY, "),
        ("oracle", 'CREATE TABLE "trips_oracle" ("trip_id" number(10) NOT NULL PRIMARY KEY, '),
    ],
)
def test_a_source_s_table_holds_the_column_its_row_rule_reads(target: str, spelled: str) -> None:
    import direct_sources as ds

    made = rs.create_table(ds.DATABASES[target], rs.table_of(target))
    assert made.startswith(spelled)
    left, right = ds.DATABASES[target].quote
    for column in (*cv.TRIP_FORM_COLUMNS, cf.FILTER_COLUMN):
        assert made.count(f"{left}{column}{right} ") == 1


def test_the_engine_s_table_is_a_fresh_replica_of_the_bench_postgresql_s() -> None:
    config = _governed()
    sources = len(config["sources"])
    rs.declare(config, rs.ENGINE, 41_000)
    assert len(config["sources"]) == sources
    table = next(t for t in config["tables"] if t["table"] == rs.REPLICA_TABLE)
    assert (table["source_id"], table["schema"], table["replicate"]) == (
        "bench-postgresql",
        "public",
        0,
    )
    assert table["cache_ttl"] >= 86_400
    assert any(r["table_id"] == rs.REPLICA_TABLE for r in config["rls_rules"])


def test_the_form_reads_the_target_s_field_and_its_rows_by_column() -> None:
    form = rs.source_form(100, "sqlserver", cv.TRIP_FORM_COLUMNS)
    spelling = form.spellings["provisa"]
    assert "pb__tripsSqlserver(order_by: {tripId: asc}, limit: $n)" in spelling.query
    assert spelling.variables == {"n": 100}
    row = {cv.camel(c): n for n, c in enumerate(cv.TRIP_FORM_COLUMNS)}
    (got,) = spelling.extract({"pb__tripsSqlserver": [row]})
    assert got == {c: n for n, c in enumerate(cv.TRIP_FORM_COLUMNS)}
    assert rs.field_of(rs.ENGINE) == "pb__tripsReplica"


def test_pgbench_sends_the_engine_s_statements_as_the_engine_was_sent_them() -> None:
    assert rb.pgbench_mode([st.Statement("SELECT $1", ("1",), True)]) == "prepared"
    assert rb.pgbench_mode([st.Statement("SELECT 1 LIMIT 100")]) == "simple"
    assert rb.pgbench_mode([st.Statement("SELECT $1", ("1",))]) == "extended"
    with pytest.raises(ValueError, match="some statements"):
        rb.pgbench_mode([st.Statement("SET x = 1"), st.Statement("SELECT $1", ("1",), True)])


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------


def _step(side: str, clients: int, database: str, again: int) -> dict[str, Any]:
    cpu = {"client": 0.1, database: 0.2} | ({"provisa": 0.4} if side == rb.PROVISA else {})
    p50 = 0.3 if side == rb.RAW else 0.9
    return {
        "side": side,
        "role": "unrestricted",
        "rows": 1,
        "round": again,
        "connections": clients,
        "p50_ms": p50,
        "p95_ms": p50 * 2,
        "rps": 3000.0 if side == rb.RAW else 1000.0,
        "errors": 0,
        "timeouts": 0,
        "cpu_ms_per_request": cpu,
        "limited_by": [],
        "took_ms": [p50] * 10,
    }


def test_a_source_s_table_names_its_database_and_its_cpu() -> None:
    steps = [_step(s, 1, "mysql", n) for n in range(3) for s in (rb.RAW, rb.PROVISA)]
    result = {"steps": steps, "checks": [{"same": True}]}
    lines = rb.table(result, "unrestricted")
    assert "| Raw CPU ms: client, MySQL | Provisa CPU ms: client, Provisa, MySQL |" in lines[0]
    assert "| 0.100, 0.200 | 0.100, 0.400, 0.200 |" in lines[2]
    claims = rb.claims(result)
    assert claims["throughput"]["provisa_cpu_per_raw_mysql_cpu"] == pytest.approx([2.0, 2.0])
    assert claims["passthrough"]["added_p50_ms"] == [0.6]


# --------------------------------------------------------------------------------------------
# The stage of the timed run, and what is kept internal
# --------------------------------------------------------------------------------------------


def test_the_sources_comparison_is_a_stage_of_the_timed_run(tmp_path: Path) -> None:
    """``timing.sh --stages raw-sources``: SQL Server's driver installed, every target smoked,
    then a step a target, the published ones first."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    asked = ["--ref", "abc", "--stages", "raw-sources"]
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    assert [s.split()[0] for s in steps] == [
        "setup",
        "odbc",
        "smoke-raw-sources",
        "raw-mysql",
        "raw-pg-engine",
        "raw-sqlserver",
        "raw-oracle",
    ]
    smoke = steps[2].split()
    assert smoke[:4] == ["smoke-raw-sources", "bench", "raw_sources.py", "smoke-raw-sources"]
    smoked = [smoke[n + 1] for n, a in enumerate(smoke) if a == "--target"]
    assert sorted(smoked) == sorted(rs.TARGETS)
    assert steps[3] == "raw-mysql bench raw_sources.py raw-mysql --target mysql"


def test_no_figure_of_sql_server_or_oracle_is_kept_in_the_results() -> None:
    """Their licences restrict publishing a benchmark's figures: the run's internal targets have
    no file under results/, and no results page names their tables."""
    assert rs.INTERNAL == {"sqlserver", "oracle"}
    kept = [p for p in RESULTS.rglob("*") if any(t in p.name for t in rs.INTERNAL)]
    assert kept == []
    for page in RESULTS.glob("raw-database-sources-*.md"):
        text = page.read_text()
        for target in rs.INTERNAL:
            assert f"trips_{target}" not in text


def test_a_run_of_some_targets_smokes_and_runs_only_those(tmp_path: Path) -> None:
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    asked = ["--ref", "abc", "--stages", "raw-sources", "--targets", "pg-engine oracle"]
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    assert [s.split()[0] for s in steps] == [
        "setup",
        "odbc",
        "smoke-raw-sources",
        "raw-pg-engine",
        "raw-oracle",
    ]
    assert steps[2].count("--target") == 2


def test_the_engine_s_postgresql_listens_inside_on_its_published_port() -> None:
    """The engine's foreign servers run inside PostgreSQL and dial the source's host address:
    PostgreSQL must listen there on the port the host reaches it by."""
    stack = rs._stack_class().__new__(rs._stack_class())
    stack.ports = {"postgresql": 21100}
    services = {
        "postgresql": {
            "ports": ["127.0.0.1:21100:5432"],
            "environment": {"POSTGRES_DB": "provisa_bench"},
            "command": ["postgres", "-c", "jit=off"],
        }
    }
    stack.adjust_services(services)
    pg = services["postgresql"]
    assert pg["ports"] == ["127.0.0.1:21100:21100"]
    assert pg["environment"]["PGPORT"] == "21100"
    assert pg["command"][-2:] == ["-c", "port=21100"]


def test_a_kept_result_reads_compressed_or_plain(tmp_path: Path) -> None:
    import lzma

    result = {"settings": {"target": "mysql"}, "steps": [{"took_ms": [0.5, 0.75]}]}
    plain, packed = tmp_path / "raw.json", tmp_path / "raw.json.xz"
    plain.write_text(json.dumps(result))
    packed.write_bytes(lzma.compress(json.dumps(result).encode()))
    assert rs.read_result(plain) == result
    assert rs.read_result(packed) == result


def test_an_audited_text_loses_its_terminating_nul_only() -> None:
    assert rs._unterminated("SELECT 1\x00") == "SELECT 1"
    assert rs._unterminated("SELECT ' '") == "SELECT ' '"
    with pytest.raises(RuntimeError, match="without its text"):
        rs._unterminated(None)


def test_a_stalled_worker_is_reported_with_what_each_process_is_doing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    import warm_workers as ww

    ran = types.SimpleNamespace(stdout="LISTEN 3 4096 127.0.0.1:21107\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran)
    told = ww.doing(frozenset({os.getpid()}))
    assert told.startswith(f"{os.getpid()} ")
    assert "threads" in told
    assert told.endswith("LISTEN 3 4096 127.0.0.1:21107\n")


def _ordered_client(n: int, spec: dict, go: Any, said: Any) -> None:
    import time

    here = Path(spec["dir"])
    if n == 0:
        time.sleep(0.3)  # the first is slow to connect: the next must wait for it
    if n and not (here / str(n - 1)).exists() or n == spec.get("fails"):
        said.put(("failed", n, "connected before the one ahead of it"))
        return
    (here / str(n)).touch()
    said.put(("connected", n, None))
    go.wait()


def test_the_clients_connect_one_after_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Oracle's listener refuses a burst of new sessions: each client connects once the one
    before it has."""
    monkeypatch.setattr(sc, "_client", _ordered_client)
    assert sc.run({"clients": 8, "dir": str(tmp_path)}) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(str(n) for n in range(8))
    assert sc.run({"clients": 8, "dir": str(tmp_path / "x"), "fails": 0}) == 1
    assert "client 0 could not connect" in capsys.readouterr().out
