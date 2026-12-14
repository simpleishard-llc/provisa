# Copyright (c) 2026 Kenneth Stott
# Canary: 3744f49a-8dac-4650-9f66-b2bfa6aee1d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A request taken apart: whose CPU each sample is, the verdict on each Python step, and steps that
add up to what the request took."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_paths as np  # noqa: E402

PERF = """
# comment
    40|provisa-http|_encoders.cpython-312-x86_64-linux-gnu.so|[.] <json_encoder::nest::Tree>::cell
    10|provisa-http|_encoders.cpython-312-x86_64-linux-gnu.so|[.] <ops_http_graphql::run::Running>::next
    10|provisa-http|libpq-2be5f14a.so.5.18|[.] PQgetvalue
    10|provisa-http|libc.so.6|[.] malloc
    10|provisa-http|[kernel.kallsyms]|[k] tcp_sendmsg
    20|python|python3.12|[.] _PyEval_EvalFrameDefault
"""
COMPILING = "run (asyncio/runners.py:118);_handle_query (provisa/api/data/endpoint.py:1440);build (provisa/compiler/sql_gen.py:500)"


def test_each_sample_has_its_step_and_language() -> None:
    spied = np.read_spy([f"{COMPILING} 30", "idle (asyncio/runners.py:118) 10"])
    got = np.shares(np.read_perf(PERF.splitlines()), spied)
    assert got[np.JSON_STEP, np.RUST] == pytest.approx(0.4)
    assert got[np.ADAPTER_STEP, np.RUST] == pytest.approx(0.1)
    assert got[np.ROWS_STEP, np.C] == pytest.approx(0.1)
    assert got[np.KERNEL_STEP, np.LINUX] == pytest.approx(0.1)
    compile_step = np.python_step(COMPILING)
    assert compile_step is not None and compile_step.compiled_as == "C (mypyc)"
    assert got[compile_step.step, np.PYTHON] == pytest.approx(0.15)
    assert sum(got.values()) == pytest.approx(1.0)


def test_python_nobody_has_judged_is_named() -> None:
    (name,) = np.read_spy(["f (somewhere/new.py:3) 5"])
    assert name == f"{np.NO_VERDICT}: f (somewhere/new.py:3)"
    cpu = {"product": 1.0, "postgresql": 1.0}
    alone = {"mean_ms": 1.0, "prepared_mean_ms": 0.6}
    steps = np.breakdown(3.0, cpu, {(name, np.PYTHON): 1.0}, alone)
    assert np.missing(steps) == [f"{name}: no verdict on compiling it"]


def test_python_cpu_that_py_spy_did_not_see_is_an_error() -> None:
    with pytest.raises(ValueError, match="py-spy saw none"):
        np.shares(np.read_perf(PERF.splitlines()), {})


def test_the_steps_add_up_to_the_request() -> None:
    by_step = {(np.JSON_STEP, np.RUST): 0.75, (np.ROWS_STEP, np.C): 0.25}
    alone = {"mean_ms": 2.0, "prepared_mean_ms": 1.5}
    steps = np.breakdown(5.0, {"product": 1.0, "postgresql": 2.4}, by_step, alone)
    by = {s["step"]: s for s in steps}
    assert sum(s["ms"] for s in steps) == pytest.approx(5.0)
    assert by["parse and plan the statement"]["ms"] == pytest.approx(0.5)
    assert by["run the statement"]["cpu_ms"] == pytest.approx(1.8)
    assert by[np.WAITING]["ms"] == pytest.approx(2.0)
    assert np.missing(steps) == []


def test_every_python_step_says_what_it_can_become_and_why() -> None:
    for step in np.PYTHON_STEPS:
        assert step.compiled_as in ("Rust", "C (mypyc)", "nothing")
        assert step.cheaper and step.why


def test_long_answers_are_encoded_on_the_compiled_paths_helper_threads() -> None:
    encoding = np.Sampled("tokio-rt-worker", "_encoders.so", "<json_encoder::nest::Encoder>::x", 7)
    assert np.shares([encoding], {}) == {(np.JSON_STEP, np.RUST): 1.0}


def test_work_on_a_timer_is_background_whatever_it_runs() -> None:
    on_timer = "_run (provisa/scheduler/executor.py:121);_claim (provisa/federation/r.py:3)"
    looking = "_Serving._tend (provisa/api/http_graphql.py:2);_Serving._look (provisa/api/http_graphql.py:3);get (sqlalchemy/x.py:1)"
    settling = "_Serving._tend (provisa/api/http_graphql.py:2);_Serving._settle (provisa/api/http_graphql.py:3)"
    said = np.read_spy([f"{on_timer} 2", f"{looking} 1", f"{settling} 4"])
    assert said == {np.BACKGROUND: 3, np.SETTLING.step: 4}
    assert np.verdict(np.SETTLING.step) is not None


def test_the_tracer_py_spy_names_by_its_package_alone_is_background() -> None:
    step = np.python_step("ProxyTracer.start_as_current_span (trace/__init__.py:440)")
    assert step is not None and step.step == np.BACKGROUND


def test_a_stored_breakdown_is_read_by_the_tables_of_today() -> None:
    known = np.python_step("f (provisa/auth/middleware.py:9)")
    assert known is not None
    row = {
        "form": "mix",
        "mean_ms": 10.0,
        "cpu_ms_per_request": {"product": 3.0, "postgresql": 2.0},
        "steps": [
            {"step": known.step, "language": np.PYTHON, "ms": 1.0, "cpu_ms": 1.0, "saves_ms": 1.0},
            {
                "step": f"{np.NO_VERDICT}: g (provisa/auth/middleware.py:3)",
                "language": np.PYTHON,
                "ms": 2.0,
                "cpu_ms": 2.0,
                "saves_ms": 0.0,
                "verdict": None,
            },
            {"step": "run the statement", "language": np.POSTGRESQL, "ms": 50.0, "cpu_ms": 2.0},
            {"step": np.WAITING, "language": "", "ms": 0.0, "cpu_ms": 0.0},
        ],
    }
    said = {s["step"]: s["ms"] for s in np.settled(row, "mix")["steps"]}
    assert said == {known.step: 3.0, "run the statement": 2.0, np.WAITING: 5.0}
    other = {s["step"]: s["ms"] for s in np.settled(row | {"form": "x"}, "mix")["steps"]}
    assert other["run the statement"] == 50.0
