# Copyright (c) 2026 Kenneth Stott
# Canary: 8f3a2d61-7c4e-4b19-a0d5-2e6b9c1f7a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The raw-database comparison's pieces that need no stack (REQ-2396): Provisa's statement as a
pgbench script, pgbench's log read over a window, the rows of both sides, and the tables."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))
RESULTS = BENCH / "results"

import raw_bench as rb  # noqa: E402
import statements as st  # noqa: E402

COLUMNS = ("trip_id", "fare_amount")


def test_statement_becomes_a_prepared_pgbench_script_with_its_values() -> None:
    sent = [
        st.Statement(
            'SELECT "t"."trip_id", CAST(NULL AS NUMERIC) AS "fare_amount"\nFROM "public"."taxi_trips"'
            ' AS "t" WHERE "t"."payment_type" = $2::int ORDER BY 1 LIMIT $1',
            ("100", "1"),
            True,
        )
    ]
    script, defines = rb.pgbench_script(sent)
    assert script == (
        'SELECT "t"."trip_id", CAST(NULL AS NUMERIC) AS "fare_amount" FROM "public"."taxi_trips"'
        ' AS "t" WHERE "t"."payment_type" = :s0p2::int ORDER BY 1 LIMIT :s0p1;\n'
    )
    assert defines == {"s0p1": "100", "s0p2": "1"}


def test_every_statement_of_a_request_keeps_its_own_values() -> None:
    script, defines = rb.pgbench_script(
        [st.Statement("BEGIN"), st.Statement("SELECT $1, $10", tuple(str(n) for n in range(10)))]
    )
    assert script.splitlines() == ["BEGIN;", "SELECT :s1p1, :s1p10;"]
    assert defines == {"s1p1": "0", "s1p10": "9"}


def test_a_statement_pgbench_cannot_send_unchanged_is_refused() -> None:
    with pytest.raises(ValueError, match="NULL"):
        rb.pgbench_script([st.Statement("SELECT $1", (None,))])
    with pytest.raises(ValueError, match="colon"):
        rb.pgbench_script([st.Statement("SELECT 'a:b'")])
    with pytest.raises(ValueError, match="values were bound"):
        rb.pgbench_script([st.Statement("SELECT $2", ("1",))])


def test_pgbench_runs_prepared_on_the_harness_cores_with_a_connection_a_client() -> None:
    command = rb.pgbench_command(
        "pg:16",
        "raw-x",
        Path("/w"),
        "8,9",
        5432,
        64,
        6,
        9.6,
        {"s0p2": "b", "s0p1": "a"},
        "prepared",
        "provisa_bench",
    )
    assert command[command.index("--cpuset-cpus") + 1] == "8,9"
    assert command[command.index("-M") + 1] == "prepared"
    assert command[command.index("-c") + 1] == "64"
    assert command[command.index("-j") + 1] == "6"
    assert command[command.index("-T") + 1] == "10"
    assert command[-5:] == ["-D", "s0p1=a", "-D", "s0p2=b", "provisa_bench"]


def _log(*ends: tuple[float, str]) -> list[str]:
    return [
        f"0 {n} {took} 0 {int(at)} {round((at % 1) * 1e6)}" for n, (at, took) in enumerate(ends)
    ]


def test_the_window_holds_the_transactions_that_ended_in_it() -> None:
    lines = _log(
        (99.5, "9000"),
        (100.2, "1000"),
        (100.4, "3000"),
        (100.6, "failed"),
        (100.8, "2000"),
        (101.5, "9000"),
    )
    got = rb.window_figures(lines, 100.0, 101.0)
    assert got["requests"] == 3
    assert got["took_ms"] == [1.0, 2.0, 3.0]
    assert got["errors"] == 1
    assert got["p50_ms"] == 2.0
    assert got["p95_ms"] == 3.0
    assert got["window_s"] == pytest.approx(1.0)


def test_a_log_that_does_not_cover_the_window_is_refused() -> None:
    with pytest.raises(RuntimeError, match="not over"):
        rb.window_figures(_log((100.2, "1000"), (101.5, "1000")), 100.0, 101.0)
    with pytest.raises(RuntimeError, match="not over"):
        rb.window_figures(_log((99.2, "1000"), (100.5, "1000")), 100.0, 101.0)


def test_pgbench_errors_count_aborted_clients_and_failed_transactions() -> None:
    said = (
        "pgbench: error: client 3 aborted in command 0 (SQL) of script 0\n"
        "client 3 aborted in command 0 (SQL) of script 0; ERROR\n"
        "number of failed transactions: 2 (0.1%)\n"
    )
    assert rb.pgbench_errors(said) == 3
    assert rb.pgbench_errors("number of failed transactions: 0 (0.000%)\n") == 0


def test_the_raw_rows_are_read_by_column_name_or_field_name() -> None:
    assert rb.row_dicts(["fare_amount", "trip_id"], [("1.50", "7")], COLUMNS) == [
        {"trip_id": "7", "fare_amount": "1.50"}
    ]
    assert rb.row_dicts(["tripId", "fareAmount"], [("7", None)], COLUMNS) == [
        {"trip_id": "7", "fare_amount": None}
    ]
    with pytest.raises(ValueError, match="no column 'fare_amount'"):
        rb.row_dicts(["trip_id"], [("7",)], COLUMNS)


def test_rows_postgresql_wrote_as_one_json_list_are_read_from_it() -> None:
    text = '[{"tripId": 7, "fareAmount": null}, {"tripId": 8, "fareAmount": "2.00"}]'
    assert rb.row_dicts(["_value"], [(text,)], COLUMNS) == [
        {"trip_id": 7, "fare_amount": None},
        {"trip_id": 8, "fare_amount": "2.00"},
    ]


def _step(side: str, clients: int, p50: float, rps: float, **more: Any) -> dict[str, Any]:
    cpu = {"client": 0.1, "postgresql": 0.2} | ({"provisa": 0.3} if side == rb.PROVISA else {})
    return {
        "side": side,
        "role": "unrestricted",
        "rows": 100,
        "connections": clients,
        "p50_ms": p50,
        "p95_ms": p50 * 2,
        "rps": rps,
        "errors": 0,
        "timeouts": 0,
        "cpu_ms_per_request": cpu,
        "limited_by": [],
        # every request took the step's p50: the rounds alone make the margin of error
        "took_ms": [p50] * 20,
    } | more


def test_at_one_client_the_difference_is_added_time_and_under_load_it_holds_queueing() -> None:
    alone = rb.difference(_step(rb.RAW, 1, 0.2, 5000), _step(rb.PROVISA, 1, 0.7, 1400))
    assert alone["kind"] == "added time"
    assert alone["p50_ms"] == pytest.approx(0.5)
    assert alone["rps_share"] == pytest.approx(0.28)
    loaded = rb.difference(_step(rb.RAW, 16, 1.0, 16000), _step(rb.PROVISA, 16, 4.0, 4000))
    assert "queueing" in loaded["kind"]
    with pytest.raises(ValueError):
        rb.difference(_step(rb.RAW, 1, 1, 1), _step(rb.PROVISA, 16, 1, 1))


def _result() -> dict[str, Any]:
    steps = []
    for again, (raw50, prov50) in enumerate([(0.2, 0.6), (0.3, 0.9), (0.25, 1.4)]):
        steps += [
            _step(rb.RAW, 1, raw50, 4000, round=again),
            _step(rb.PROVISA, 1, prov50, 1200, round=again),
            _step(rb.RAW, 16, 1.0, 16000, round=again),
            _step(rb.PROVISA, 16, 3.0, 5000, round=again, errors=1, limited_by=["provisa"]),
        ]
    return {"steps": steps, "checks": [{"same": True}, {"same": True}]}


def test_rounds_are_summed_up_by_their_median_with_the_range_beside_it() -> None:
    (alone, loaded) = rb.cells(_result())
    assert alone["clients"] == 1
    assert alone[rb.RAW]["p50_ms"] == 0.25
    assert alone[rb.PROVISA]["p50_ms"] == 0.9
    assert alone[rb.PROVISA]["p50_ms_range"] == [0.6, 1.4]
    assert alone["difference"]["p50_ms"] == pytest.approx(0.65)
    assert loaded[rb.PROVISA]["errors"] == 3
    assert loaded[rb.PROVISA]["limited_by"] == ["provisa"]


def test_passthrough_is_time_added_at_one_client_and_throughput_is_its_own_finding() -> None:
    """Maintainer 2026-12-15: "close to passthrough" means Provisa adds less than 1 ms to a
    request; it is not a throughput claim. The share under load and the CPU per request are
    reported beside it, never as its verdict."""
    got = rb.claims(_result())
    passthrough = got["passthrough"]
    assert passthrough["cells_at_one_client"] == 1
    assert passthrough["added_p50_under_1ms"] == 1
    assert passthrough["added_p95_under_1ms"] == 0  # 1.8 - 0.5
    assert passthrough["added_p95_ms"] == [1.3]
    assert set(passthrough) == {
        "cells_at_one_client",
        "added_p50_under_1ms",
        "added_p95_under_1ms",
        "added_p50_ms",
        "added_p95_ms",
    }
    throughput = got["throughput"]
    assert throughput["rps_share_under_load"] == [5000 / 16000, 5000 / 16000]
    assert throughput["provisa_cpu_per_raw_postgresql_cpu"] == pytest.approx([1.5, 1.5])
    assert got["same_rows"] is True
    assert got["errors"] == 3


def test_the_published_verdict_is_the_passthrough_claim_on_the_run_s_own_figures() -> None:
    result = json.loads((RESULTS / "raw-database" / "2026-12-15" / "raw.json").read_text())
    passthrough = rb.claims(result)["passthrough"]
    assert (passthrough["added_p50_under_1ms"], passthrough["added_p95_under_1ms"]) == (6, 4)
    text = (RESULTS / "raw-database-2026-12-15.md").read_text()
    verdicts = text.split("## Which claims the numbers carry")[1].split("## What was run")[0]
    assert "passthrough part does not" not in verdicts
    assert "Close to passthrough" in verdicts
    assert "at the median in all 6 cases" in verdicts
    assert "at the 95th percentile in 4 of 6" in verdicts
    assert "not a throughput claim" in verdicts
    assert "not perceptible" in verdicts
    assert "only for high-throughput deployments" in verdicts


def test_the_table_names_queueing_under_load_and_shows_every_part_s_cpu() -> None:
    lines = rb.table(_result(), "unrestricted")
    assert len(lines) == 4
    assert "(added)" in lines[2]
    assert "queueing included" in lines[3]
    assert "| 0.100, 0.200 | 0.100, 0.300, 0.200 |" in lines[2]
    assert lines[3].endswith("| -; provisa |")


def test_the_table_prints_each_difference_with_its_interval_and_verdict() -> None:
    lines = rb.table(_result(), "unrestricted")
    assert "| Provisa less raw p50 ms [95%] |" in lines[0]
    assert "| Provisa less raw req/s [95%] |" in lines[0]
    # one client: 0.6, 0.9 and 1.4 ms against 0.2, 0.3 and 0.25 over three rounds
    assert "| +0.65 [+0.30, +1.20] behind |" in lines[2]
    assert "| -2,800 [-2,800, -2,800] behind |" in lines[2]
    assert "| +2.00 [+2.00, +2.00] behind |" in lines[3]


def test_a_difference_within_five_percent_of_raw_over_three_rounds_is_a_tie() -> None:
    steps = []
    rounds = [((1.0, 1000), (1.01, 995)), ((1.02, 1010), (0.99, 1005)), ((0.98, 990), (1.0, 1000))]
    for again, (raw, provisa) in enumerate(rounds):
        steps += [
            _step(rb.RAW, 1, *raw, round=again),
            _step(rb.PROVISA, 1, *provisa, round=again),
        ]
    (cell,) = rb.cells({"steps": steps, "checks": []})
    margins = rb.margins(cell)
    assert {n: m.verdict for n, m in margins.items()} == {"p50": "tie", "rps": "tie"}
    assert rb.verdict_counts({"steps": steps, "checks": []}) == {
        "p50": {"tie": 1},
        "rps": {"tie": 1},
    }


def test_two_rounds_are_undecided_and_a_step_without_its_requests_is_refused() -> None:
    two = [
        _step(side, 1, p50, rps, round=again)
        for again in range(2)
        for side, p50, rps in ((rb.RAW, 1.0, 1000), (rb.PROVISA, 3.0, 300))
    ]
    (cell,) = rb.cells({"steps": two, "checks": []})
    assert {m.verdict for m in rb.margins(cell).values()} == {"undecided"}
    for step in two:
        del step["took_ms"]
    (cell,) = rb.cells({"steps": two, "checks": []})
    with pytest.raises(ValueError, match="took_ms"):
        rb.margins(cell)


def test_the_raw_comparison_is_a_stage_of_the_timed_run(tmp_path: Path) -> None:
    """``timing.sh --stages raw``: one VM whose job smokes the comparison, then runs it whole."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", "raw"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    assert [s.split()[0] for s in steps] == ["setup", "smoke-raw", "raw"]
    assert steps[1].startswith("smoke-raw bench raw_bench.py smoke-raw ")
    assert steps[2] == "raw bench raw_bench.py raw"


def test_postgresql_has_room_for_pgbench_beside_provisa_s_open_connections() -> None:
    """Provisa's four workers held 133 connections; 64 pgbench clients more passed the bench's
    200 and pgbench ended before its window."""
    settings = rb.postgresql_settings()
    assert set(st.SETTINGS) <= set(settings)
    (limit,) = [s for s in settings if s.startswith("max_connections=")]
    assert int(limit.split("=")[1]) >= 133 + 64 + 20


def test_a_statement_of_several_commands_is_one_compound_pgbench_statement() -> None:
    """psycopg2 sends a statement and its settings as one query; pgbench sends it as one too."""
    script, defines = rb.pgbench_script(
        [st.Statement("SET statement_timeout = 30000; SELECT 'a;b' AS \"c;d\" LIMIT 1;")]
    )
    assert script == "SET statement_timeout = 30000 \\; SELECT 'a;b' AS \"c;d\" LIMIT 1;\n"
    assert defines == {}
    with pytest.raises(ValueError, match="2 commands"):
        rb.pgbench_script([st.Statement("SET x = 1; SELECT $1", ("1",), True)])


def test_the_answer_is_every_result_holding_the_form_s_columns() -> None:
    """A cursor's fetches each hold part of the answer; a pool's reset after the read is not."""
    results = [
        (["trip_id", "vendorId"], [("1", "2")]),
        (["trip_id", "vendorId"], [("3", "4")]),
        (["trip_id", "vendorId"], []),
        (["pg_advisory_unlock_all"], [("",)]),
    ]
    assert rb.answer_rows(results, ["trip_id", "vendor_id"]) == [
        {"trip_id": "1", "vendor_id": "2"},
        {"trip_id": "3", "vendor_id": "4"},
    ]
    with pytest.raises(ValueError, match="no result holds"):
        rb.answer_rows(results[3:], ["trip_id"])
