# Copyright (c) 2026 Kenneth Stott
# Canary: f5cb8d34-a2d6-4485-a647-3dc5966928f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The parts of the nested run that need no server: PostgreSQL's log, who served a window, the
table of flags, and the gates on rows."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_bench as nb  # noqa: E402
import nested_flags as fl  # noqa: E402
import nested_forms as nf  # noqa: E402
import serving  # noqa: E402
import statements as st  # noqa: E402


def _entry(message: str, detail: str | None = None, **more: str) -> str:
    held = {"dbname": "bench", "application_name": "", "session_id": "a.1", "message": message}
    held |= more
    return json.dumps(held | ({"detail": detail} if detail else {}))


def test_the_log_gives_each_statement_with_its_values() -> None:
    lines = [
        _entry("duration: 0.1 ms  parse s1: SELECT 1"),
        _entry(
            "duration: 0.2 ms  execute s1: SELECT $1, $2", "Parameters: $1 = 'it''s', $2 = NULL"
        ),
        _entry("duration: 0.2 ms  execute <unnamed>: SELECT 2"),
        _entry("duration: 0.2 ms  statement: BEGIN"),
        _entry("duration: 0.2 ms  statement: SELECT 3"),
        _entry("duration: 0.2 ms  statement: COMMIT"),
        _entry("duration: 0.2 ms  statement: SELECT 'mine'", application_name=st.MINE),
        _entry("duration: 0.2 ms  statement: SELECT 'control'", dbname="plane"),
    ]
    assert st.parsed(lines, "bench") == [
        st.Statement("SELECT $1, $2", ("it's", None), True),
        st.Statement("SELECT 2", (), False),
        st.Statement("BEGIN", (), False),
        st.Statement("SELECT 3", (), False),
        st.Statement("COMMIT", (), False),
    ]


def test_a_products_reads_of_its_own_tables_are_no_part_of_a_request() -> None:
    """Hasura polls its catalog in the database it serves, between and during requests; what opens
    or ends such a transaction may be all of it that falls in the window."""

    def ran(sql: str, session: str) -> str:
        return _entry(f"duration: 0.2 ms  statement: {sql}", session_id=session)

    lines = [
        ran("SELECT id FROM hdb_catalog.hdb_cron_events", "poll"),
        ran("COMMIT", "poll"),
        ran("SELECT 1", "asked"),
        ran("BEGIN ISOLATION LEVEL REPEATABLE READ ", "asked"),
        ran("SELECT 2", "other"),
        ran("SELECT version FROM hdb_catalog.hdb_metadata", "asked"),
        ran("COMMIT", "asked"),
        ran("SELECT 3", "asked"),
        ran("BEGIN ISOLATION LEVEL REPEATABLE READ ", "poll"),
    ]
    assert [s.sql for s in st.parsed(lines, "bench")] == ["SELECT 1", "SELECT 2", "SELECT 3"]


def test_a_value_the_statement_never_reads_is_given_a_type() -> None:
    assert st.parameter_types(st.Statement("SELECT $2", ("{}", "7"))) == [st.TEXT_OID, 0]


def _reading(**counts: int) -> dict:
    return {c: counts.get(c, 0) for c in serving.COUNTS} | {r: Counter() for r in serving.REASONS}


def test_a_window_is_told_apart_by_who_answered() -> None:
    after = _reading(rust=90, python=10, python_compiled=4)
    after["compiled_for"] = Counter({"new values of a known document: q": 4})
    window = serving.between(_reading(rust=10), after)
    assert (window["rust"], window["python_kept"], window["compiled"]) == (80, 6, 4)
    assert window["compiled_for"] == {"new values of a known document: q": 4}
    assert serving.said(window) == "Rust 88.9%, Python, kept plan 6.7%, compiled 4.4%"
    assert serving.said(serving.between(_reading(), _reading(rust=5))) == "Rust"


def test_a_process_that_serves_nothing_does_not_arm(tmp_path: Path) -> None:
    """The real probe in a real process: it answers on its socket, and is no worker."""
    env = os.environ | serving.environment(tmp_path)
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, env=env
    ) as proc:
        path = tmp_path / f"{proc.pid}.sock"
        deadline = time.monotonic() + 30
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        deadline = time.monotonic() + 5
        while True:
            try:
                said = serving.ask(path, "arm")
                break
            except (ConnectionRefusedError, socket.timeout):
                assert time.monotonic() < deadline
        assert said == {"armed": False}
        with pytest.raises(RuntimeError, match="0 of the server's 1 workers"):
            serving.Workers(tmp_path, [proc.pid], 1)
        assert proc.stdin is not None
        proc.stdin.close()


def _read(**more: object) -> dict[str, object]:
    return {f.probe: "same" for f in fl.FLAGS} | more


def test_a_difference_with_no_setting_says_so() -> None:
    shipped = {
        "provisa": _read(query_log="on", money='string "1.0"', encoding="none"),
        "hasura": _read(query_log="off", money="number 1.0", encoding="gzip"),
    }
    matched = _read(query_log="off", money='string "1.0"', encoding="none")
    rows = {r["flag"]: r for r in fl.table(shipped, matched, {"audit.query_log"})}
    assert rows["Audit log"]["setting"] == "PROVISA_AUDIT_QUERY_LOG=false"
    assert rows["Decimal"]["setting"] == fl.NO_SETTING
    assert rows["Compression when the client accepts gzip"]["setting"] == fl.NO_SETTING
    assert rows["Date"]["setting"] == "the same as shipped"


def test_a_setting_the_product_does_not_declare_is_not_used() -> None:
    assert "PROVISA_EXACT_DECIMALS" not in fl.matching_environment({"audit.query_log"})
    assert "PROVISA_EXACT_DECIMALS" in fl.matching_environment({"responses.exact_decimals"})


def test_the_settings_used_are_ones_the_product_declares_or_is_about_to() -> None:
    pending = {"", "responses.exact_decimals"}
    used = {f.setting.key for f in fl.FLAGS if f.setting}
    assert used - pending <= fl.declared_settings()


def test_the_gate_names_what_differs() -> None:
    kind = nf.KINDS["parent_filter"]
    same = {"provisa": [(1, "a")], "hasura": [(1, "a")], "postgraphile": [(1, "a")]}
    assert nb.gate_failure(kind, same, False) is None
    other = same | {"postgraphile": [(1, "b")]}
    said = str(nb.gate_failure(kind, other, False))
    assert "provisa and postgraphile answer differently, row 0" in said
    fewer = same | {"hasura": []}
    assert "provisa and hasura answer differently, 1 and 0 rows" in str(
        nb.gate_failure(kind, fewer, False)
    )


def _args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", action="append")
    parser.add_argument("--parts", nargs="+", default=["lean"])
    return parser.parse_args(list(argv))


def test_a_run_names_what_provisa_is_compared_with() -> None:
    assert nb.competitors_of(_args("--product", "hasura")) == ("hasura",)
    both = _args("--product", "postgraphile", "--product", "hasura", "--parts", "lean", "wide")
    assert nb.competitors_of(both) == ("hasura", "postgraphile")
    with pytest.raises(SystemExit, match="name the products"):
        nb.competitors_of(_args())
    with pytest.raises(SystemExit, match="not \\['constellation'\\]"):
        nb.competitors_of(_args("--product", "constellation"))


@pytest.mark.parametrize("part", sorted(nb.ONLY_WITH))
def test_a_part_of_some_comparisons_alone_refuses_postgraphile(part: str) -> None:
    assert nb.competitors_of(_args("--product", "hasura", "--parts", part)) == ("hasura",)
    with pytest.raises(SystemExit, match="played with some products alone"):
        nb.competitors_of(_args("--product", "postgraphile", "--parts", "lean", part))


def test_every_setup_is_provisa_first_then_each_product_compared() -> None:
    how = nb.setup("lean", ("provisa", "hasura", "postgraphile"))
    assert how.products == ("provisa", "hasura", "postgraphile")
    assert {c.product for c in how.confs.values()} == set(how.products)


def test_a_draw_may_find_nothing_but_not_every_draw() -> None:
    assert not nb.proves_nothing([{"rows": 1}, {"rows": 0}])
    assert nb.proves_nothing([{"rows": 0}, {"rows": 0}])


def test_the_restricted_gate_refuses_a_fare_that_is_shown() -> None:
    kind = nf.KINDS["trip_zone"]
    at = nf.TRIP_COLUMNS.index("fare_amount")
    row = tuple(None if i == at else 1 for i in range(len(nf.TRIP_COLUMNS))) + ((1, "a"),)
    shown = row[:at] + (9.5,) + row[at + 1 :]
    assert nb.gate_failure(kind, {p: [row] for p in nf.PRODUCTS}, True) is None
    failed = nb.gate_failure(kind, {p: [shown] for p in nf.PRODUCTS}, True)
    assert failed is not None and "masked column is shown" in failed


def test_two_products_rows_are_compared_request_by_request() -> None:
    assert nb.rows_failure({1: 5, 2: 7}, {1: 5, 3: 9}) is None
    assert nb.rows_failure({1: 5, 2: 7}, {2: 8}) == "request 2: 7 and 8 rows"


def test_answers_are_put_under_the_rows_they_returned() -> None:
    bands = nb.banded([(0, 1.0, 9, 1), (1, 2.0, 9, 80), (2, 4.0, 9, 95), (3, 9.0, 9, 101)])
    assert [(b["rows_to"], b["n"]) for b in bands] == [(1, 1), (100, 2), (300, 1)]


def test_one_cpu_is_one_thread_and_two_are_a_core() -> None:
    cpus = (3, 4, 19, 20)
    assert nb.first_cpus(cpus, 1) == (3,)
    assert nb.first_cpus(cpus, 2) == (3, 19)
    assert nb.first_cpus(cpus, 4) == cpus
    with pytest.raises(ValueError, match="4 CPUs, not 8"):
        nb.first_cpus(cpus, 8)


def _server_probe():
    """The workers' probe under a name of its own, with no directory to serve in."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "nested_server_probe", serving.PROBE / "sitecustomize.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_compile_is_told_apart_by_what_was_new_in_its_document() -> None:
    """REQ-1877, REQ-2404: a compile of a document seen before with other values written in its
    text is counted apart from one of a document never seen, whatever its values."""
    from graphql import parse

    probe = _server_probe()
    seen = probe.Seen()
    zone = '{ zones(where: {id: {eq: %s}}, limit: %s) { id name(as: "%s") } }'
    assert seen.why(parse(zone % (1, 10, "a"))) == probe.NEW_DOCUMENT
    assert seen.why(parse(zone % (1, 10, "a"))) == probe.NEW_VALUES
    assert seen.why(parse(zone % (2, 10, "a"))) == probe.NEW_WRITTEN
    assert seen.why(parse(zone % (2, 12, "b"))) == probe.NEW_WRITTEN
    assert seen.why(parse(zone % (2, 12.5, "b"))) == probe.NEW_WRITTEN
    assert seen.why(parse("{ zones(where: {id: {eq: 1}}) { id } }")) == probe.NEW_DOCUMENT
    assert seen.why(parse("{ zones(order_by: {id: desc}) { id } }")) == probe.NEW_DOCUMENT
    assert seen.why(parse("{ zones(order_by: {id: asc}) { id } }")) == probe.NEW_DOCUMENT
