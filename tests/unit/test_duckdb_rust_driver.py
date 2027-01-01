# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6d2f0b-64c8-4a43-9a55-5d0f1f3ac7b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-24, DUCKDB'S OWN CALL MAY BE MADE IN RUST TOO): the engine's kept reads
run by the ``provisa_driver`` extension (rust/duckdb_driver.rs, provisa/federation/duckdb_driver.py),
built and signed here as its release is, and loaded beside postgres_scanner from the one ``provisa``
repository.

The last part is the kept reads' own tests (tests/unit/test_duckdb_engine_reads_kept.py), run against
a server whose engine has the driver: the same bytes, limits, deadlines and records."""

# Requirements: REQ-2404

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import psycopg
import pyarrow as pa
import pytest
import sqlglot
import yaml

from provisa.core import engine_memory, request_deadline
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW
from provisa.federation import duckdb_driver, duckdb_extensions
from provisa.federation.duckdb_driver import RustDriver
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime, EngineClosed
from provisa.transpiler.bind_style import QMARK
from provisa.transpiler.transpile import Lowered
from tests.unit.test_duckdb_arrow_rows import _SHAPES, _VALUES
from tests.unit.test_duckdb_engine_reads_kept import (  # noqa: F401 -- run here on this module's server
    _MORE_VALUES,
    READS,
    _launched,
    _until_kept,
    records,
    test_a_bound_variables_other_values_are_the_same_reads,
    test_a_change_of_the_request_threads_keeps_the_reads_anew,
    test_a_client_that_leaves_at_any_moment_leaves_no_statement_running,
    test_a_client_that_leaves_ends_its_kept_reads_statement,
    test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it,
    test_a_kept_read_is_answered_and_recorded_as_python_does,
    test_a_refresh_ends_no_kept_read_and_the_next_one_reads_the_new_copy,
    test_a_row_limit_that_cuts_the_answer_is_told_as_python_tells_it,
    test_an_answer_of_several_batches_is_sent_as_it_is_read,
    test_more_requests_than_the_line_has_threads_are_all_answered,
    test_the_engines_failure_is_answered_as_python_answers_it,
)
from tests.unit.test_http_graphql_adapter import _ask, _state, postgres  # noqa: F401

REPO = Path(__file__).resolve().parents[2]

#: Far longer than any test waits.
_ENDLESS = "SELECT count(*) AS n FROM range(100000000000) t(i) WHERE hash(i) = 1"
_ENDLESS_ROWS = "SELECT i FROM range(100000000000) t(i) WHERE hash(i) % 100000000 = 1"
_READ_UNTIL_INTERRUPTED = "SELECT i FROM range(100000000000) t(i)"


def _packaging(name: str) -> Any:
    """A module of packaging/duckdb-ext, which its own scripts import by its bare name."""
    if name not in sys.modules:
        path = REPO / "packaging" / "duckdb-ext" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@pytest.fixture(scope="module")
def staged(tmp_path_factory) -> Path:
    """An extension directory with what this machine has staged and the driver, both signed for the
    ``provisa`` repository and known to it by one trust anchor."""
    patched, driver = _packaging("patched_extensions"), _packaging("driver_extension")
    raw_version, platform = duckdb_extensions.running_version_platform()
    named = duckdb_extensions.extension_directory()
    root = Path(named) if named else Path.home() / ".duckdb" / "extensions"
    known = duckdb_extensions.extension_config().get("extension_repository_directory")
    anchors = Path(str(known)) if known else Path.home() / ".duckdb" / "extension_repositories"
    directory = tmp_path_factory.mktemp("extensions")
    here = directory / raw_version / platform
    shutil.copytree(root / raw_version / platform, here, copy_function=os.symlink)
    repositories = here / duckdb_extensions.REPOSITORY_ANCHORS
    shutil.rmtree(repositories, ignore_errors=True)
    shutil.copytree(anchors, repositories)
    made = tmp_path_factory.mktemp("driver")
    built, anchor = driver.signed(platform, made)
    both = driver.merged_anchor([anchors / patched.ANCHOR, anchor], made / "both.json")
    patched.install(driver.NAME, built, both, directory, repositories)
    (here / duckdb_extensions.MANIFEST).unlink(missing_ok=True)
    duckdb_extensions.write_manifest(here, raw_version, platform)
    return directory


@pytest.fixture
def with_driver(staged, monkeypatch) -> None:
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(staged))


@pytest.fixture
def con(with_driver) -> Iterator[Any]:
    opened = duckdb_extensions.connect()
    opened.execute(LOSSLESS_ARROW)
    yield opened
    opened.close()


@pytest.fixture
def driver(con) -> Iterator[RustDriver]:
    loaded = RustDriver.load(con.cursor(), 2)
    assert loaded is not None
    yield loaded
    loaded.close()


def _ran(driver: RustDriver, sql: str, *values: object) -> pa.Table:
    lease = driver.lease()
    try:
        reader = lease.run(sql, driver.bound(values))
        assert reader is not None, sql
        return reader.read_all()
    finally:
        lease.close()


def _python(con: Any, sql: str, *values: object) -> pa.Table:
    return con.cursor().sql(sql, params=list(values)).to_arrow_reader(1024).read_all()


def _raised(call: Callable[[], Any]) -> tuple[type[BaseException], str]:
    with pytest.raises(Exception) as told:
        call()
    return type(told.value), str(told.value)


# -- the extension ---------------------------------------------------------------------------------


def test_the_driver_and_postgres_scanner_load_from_one_anchor(con, driver):
    duckdb_extensions.load_extension(con, "postgres_scanner")
    loaded = con.execute(
        "SELECT extension_name FROM duckdb_extensions() WHERE loaded AND extension_name IN "
        "('provisa_driver', 'postgres_scanner') ORDER BY 1"
    ).fetchall()
    assert loaded == [("postgres_scanner",), ("provisa_driver",)]
    known = Path(str(duckdb_extensions.extension_config()["extension_repository_directory"]))
    anchor = json.loads((known / _packaging("patched_extensions").ANCHOR).read_text())
    assert len(anchor["public_keys"]) == 2


def test_a_driver_changed_after_it_was_signed_does_not_load(staged, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(duckdb_driver, "_said", set())
    changed = tmp_path / "ext"
    shutil.copytree(staged, changed, symlinks=True)
    [file] = changed.rglob("provisa_driver.duckdb_extension")
    held = bytearray(file.read_bytes())
    held[len(held) // 2] ^= 1
    file.write_bytes(held)
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(changed))
    con = duckdb_extensions.connect()
    try:
        with caplog.at_level(logging.WARNING, "provisa.federation.duckdb_driver"):
            assert RustDriver.load(con.cursor(), 1) is None
    finally:
        con.close()
    [told] = caplog.messages
    assert "signature" in told


def test_the_mirror_builds_the_driver_on_every_platform_against_the_wheels_glibc():
    jobs = yaml.safe_load(
        (REPO / ".github" / "workflows" / "build-duckdb-extensions.yml").read_text()
    )["jobs"]
    [compiler] = [
        s for s in jobs["mirror"]["steps"] if "PROVISA_DRIVER_RUSTC" in (s.get("run") or "")
    ]
    assert "manylinux_2_28" in compiler["run"] and compiler["if"] == "runner.os == 'Linux'"
    assert "provisa_driver" in {n for part in _packaging("collect").PARTS for n in part}
    beside = [part for part in _packaging("collect").PARTS if "provisa_driver" in part]
    assert beside == [part for part in _packaging("collect").PARTS if "postgres_scanner" in part]


def test_the_mirror_builds_signs_and_proves_the_driver_beside_postgres_scanner(staged, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mirror_for_the_driver", REPO / "scripts" / "ci" / "mirror_duckdb_extensions.py"
    )
    assert spec is not None and spec.loader is not None
    mirror = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mirror)
    raw_version, platform = duckdb_extensions.running_version_platform()
    kept = Path(raw_version, platform, "repositories", "provisa")
    out, scratch = tmp_path / "out", tmp_path / "scratch"
    known = staged / raw_version / platform / duckdb_extensions.REPOSITORY_ANCHORS
    # As _mirror_patched leaves them: postgres_scanner installed, and mirrored with its anchor.
    for there in (out / kept, scratch / "patched-install" / kept):
        there.mkdir(parents=True)
        for file in (staged / kept).glob("postgres_scanner.*"):
            shutil.copy(file, there)
    shutil.copy(known / "provisa.duckdb_extension.repo.json", out / kept)
    record = mirror._mirror_driver(out, scratch, raw_version, platform)
    assert (out / record["file"]).with_name("provisa_driver.duckdb_extension.info").is_file()
    anchor = json.loads((out / kept / "provisa.duckdb_extension.repo.json").read_text())
    assert len(anchor["public_keys"]) == 3  # the two it had, and this build's


# -- a statement -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [None, True, False, 0, -(2**31), 2**31, 2**63 - 1, -(2**63), 1.5, float("inf"), "é\0x", ""],
)
def test_a_value_is_bound_as_the_python_driver_binds_it(con, driver, value):
    sql = "SELECT ? AS v, typeof(?) AS kind"
    assert _ran(driver, sql, value, value).equals(_python(con, sql, value, value))


@pytest.mark.parametrize("value", [2**63, Decimal("1.5"), b"x", [1]])
def test_a_value_only_python_binds_is_left_to_it(driver, value):
    assert driver.bound([value]) is None


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("kind", [*_VALUES, *_MORE_VALUES])
def test_every_kind_of_value_has_pythons_columns(con, driver, kind, shape):
    value = {**_VALUES, **_MORE_VALUES}[kind]
    sql = f"SELECT {_SHAPES[shape].format(v=value)} AS v FROM range(3)"
    rust, python = _ran(driver, sql), _python(con, sql)
    assert rust.schema.equals(python.schema, check_metadata=True)
    assert rust.equals(python) or (kind == "nan" and str(rust) == str(python))


@pytest.mark.parametrize("rows", [0, 1, 2048, 2049, 100_000])
def test_every_row_is_answered_in_order(con, driver, rows):
    sql = f"SELECT i, 'row ' || i AS n FROM range({rows}) t(i)"
    assert _ran(driver, sql).combine_chunks().equals(_python(con, sql).combine_chunks())


def test_rows_are_read_as_they_are_asked_for(driver):
    lease = driver.lease()
    try:
        reader = lease.run(_READ_UNTIL_INTERRUPTED, driver.bound([]))
        assert [next(reader).num_rows for _ in range(3)] == [2048] * 3
    finally:
        lease.close()
    # Its connection is free again, the rest never read.
    assert _ran(driver, "SELECT 1 AS a").to_pydict() == {"a": [1]}


def test_a_statement_calling_a_python_function_runs(con, driver):
    con.create_function("plus_one", lambda n: n + 1, ["BIGINT"], "BIGINT")
    assert _ran(driver, "SELECT plus_one(4) AS n").to_pydict() == {"n": [5]}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(v AS INTEGER) FROM (VALUES ('zz')) t(v)",
        "SELECT error('told')",
        "SELECT v FROM (SELECT CASE WHEN i = 300000 THEN error('later') ELSE i::VARCHAR END AS v "
        "FROM range(400000) t(i))",
    ],
)
def test_a_statement_that_fails_raises_pythons_error(con, driver, sql):
    from provisa.executor.drivers.duckdb_arrow import answered_batches

    def rust() -> None:
        lease = driver.lease()
        try:
            for _ in answered_batches(iter(lease.run(sql, driver.bound([])))):
                pass
        finally:
            lease.close()

    def python() -> None:
        for _ in answered_batches(iter(con.cursor().sql(sql).to_arrow_reader(65_536))):
            pass

    assert _raised(rust) == _raised(python)


def test_a_statement_duckdb_does_not_prepare_ran_nothing(driver):
    lease = driver.lease()
    assert lease.run("SELECT nowhere", driver.bound([])) is None
    assert lease.run("SELECT ? + 1 AS n", driver.bound([1])).read_all().to_pydict() == {"n": [2]}
    lease.close()


# -- an interrupt ----------------------------------------------------------------------------------


@pytest.mark.parametrize("sql", [_ENDLESS, _ENDLESS_ROWS])
def test_an_interrupt_ends_a_statement_that_has_answered_nothing_yet(driver, sql):
    lease = driver.lease()
    threading.Timer(0.3, lease.interrupt).start()
    begun = time.monotonic()
    raised, told = _raised(lambda: lease.run(sql, driver.bound([])))
    assert time.monotonic() - begun < 5
    assert (raised, told) == (duckdb.InterruptException, "INTERRUPT Error: Interrupted!")
    # The connection runs the next one.
    assert lease.run("SELECT 1 AS a", driver.bound([])).read_all().to_pydict() == {"a": [1]}
    lease.close()


def test_an_interrupt_ends_a_statement_whose_rows_are_being_read(driver):
    lease = driver.lease()
    reader = lease.run(_READ_UNTIL_INTERRUPTED, driver.bound([]))
    threading.Timer(0.3, lease.interrupt).start()
    begun = time.monotonic()
    with pytest.raises(OSError, match="Interrupted!"):
        for _ in reader:
            assert time.monotonic() - begun < 5
    lease.close()


def test_an_interrupt_after_the_loan_ends_nothing(driver):
    """Its connection is another read's by then."""
    first = driver.lease()
    first.close()
    second = driver.lease()
    assert second._lent.at == first._lent.at
    threading.Timer(0.1, first.interrupt).start()
    slow = second.run("SELECT sum(hash(i) % 7) AS n FROM range(300000000) t(i)", driver.bound([]))
    assert slow.read_all().num_rows == 1
    second.close()


def test_a_connection_is_lent_once_and_given_back_when_its_lease_is_dropped(driver):
    held = [driver.lease() for _ in range(3)]
    assert [lease.lent for lease in held] == [True, True, False]
    del held
    assert driver.lease().lent


# -- the engine ------------------------------------------------------------------------------------


def _bound(sql: str, *values: object) -> Any:
    tree = sqlglot.parse_one(sql, dialect="duckdb")
    return Lowered(tree, "duckdb").bound(QMARK, list(values))


@pytest.fixture
def runtime(with_driver) -> Iterator[DuckDBFederationRuntime]:
    made = DuckDBFederationRuntime()
    made.drive_kept_reads(2)
    assert made._driver is not None
    yield made
    made.close()


@pytest.fixture
def leases(monkeypatch) -> list[tuple[str, bool]]:
    """Each statement the Rust driver was given, and whether it answered it."""
    asked: list[tuple[str, bool]] = []
    run = duckdb_driver.Lease.run

    def seen(self: Any, sql: str, values: Any) -> Any:
        reader = None
        try:
            reader = run(self, sql, values)
            return reader
        finally:
            asked.append((sql, reader is not None))

    monkeypatch.setattr(duckdb_driver.Lease, "run", seen)
    return asked


def test_a_kept_read_is_the_rust_drivers_once_python_has_described_it(runtime, leases):
    statement = _bound("SELECT 1.5::DECIMAL(5, 2) AS a, i FROM range(0, 3) t(i)")
    first, second = runtime.run_kept(statement), runtime.run_kept(statement)
    assert (first.column_types, first.rows) == (second.column_types, second.rows)
    assert second.column_types == ["DECIMAL(5,2)", "BIGINT"]
    assert [ran for _, ran in leases] == [True]


def test_a_read_no_connection_is_free_for_is_pythons(runtime, leases):
    statement = _bound("SELECT i FROM range(0, 3) t(i)")
    rows = runtime.run_kept(statement).rows
    held = [runtime._driver.lease() for _ in range(2)]
    assert runtime.run_kept(statement).rows == rows
    assert leases == []
    del held
    assert runtime.run_kept(statement).rows == rows
    assert len(leases) == 1


def test_a_long_result_is_pythons_until_it_is_short_again(runtime, leases):
    statement = _bound("SELECT i FROM range(0, CAST(? AS BIGINT)) t(i)", 3)
    long = _bound("SELECT i FROM range(0, CAST(? AS BIGINT)) t(i)", 100_000)
    given = []
    for bound in (statement, statement, long, long, long, statement, statement):
        before = len(leases)
        runtime.run_kept(bound).rows
        given.append(len(leases) > before)
    assert given == [False, True, True, False, False, False, True]


def test_overlapping_reads_of_one_statement_are_not_counted_as_one_long_one(runtime, leases):
    statement = _bound("SELECT i FROM range(0, 10000) t(i)")
    assert len(runtime.run_kept(statement).rows) == 10_000
    pair = [iter(runtime.run_kept(statement).arrow_batches()) for _ in range(2)]
    for batches in zip(*pair, strict=True):
        assert len(batches) == 2
    assert len(runtime.run_kept(statement).rows) == 10_000
    assert [ran for _, ran in leases] == [True] * 3


def test_a_long_statement_stays_pythons_while_python_reads_it(runtime, leases):
    statement = _bound("SELECT i FROM range(0, 100000) t(i)")
    assert len(runtime.run_kept(statement).rows) == 100_000
    reading = iter(runtime.run_kept(statement).arrow_batches())
    next(reading)
    assert len(runtime.run_kept(statement).rows) == 100_000
    assert leases == []


def test_a_result_of_another_shape_is_described_again(runtime, leases):
    runtime._con.execute("CREATE TABLE memory.main.held AS SELECT 1 AS a")
    statement = _bound("SELECT * FROM memory.main.held")
    assert [runtime.run_kept(statement).column_types for _ in range(2)] == [["INTEGER"]] * 2
    runtime._con.execute("DROP TABLE memory.main.held")
    runtime._con.execute("CREATE TABLE memory.main.held AS SELECT 'x' AS a, 2 AS b")
    for _ in range(2):
        told = runtime.run_kept(statement)
        assert (told.column_types, told.rows) == (["VARCHAR", "INTEGER"], [("x", 2)])


def test_a_statement_that_no_longer_prepares_fails_as_pythons_does(runtime):
    runtime._con.execute("CREATE TABLE memory.main.gone AS SELECT 1 AS a")
    statement = _bound("SELECT a FROM memory.main.gone")
    for _ in range(2):
        assert runtime.run_kept(statement).rows == [(1,)]
    runtime._con.execute("DROP TABLE memory.main.gone")
    assert _raised(lambda: runtime.run_kept(statement)) == _raised(
        lambda: runtime.run_sync(statement)
    )


def test_a_kept_read_ends_at_its_deadline(runtime, leases):
    statement = _bound(
        "SELECT count(*) AS n FROM range(0, CAST(? AS BIGINT)) t(i) WHERE hash(i) = 1", 1
    )
    assert runtime.run_kept(statement).rows == [(0,)]
    endless = _bound(
        "SELECT count(*) AS n FROM range(0, CAST(? AS BIGINT)) t(i) WHERE hash(i) = 1",
        100_000_000_000,
    )
    begun = time.monotonic()
    with request_deadline.within(0.5):
        with pytest.raises(Exception):
            runtime.run_kept(endless)
    assert time.monotonic() - begun < 5
    assert [ran for _, ran in leases] == [False]
    assert runtime._driver.lease().lent


def test_a_source_file_is_let_go_when_it_is_detached(runtime, leases, tmp_path):
    """A statement kept prepared holds nothing of a database no longer attached."""
    file = tmp_path / "source.duckdb"
    made = duckdb.connect(str(file))
    made.execute("CREATE TABLE t AS SELECT 7 AS a")
    made.close()
    statement = _bound("SELECT a FROM src.main.t")
    for value in (7, 8):
        runtime._con.execute(f"ATTACH '{file}' AS src (READ_ONLY)")
        assert [runtime.run_kept(statement).rows for _ in range(2)] == [[(value,)]] * 2
        runtime._on_instance("DETACH src")
        code = f"import duckdb; duckdb.connect({str(file)!r}).execute('UPDATE t SET a = 8')"
        subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
    assert len(leases) >= 2


def test_a_function_replaced_on_the_engine_is_the_next_reads(runtime, leases):
    """DuckDB prepares a kept statement again where a table has changed, and not a function."""
    runtime._on_instance("CREATE MACRO memory.main.told() AS 1")
    statement = _bound("SELECT memory.main.told() AS n")
    assert [runtime.run_kept(statement).rows for _ in range(2)] == [[(1,)]] * 2
    runtime._on_instance("CREATE OR REPLACE MACRO memory.main.told() AS 2")
    assert runtime.run_kept(statement).rows == [(2,)]
    assert [ran for _, ran in leases] == [True, True]


def test_a_sources_own_error_is_told_in_its_words(runtime, leases, postgres):  # noqa: F811
    """The PostgreSQL extension throws it with no kind of DuckDB's."""
    with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE public.told_by_rust AS SELECT 1 AS a")
        try:
            duckdb_extensions.load_extension(runtime._con.cursor(), "postgres")
            runtime._on_instance(f"ATTACH '{postgres.dsn()}' AS pg (TYPE postgres, READ_ONLY)")
            statement = _bound("SELECT a FROM pg.public.told_by_rust")
            assert [runtime.run_kept(statement).rows for _ in range(2)] == [[(1,)]] * 2
        finally:
            conn.execute("DROP TABLE public.told_by_rust")
    raised = _raised(lambda: runtime.run_kept(statement).rows)
    assert [ran for _, ran in leases] == [True, False]
    assert raised == _raised(lambda: runtime.run_sync(statement).rows)
    assert "told_by_rust" in raised[1]


@pytest.mark.parametrize("name", ["more rows", "another type"])
def test_a_file_rewritten_under_a_kept_statement_is_read_anew(runtime, leases, tmp_path, name):
    file = tmp_path / "f.parquet"
    write = f"COPY (SELECT {{}}) TO '{file}' (FORMAT parquet)"
    duckdb.connect().execute(write.format("1 AS a"))
    statement = _bound(f"SELECT a FROM read_parquet('{file}') WHERE a <> '0'")
    assert [runtime.run_kept(statement).rows for _ in range(2)] == [[(1,)]] * 2
    after = {"more rows": "unnest([7, 8]) AS a", "another type": "'x' AS a"}[name]
    duckdb.connect().execute(write.format(after))
    assert runtime.run_kept(statement).rows == runtime.run_sync(statement).rows
    assert len(leases) == 2


def test_an_engine_closed_over_an_open_result_ends_it_and_lets_its_file_go(
    with_driver, monkeypatch, tmp_path
):
    file = tmp_path / "engine.duckdb"
    first = duckdb.connect(str(file), config=duckdb_extensions.extension_config())
    driver = RustDriver.load(first.cursor(), 1)
    assert driver is not None
    lease = driver.lease()
    reader = lease.run(_READ_UNTIL_INTERRUPTED, driver.bound([]))
    next(reader)
    assert driver.close() == 1
    lease.close()
    assert driver.close() == 0
    first.close()
    # Another configuration: refused while any connection of the first is open.
    duckdb.connect(str(file), config={"threads": 1}).close()


def test_closing_a_runtime_ends_a_result_nobody_has_read(with_driver, leases):
    runtime = DuckDBFederationRuntime()
    runtime.drive_kept_reads(1)
    statement = _bound("SELECT i FROM range(0, 3) t(i)")
    assert runtime.run_kept(statement).rows == [(0,), (1,), (2,)]
    unread = runtime.run_kept(statement)
    assert [ran for _, ran in leases] == [True]
    runtime.close()
    with pytest.raises(EngineClosed):
        unread.rows


def test_closing_a_runtime_ends_a_statement_of_the_rust_drivers(with_driver):
    runtime = DuckDBFederationRuntime()
    runtime.drive_kept_reads(1)
    sql = "SELECT count(*) AS n FROM range(0, CAST(? AS BIGINT)) t(i) WHERE hash(i) = 1"
    assert runtime.run_kept(_bound(sql, 1)).rows == [(0,)]
    with ThreadPoolExecutor(1) as one:
        running = one.submit(runtime.run_kept, _bound(sql, 100_000_000_000))
        time.sleep(0.5)
        begun = time.monotonic()
        runtime.close()
        assert isinstance(running.exception(timeout=10), Exception)
        assert time.monotonic() - begun < 10


def test_two_engines_each_run_their_own(with_driver):
    engines = [DuckDBFederationRuntime() for _ in range(2)]
    for n, engine in enumerate(engines):
        engine.drive_kept_reads(1)
        engine._con.execute(f"CREATE TABLE memory.main.mine AS SELECT {n} AS n")
    statement = _bound("SELECT n FROM memory.main.mine")
    for _ in range(2):
        assert [engine.run_kept(statement).rows for engine in engines] == [[(0,)], [(1,)]]
    engines[0].close()
    assert engines[1].run_kept(statement).rows == [(1,)]
    engines[1].close()


def test_where_the_extension_does_not_load_python_runs_the_read_and_the_log_says_so_once(
    monkeypatch, caplog
):
    monkeypatch.setattr(duckdb_driver, "_said", set())

    def absent(_con: Any, extension: str) -> None:
        raise engine_memory.ExtensionNotStaged(f"{extension} is not staged")

    monkeypatch.setattr(duckdb_driver, "load_extension", absent)
    with caplog.at_level(logging.WARNING, "provisa.federation.duckdb_driver"):
        for _ in range(2):
            runtime = DuckDBFederationRuntime()
            runtime.drive_kept_reads(2)
            for _ in range(2):
                assert runtime.run_kept(_bound("SELECT 1 AS a")).rows == [(1,)]
            runtime.close()
    assert caplog.messages == [
        "DuckDB's Python driver runs the engine's kept reads: provisa_driver is not staged"
    ]


# -- a server's kept reads: test_duckdb_engine_reads_kept.py's own, with the driver ----------------


@pytest.fixture(scope="module")
def server(postgres, staged, tmp_path_factory):  # noqa: F811
    places = tmp_path_factory.mktemp("places") / "places.sqlite"
    with pytest.MonkeyPatch.context() as env:
        env.setenv("PROVISA_DUCKDB_EXT_DIR", str(staged))
        with _launched(postgres, "provisa_kept_duckdb_rust", places) as boot:
            yield boot


@pytest.mark.parametrize("name", READS)
def test_the_servers_kept_read_is_the_rust_drivers(server, name):
    query, variables, fields = READS[name]
    _until_kept(server, query, variables)
    driven = _state(server)["duckdb_driven"]
    assert _ask(server, query, variables).status == 200
    assert _state(server)["duckdb_driven"] == driven + fields
