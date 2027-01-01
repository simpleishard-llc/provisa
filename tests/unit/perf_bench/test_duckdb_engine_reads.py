# Copyright (c) 2026 Kenneth Stott
# Canary: 86e7efd1-fa48-4e5e-923f-817617eb73ce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The parts of ``tests/perf/duckdb_engine_reads.py`` that decide its figures (REQ-2404): a profile
read into steps, a step's cost, the best of a cell's rounds, the medians and percentiles, the CPU of
each kind of thread, and the checks that answers are whole and equal. Made-up inputs, each result
worked out by hand; no server of the product and no DuckDB engine of it."""

# Requirements: REQ-2404

from __future__ import annotations

import argparse
import contextlib
import datetime
import decimal
import itertools
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest

from tests.perf import duckdb_engine_reads as reads

# --- a profile read into steps ---------------------------------------------------------------

REQUEST = (
    "thread (71): provisa-request;Thread.run (threading.py:1012);"
    "_RequestThread._main (provisa/core/request_thread.py:247)"
)
PIPELINE = f"{REQUEST};_run_batch (provisa/pgwire/_pipeline.py:10)"
BIND = f"{PIPELINE};sql (duckdb/__init__.py:5)"
RUN = f"{PIPELINE};DuckDBPyRelation.to_arrow_table (duckdb/__init__.py:9)"
CLOSED = f"{PIPELINE};_close_cursor (provisa/federation/duckdb_runtime.py:7)"


def _raw(*stacks: tuple[str, int]) -> str:
    return "".join(f"{stack} {count}\n" for stack, count in stacks)


def test_a_sample_is_the_step_its_innermost_naming_frame_names() -> None:
    got = reads.steps(
        _raw(
            (BIND, 3),
            (RUN, 4),
            # A frame that names no step leaves the sample to the next one out.
            (f"{BIND};helper (somewhere/else.py:1)", 2),
            (PIPELINE, 1),
        )
    )
    assert got["samples"] == {"DuckDB: bind": 5, "DuckDB: run": 4, "the rest of the pipeline": 1}
    assert got["other"] == []


def test_a_whole_step_takes_what_runs_under_it() -> None:
    under = f"{PIPELINE};_on_instance (provisa/federation/duckdb_runtime.py:3)"
    got = reads.steps(_raw((f"{under};sql (duckdb/__init__.py:5)", 6)))
    assert got["samples"] == {"CREATE SCHEMA IF NOT EXISTS": 6}


def test_a_request_thread_waiting_for_its_next_request_is_in_no_step() -> None:
    waiting = f"{REQUEST};Queue.get (queue.py:171);Condition.wait (threading.py:355)"
    got = reads.steps(_raw((waiting, 50), (BIND, 2)))
    assert got["samples"] == {"DuckDB: bind": 2}
    assert got["threads"] == {"provisa-request": 52}


def test_a_stack_that_names_no_step_is_cut_short_and_shown() -> None:
    got = reads.steps(_raw(("thread (71): provisa-request;a (x.py:1);b (y.py:2)", 7)))
    assert got["samples"] == {"cut short": 7}
    # py-spy may read no frame at all of a thread at work: a waiting one is seen in its ``_main``.
    assert reads.steps(_raw(("thread (71): provisa-request", 4)))["samples"] == {"cut short": 4}
    assert got["other"] == [("b (y.py:2) < a (x.py:1) < thread (71): provisa-request", 7)]


def test_other_threads_are_counted_by_name_and_in_no_step() -> None:
    got = reads.steps(
        _raw(
            ("thread (8): provisa-bg-1;sql (duckdb/__init__.py:5)", 2),
            ("thread (9): provisa-bg-2;sql (duckdb/__init__.py:5)", 3),
        )
    )
    assert got == {"samples": {}, "threads": {"provisa-bg": 5}, "other": []}


# --- a step's cost, and the best of a cell's rounds --------------------------------------------


def _round(server_cpu_ms: float, p50_ms: float, request_ms: float, **more: Any) -> dict[str, Any]:
    spent = {"provisa-request": request_ms, "ended": 1.0, "MainThread": 0.5, "native: x": 0.04}
    return {
        "part": "matrix",
        "by": "python",
        "server": "duckdb",
        "shape": "table",
        "protocol": "graphql",
        "rows": 1,
        "connections": 1,
        "rps": 500.0,
        "p50_ms": p50_ms,
        "server_cpu_ms": server_cpu_ms,
        "thread_ms": spent,
        **more,
    }


def _tabled(tmp_path: Path, given: list[dict], results: list[dict], clients: int = 1) -> dict:
    stacks = {
        "cpu": _raw((BIND, 1), (RUN, 3)),
        "time": _raw((BIND, 2), (RUN, 6), (CLOSED, 2)),
        "gil": _raw((BIND, 1), (RUN, 1)),
    }
    for kind, raw in stacks.items():
        (tmp_path / f"table-graphql-1-{clients}-{kind}.raw").write_text(raw)
    lines = tmp_path / "given.jsonl"
    lines.write_text("".join(json.dumps(row) + "\n" for row in given))
    reads.table(argparse.Namespace(out=tmp_path, given=[lines]), results)
    (made,) = [row for row in results if row["part"] == "table"]
    return made


def test_the_round_with_the_least_cpu_is_the_cells_with_all_its_own_figures(tmp_path: Path) -> None:
    given = [
        _round(12.0, 3.0, 10.0),
        _round(9.0, 5.0, 7.0),
        _round(1.0, 0.1, 0.5, server="pg-engine"),
    ]
    made = _tabled(tmp_path, given, [_round(10.0, 4.0, 8.0)])
    assert (made["server_cpu_ms"], made["p50_ms"]) == (9.0, 5.0)
    assert made["request_cpu_ms"] == 8.0  # 7 on request threads that live, 1 on ended ones


def test_a_step_costs_its_share_of_the_samples(tmp_path: Path) -> None:
    """8 ms of CPU over 4 samples, 5 ms held over 10. The step no CPU sample fell in was held too."""
    steps = _tabled(tmp_path, [_round(9.0, 5.0, 7.0)], [])["steps"]
    assert steps == {
        "DuckDB: bind": {"cpu_ms": 2.0, "held_ms": 1.0, "gil_to_cpu": 1.0},
        "DuckDB: run": {"cpu_ms": 6.0, "held_ms": 3.0, "gil_to_cpu": 0.33},
        "cursor closed": {"cpu_ms": 0.0, "held_ms": 1.0, "gil_to_cpu": None},
    }


def test_sixteen_connections_hold_four_threads(tmp_path: Path) -> None:
    """Four threads answering 500 a second hold one 8 ms a request."""
    made = _tabled(tmp_path, [_round(9.0, 30.0, 7.0, connections=16)], [], clients=16)
    held = {step: cost["held_ms"] for step, cost in made["steps"].items()}
    assert held == {"DuckDB: bind": 1.6, "DuckDB: run": 4.8, "cursor closed": 1.6}


def test_cpu_off_the_request_threads_is_not_counted_with_theirs(tmp_path: Path) -> None:
    assert _tabled(tmp_path, [_round(9.0, 5.0, 7.0)], [])["off"] == {"MainThread": 0.5}


# --- the CPU of each kind of thread ------------------------------------------------------------


def test_a_windows_cpu_is_split_by_kind_of_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four requests: 24 ms on two request threads, 8 ms on a native one, and of the process's own
    10 ms a request the 2 left are of threads that ended."""
    taken = iter(
        [
            {1: ("python", 1.0), 2: ("python", 2.0), 9: ("python", 5.0)},
            {
                1: ("python", 1.02),
                2: ("python", 2.004),
                9: ("python", 5.005),
                10: ("python", 0.003),
            },
        ]
    )

    def step(*args: Any) -> dict[str, Any]:
        cpu = args[8]
        cpu["server"]()
        cpu["server"]()
        used = {"server": 10.0, "pg": 1.0, "host": 3000.0}
        return {
            "errors": 0,
            "timeouts": 0,
            "requests": 4,
            "rps": 2.0,
            "cpu_ms_per_request": used,
        }

    monkeypatch.setattr(reads, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(reads, "thread_cpu", lambda pid: next(taken))
    monkeypatch.setattr(reads, "process_cpu", lambda pid: lambda: 0.0)
    monkeypatch.setattr(reads, "family_cpu", lambda pid: lambda: 0.0)
    monkeypatch.setattr(reads, "on_cpus", lambda cpus: contextlib.nullcontext())
    named = {"1": "provisa-request_0", "2": "provisa-request_1"}
    monkeypatch.setattr(reads, "seen", lambda boot: {"threads": named})
    load = object.__new__(reads.Load)
    load._loadgen, load._binary, load.pg = SimpleNamespace(step=step), Path("none"), 0
    boot = SimpleNamespace(ports={"http": 1}, worker_pids=lambda: [7])
    row = load.step(boot, ("/data/sql", {}, {}), 1, 2.0)
    assert row["thread_ms"] == pytest.approx(
        {"provisa-request": 6.0, "native: python": 2.0, "ended": 2.0}
    )
    assert row["busy"] == 6.0  # 3 CPU seconds a request, two requests a second
    assert row["cpu_ms_per_request"] == {"server": 10.0, "pg": 1.0}


# --- medians and percentiles -------------------------------------------------------------------


def test_the_servers_phases_are_each_ones_median(monkeypatch: pytest.MonkeyPatch) -> None:
    n = itertools.count(1)

    def answer(_boot: Any, _request: Any) -> dict[str, Any]:
        at = next(n)
        return {"extensions": {"timings": {"plan": at, "run": 100 if at > 20 else 2}}}

    monkeypatch.setattr(reads, "answer", answer)
    assert reads.phases(None, ("", {}, {})) == {"plan": 15.5, "run": 2}


class _Timed:
    """Answers whose timings, and with ``growing`` whose data too, change in width."""

    def __init__(self, growing: bool) -> None:
        n = itertools.count()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                wide = "7" * (1 + next(n) % 5)
                data = wide if growing else "1"
                body = f'{{"data":{{"n":{data}}},"extensions":{{"timings":{wide}}}}}'.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None: ...

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/data/graphql"


def test_the_load_generators_percentiles_and_its_check_of_an_answers_length(tmp_path: Path) -> None:
    """The p-th percentile of n answers is the one at place p% of n, rounded up; an answer is held to
    the first one's length without its timings."""
    loadgen, binary = reads.build_loadgen(tmp_path)
    for growing in (False, True):
        server = _Timed(growing)
        sent = [loadgen.Sent(loadgen.request_bytes(server.url, {"query": "{n}"}, {}))]
        row, answers = loadgen.play(binary, server.url, sent, 1, 0.0, 0.5, {}, samples=True)
        server.httpd.shutdown()
        server.httpd.server_close()
        if growing:
            assert row["errors"] > 0
            continue
        assert row["errors"] == 0 and len(answers) == row["requests"] > 10
        took = sorted(ms for _, ms, _, _ in answers)
        for name, share in (("p50_ms", 50), ("p99_ms", 99)):
            assert row[name] == pytest.approx(took[math.ceil(len(took) * share / 100) - 1])


# --- the answers are whole and equal -----------------------------------------------------------


@pytest.mark.parametrize(
    ("server", "python", "runs", "by"),
    [
        ("duckdb", True, "engine", "python"),
        ("duckdb", False, "engine and adapter", "adapter"),
        ("pg-engine", False, "adapter", "adapter"),
        ("pg-engine", True, "nothing seen", "python"),
    ],
)
def test_an_answer_is_named_by_what_ran_it_and_its_rows_are_counted(
    monkeypatch: pytest.MonkeyPatch, server: str, python: bool, runs: str, by: str
) -> None:
    counts = {"engine": 0, "adapter": 0, "nothing seen": 0}
    body = {"data": {"trips": [{"id": n} for n in range(100)]}}

    def answer(_boot: Any, _request: Any) -> dict[str, Any]:
        for ran in runs.split(" and "):
            counts[ran] += 1
        return body

    monkeypatch.setattr(reads, "seen", lambda boot: dict(counts))
    monkeypatch.setattr(reads, "answer", answer)
    told = reads.checked(None, server, "table", "graphql", 100, python)
    assert told == (body["data"], by)
    body["data"]["trips"].pop()
    with pytest.raises(RuntimeError, match="99 rows"):
        reads.checked(None, server, "table", "graphql", 100, python)


@pytest.mark.parametrize(
    ("other", "differs"),
    [
        ({"trips": [{"shared": True, "fare": 1.5}]}, False),
        ({"trips": [{"shared": True, "fare": 1.25}]}, True),
        ({"trips": [{"shared": 1, "fare": 1.5}]}, True),  # what Python calls equal to true
    ],
)
def test_servers_that_answer_otherwise_are_said(
    monkeypatch: pytest.MonkeyPatch, other: dict, differs: bool
) -> None:
    first = {"trips": [{"shared": True, "fare": 1.5}]}

    def checked(_boot: Any, server: str, *asked: Any) -> tuple[Any, str]:
        python = asked[-1]
        told = first if server == "duckdb" else other
        return told, "python" if python else "adapter"

    monkeypatch.setattr(reads, "checked", checked)
    monkeypatch.setattr(reads, "quiet", lambda boot: None)
    monkeypatch.setattr(reads, "phases", lambda boot, request: None)
    row = {"connections": 1, "rps": 1.0, "p50_ms": 1.0, "p99_ms": 1.0, "requests": 1, "busy": 1.0}
    load = SimpleNamespace(step=lambda *_: {**row, "cpu_ms_per_request": {"server": 1.0}})
    results: list[dict[str, Any]] = []
    args = argparse.Namespace(rounds=1, only=["table/graphql/1"], window=1.0)
    reads.matrix({"duckdb": None, "pg-engine": None}, load, args, results)  # type: ignore[arg-type]
    timed = [(r["server"], r["by"]) for r in results if r["part"] == "matrix"]
    each = [(server, by) for server in ("duckdb", "pg-engine") for by in ("adapter", "python")]
    assert timed == [way for way in each for _ in reads.CLIENTS]
    said = [r["server"] for r in results if r["part"] == "differs"]
    assert said == (["pg-engine", "pg-engine"] if differs else [])


def test_a_python_answers_cells_are_written_as_the_rust_drivers() -> None:
    digits = "123456789012345678901234567890123456"
    second = datetime.datetime(1970, 1, 1, 0, 0, 1, tzinfo=datetime.UTC)
    table = pa.table(
        {
            "n": pa.array([7, None], pa.int64()),
            "b": pa.array([True, False]),
            "d": pa.array([1.5, -0.0], pa.float64()),
            "m": pa.array([decimal.Decimal(f"{digits}.78"), None], pa.decimal128(38, 2)),
            "t": pa.array([second, None], pa.timestamp("us", "UTC")),
            "s": pa.array(["a", ""]),
        }
    )
    assert reads._cells(table).splitlines() == [
        "|7|~",
        "|1|0",
        "|3ff8000000000000|8000000000000000",
        f"|{digits}78|~",
        "|1000000|~",
        "|a|",
    ]


class _Rust:
    def __init__(self, rows: int, cells: str, run: Any) -> None:
        self.run = run
        self._said = rows, cells

    def answer(self, _sql: str, _value: int | None) -> tuple[int, str]:
        return self._said


def _asked(monkeypatch: pytest.MonkeyPatch, con: Any, rust: _Rust, seconds: float) -> dict:
    sql = "SELECT n FROM range(5) r(n) WHERE n <= $1 ORDER BY n"
    monkeypatch.setattr(reads, "_runtime", [SimpleNamespace(_con=con)])
    monkeypatch.setattr(reads, "_ran", [(sql, [1])])
    monkeypatch.setattr(reads, "_driver", [rust])
    return reads._ablation({"threads": [1], "seconds": seconds})


def test_two_drivers_answers_are_held_equal(monkeypatch: pytest.MonkeyPatch) -> None:
    import duckdb

    def run(*_: Any) -> list[float]:
        return [9.0, 1.0, 2.0]

    with duckdb.connect() as con:
        said = _asked(monkeypatch, con, _Rust(2, "|0|1\n", run), 0.01)
        assert said["answered"] == 2
        rust = [way for way in said["ways"] if way["way"].startswith("rust")]
        assert [(way["p50_ms"], way["calls"]) for way in rust] == [(2.0, 3)] * 2
        for rows, cells in ((2, "|0|2\n"), (3, "|0|1\n")):
            with pytest.raises(RuntimeError, match="the two drivers' answers differ"):
                _asked(monkeypatch, con, _Rust(rows, cells, run), 0.01)


def test_only_the_calls_that_are_counted_are_timed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each call takes 100 ms: a window of 250 ms holds three, ten a second, 100 ms of CPU each. The
    call that warms a thread up before the window is in neither figure."""
    now = [0.0]

    class Con:
        """DuckDB's connection, cursor and relation in one."""

        description = [("n", "BIGINT")]

        def cursor(self) -> Con:
            return self

        def execute(self, _sql: str) -> Con:
            return self

        def sql(self, _sql: str, params: Any) -> Con:
            return self

        def close(self) -> None: ...

        def to_arrow_table(self) -> pa.Table:
            now[0] += 0.1
            return pa.table({"n": pa.array([0, 1], pa.int64())})

    def run(*_: Any) -> list[float]:
        now[0] += 0.3
        return [100.0] * 3

    clock = SimpleNamespace(perf_counter=lambda: now[0], process_time=lambda: now[0])
    monkeypatch.setattr(reads, "time", clock)
    for way in _asked(monkeypatch, Con(), _Rust(2, "|0|1\n", run), 0.25)["ways"]:
        assert way["calls"] == 3, way
        figures = [way[k] for k in ("p50_ms", "a_second", "cpu_ms")]
        assert figures == pytest.approx([100.0, 10.0, 100.0]), way
