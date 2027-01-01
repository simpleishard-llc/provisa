# Copyright (c) 2026 Kenneth Stott
# Canary: c47e1b93-2d6a-48f5-a0b7-5e9d13f86a24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A dev-mode code source's pgwire sidecar (REQ-2267 part 3): Provisa launches pgfront as a
process of its own in front of the source's local worker, and a PostgreSQL client reads the
code's tables through it -- its catalog, and a read that is the function called on that worker.
The sidecar is started once, health-checked and stopped with its port freed; forgetting the
source stops it, and it ends when Provisa's connections to it close."""

# Requirements: REQ-2267
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from provisa.codesource import pgwire_sidecar
from provisa.codesource.manifest import PYTHON_RULES, read_manifest
from provisa.codesource.names import name_tables
from provisa.codesource.worker import HostCommand, Worker
from provisa.federation import pgwire_replica
from provisa.federation.pgwire_replica import PortPair, ServerLifecycleError, _port_is_free
from provisa.python.source import HOST, READER
from tests.bound_statements import ch_authored  # noqa: E402

pytestmark = pytest.mark.unit

BOUNDS = {"memory_mb": 256, "threads": 2, "spill_cap_mb": 1024}

_CODE = textwrap.dedent(
    '''
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        customerName: str
        asked: str


    @dataclass
    class OrderInputs:
        n: int = 3


    def orders(inputs: OrderInputs, context: ReadContext) -> list[Order]:
        """Orders.

        @table
        """
        filters = ",".join(f"{f.column} {f.op} {f.value}" for f in context.filters)
        asked = f"n={inputs.n};filters={filters}"
        return [Order(i, "acme" if i % 2 else "zeta", asked) for i in range(inputs.n)]


    @dataclass
    class Broken:
        id: int


    def broken() -> list[Broken]:
        """Always fails.

        @table
        """
        raise RuntimeError("the warehouse is closed")
    '''
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def code(tmp_path_factory):
    """The code, its manifest, and its local worker, as the pool runs a dev-mode source's."""
    root = tmp_path_factory.mktemp("sidecar")
    code = root / "code"
    code.mkdir()
    (code / "shop.py").write_text(_CODE)
    done = subprocess.run(
        [sys.executable, "-I", str(READER), str(code), "shop"], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    manifest = read_manifest(json.loads(done.stdout), PYTHON_RULES)
    worker = Worker(
        "shop-src",
        "h1",
        HostCommand(
            argv=lambda address: [sys.executable, "-I", str(HOST), address, str(code), "shop"],
            env=dict(os.environ),
            cwd=code,
        ),
    )
    worker.start()
    yield SimpleNamespace(root=root, manifest=manifest, worker=worker)
    worker.stop()


def _sidecar(code, port: int) -> pgwire_sidecar.Sidecar:
    return pgwire_sidecar.Sidecar(
        org_id="acme",
        env="prod",
        source_id="shop-src",
        source_type="python",
        content_hash="h1",
        reads_with="account-a",
        names=name_tables(code.manifest),
        worker=lambda: code.worker,
        ports=PortPair(port, "127.0.0.1", 0),
        bounds=BOUNDS,
        spill_dir=code.root / "spill",
    )


@pytest.fixture(scope="module")
def sidecar(code):
    running = _sidecar(code, _free_port())
    running.start()
    yield running
    running.stop()


def _dsn(port: int) -> str:
    return f"host=127.0.0.1 port={port} dbname=code user=provisa sslmode=disable"


def _rows(conn, sql: str) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def test_the_sidecar_answers_a_catalog_query_with_the_codes_tables(sidecar):
    with psycopg.connect(_dsn(sidecar.ports.pgwire_port), autocommit=True) as conn:
        assert _rows(
            conn,
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'orders' ORDER BY ordinal_position",
        ) == [("id", "bigint"), ("customerName", "text"), ("asked", "text"), ("_nf_n", "bigint")]
        assert _rows(
            conn,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
            "ORDER BY 1",
        ) == [("broken",), ("orders",)]


def test_a_select_calls_the_function_on_the_local_worker(sidecar):
    with psycopg.connect(_dsn(sidecar.ports.pgwire_port), autocommit=True) as conn:
        assert _rows(
            conn,
            "SELECT id, asked FROM public.orders WHERE _nf_n = 5 AND \"customerName\" = 'acme' "
            "ORDER BY id DESC",
        ) == [(3, "n=5;filters=customerName eq acme"), (1, "n=5;filters=customerName eq acme")]
        # The function's own default, when the read gives no value for its parameter.
        assert _rows(conn, "SELECT count(*) FROM orders") == [(3,)]


def test_the_codes_failure_is_the_statements_error(sidecar):
    with psycopg.connect(_dsn(sidecar.ports.pgwire_port), autocommit=True) as conn:
        with pytest.raises(psycopg.Error, match="the warehouse is closed"):
            _rows(conn, "SELECT id FROM broken")
        # The connection still serves the next statement.
        assert _rows(conn, "SELECT count(*) FROM orders WHERE _nf_n = 2") == [(2,)]


def test_a_cursor_left_before_its_end_frees_the_workers_connection(sidecar, code):
    with psycopg.connect(_dsn(sidecar.ports.pgwire_port), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION")
            cur.execute("DECLARE c1 CURSOR FOR SELECT id FROM orders WHERE _nf_n = 50000")
            cur.execute("FETCH 2 FROM c1")
            assert cur.fetchall() == [(0,), (1,)]
            cur.execute("CLOSE c1")
            cur.execute("COMMIT")
    deadline = time.monotonic() + 10
    while code.worker.idle_since() is None:
        assert time.monotonic() < deadline, "the worker's connection is still leased"
        time.sleep(0.05)


def test_duckdb_attaches_the_sidecar_and_reads_a_table(sidecar):
    import duckdb

    db = duckdb.connect()
    db.execute("LOAD postgres")
    db.execute(f"ATTACH '{_dsn(sidecar.ports.pgwire_port)}' AS shop (TYPE postgres, READ_ONLY)")
    assert db.execute(
        'SELECT id, "customerName" FROM shop.public.orders WHERE _nf_n = 3 ORDER BY id'
    ).fetchall() == [(0, "zeta"), (1, "acme"), (2, "zeta")]


def test_duckdb_hands_the_function_a_text_condition_it_pins_to_byte_order(sidecar):
    """DuckDB's attach sends a text literal as ``'acme' COLLATE "C"``: the function is still given
    the condition, and the read answers its rows rather than none."""
    import duckdb

    db = duckdb.connect()
    db.execute("LOAD postgres")
    db.execute(f"ATTACH '{_dsn(sidecar.ports.pgwire_port)}' AS shop (TYPE postgres, READ_ONLY)")
    assert db.execute(
        "SELECT id, asked FROM shop.public.orders WHERE _nf_n = 4 AND \"customerName\" = 'acme' "
        "ORDER BY id"
    ).fetchall() == [
        (1, "n=4;filters=customerName eq acme"),
        (3, "n=4;filters=customerName eq acme"),
    ]


def test_clickhouse_mounts_the_sidecars_public_schema_and_reads_a_table(sidecar):
    # REQ-2267: ClickHouse's PostgreSQL database engine sends no options, so it names no schema
    # and mounts public, where the sidecar serves its source's functions.
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()
    try:
        runtime._backend.command(
            "CREATE DATABASE shop ENGINE = PostgreSQL("
            f"'127.0.0.1:{sidecar.ports.pgwire_port}', 'code', 'provisa', '', 'public')"
        )
        result = runtime.run_sync(
            ch_authored('SELECT id, "customerName" FROM shop.orders WHERE _nf_n = 3 ORDER BY id')
        )
        assert [tuple(r) for r in result.rows] == [(0, "zeta"), (1, "acme"), (2, "zeta")]
        # Its conditions reach the function: the parameter as its input, a column as a filter.
        result = runtime.run_sync(
            ch_authored(
                "SELECT id, asked FROM shop.orders WHERE _nf_n = 5 AND \"customerName\" = 'acme' "
                "ORDER BY id"
            )
        )
        assert [tuple(r) for r in result.rows] == [
            (1, "n=5;filters=customerName eq acme"),
            (3, "n=5;filters=customerName eq acme"),
        ]
        # The code's failure, met while its rows come, is the statement's error; the sidecar
        # serves the next.
        with pytest.raises(Exception, match="the warehouse is closed"):
            list(runtime.run_sync(ch_authored("SELECT id FROM shop.broken")).rows)
        assert [
            tuple(r) for r in runtime.run_sync(ch_authored("SELECT count(*) FROM shop.orders")).rows
        ] == [(3,)]
    finally:
        runtime.close()


def test_the_lifecycle_starts_checks_health_and_stops_with_the_port_freed(code):
    port = _free_port()
    running = _sidecar(code, port)
    with pytest.raises(ServerLifecycleError):
        running.health()  # not started
    running.start()
    try:
        assert running.health()
        assert not _port_is_free(port)
        with pytest.raises(ServerLifecycleError):
            running.start()  # already running
    finally:
        running.stop()
    assert not running.alive()
    assert _port_is_free(port)
    running.stop()  # stopping a stopped sidecar does nothing
    # Started again, it listens on its port as before.
    running.start()
    try:
        with psycopg.connect(_dsn(port), autocommit=True) as conn:
            assert _rows(conn, "SELECT count(*) FROM orders WHERE _nf_n = 4") == [(4,)]
    finally:
        running.stop()
    assert _port_is_free(port)


def test_the_sidecar_ends_when_provisas_connections_to_it_close(code):
    running = _sidecar(code, _free_port())
    running.start()
    process = running._process
    assert process is not None
    for bridge in running._bridges:
        bridge.close()
    try:
        assert process.wait(timeout=10) != 0
    finally:
        running.stop()
    assert _port_is_free(running.ports.pgwire_port)


def test_a_sidecar_that_cannot_listen_is_refused_with_what_it_said(code):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        running = _sidecar(code, port)
        with pytest.raises(pgwire_sidecar.ServerExited, match="Address already in use"):
            running.start()
    assert not running.alive()


@pytest.fixture
def uninstalled(monkeypatch, tmp_path):
    """The interpreter of Provisa's container, where Provisa is a source tree (/app) installed in
    no site-packages: this one, reading its packages with no ``.pth``, so nothing imports Provisa
    that does not name its tree."""
    import buenavista
    import duckdb

    packages = Path(duckdb.__file__).parents[1]
    vendored = Path(buenavista.__file__).parents[1]
    python = tmp_path / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n')
    python.chmod(0o755)
    monkeypatch.setenv("PYTHONPATH", f"{vendored}{os.pathsep}{packages}")
    missing = subprocess.run(
        [str(python), "-c", "import buenavista.core, duckdb, provisa"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert "No module named 'provisa'" in missing.stderr, missing.stderr
    monkeypatch.setattr(pgwire_sidecar.sys, "executable", str(python))


def test_a_sidecar_serves_where_provisa_is_a_source_tree_installed_nowhere(code, uninstalled):
    """Image run 49051809612: every attach of a dev-mode code source in the demo image ended with
    "server closed the connection unexpectedly"."""
    import duckdb

    running = _sidecar(code, _free_port())
    running.start()
    try:
        db = duckdb.connect()
        db.execute("LOAD postgres")
        dsn = f"{_dsn(running.ports.pgwire_port)} options=''-c provisa.schemas=default''"
        db.execute(f"ATTACH '{dsn}' AS shop (TYPE postgres, READ_ONLY)")
        assert db.execute(
            "SELECT id FROM shop.default.orders WHERE _nf_n = 2 ORDER BY id"
        ).fetchall() == [(0,), (1,)]
        db.close()
    finally:
        running.stop()


def test_a_sidecar_that_cannot_serve_says_why_at_its_start(code, monkeypatch, tmp_path):
    """One whose program cannot be loaded never listens: its start names the cause, rather than a
    connection being accepted and closed with nothing said."""
    import shutil

    from provisa.core import engine_memory

    beside = shutil.copytree(pgwire_sidecar.PROGRAM.parent, tmp_path / "provisa" / "codehost")
    shutil.copy(engine_memory.__file__, beside)
    (beside / "pgcatalog.py").write_text("raise RuntimeError('the catalog core is missing')\n")
    monkeypatch.setattr(pgwire_sidecar, "PROGRAM", beside / "sidecar.py")
    running = _sidecar(code, _free_port())
    with pytest.raises(pgwire_sidecar.ServerExited, match="the catalog core is missing"):
        running.start()
    assert not running.alive()


def test_a_sidecar_that_exits_before_its_hello_is_refused_with_what_it_said(
    code, monkeypatch, tmp_path
):
    """Run 49377761996: a sidecar that exited before Provisa said hello to it raised a bare
    BrokenPipeError from the hello, not its exit with its last words. Its start here returns only
    once the process has exited, so every send to it fails."""
    broken = tmp_path / "sidecar.py"
    broken.write_text("import sys\nsys.exit('no room for it')\n")
    monkeypatch.setattr(pgwire_sidecar, "PROGRAM", broken)
    started = subprocess.Popen

    def exited_first(*args, **kwargs):
        process = started(*args, **kwargs)
        process.wait()
        return process

    monkeypatch.setattr(pgwire_sidecar.subprocess, "Popen", exited_first)
    running = _sidecar(code, _free_port())
    with pytest.raises(pgwire_sidecar.ServerExited, match="no room for it"):
        running.start()
    assert not running.alive()


def _prepared(
    code, *, content_hash: str = "h1", reads_with: str = "account-a", remote: dict | None = None
):
    return SimpleNamespace(
        org_id="acme",
        source_id="shop-src",
        content_hash=content_hash,
        reads_with=reads_with,
        manifest=code.manifest,
        remote=remote,
        worker=lambda: code.worker,
    )


@pytest.fixture
def registry(monkeypatch, code):
    monkeypatch.setattr(pgwire_sidecar, "_bounds", lambda: BOUNDS)
    monkeypatch.setattr(
        pgwire_sidecar, "_spill_dir", lambda _org, _env, _source: code.root / "spill"
    )
    monkeypatch.setattr(pgwire_replica, "_ENDPOINT_ALLOCATOR", pgwire_replica.PortAllocator())
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    yield
    pgwire_sidecar.stop_all_sidecars()


def test_a_dev_mode_sources_sidecar_is_started_once_and_stopped_when_it_is_forgotten(
    registry, code, monkeypatch
):
    from provisa.codesource.source import forget

    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    first = pgwire_sidecar.ensure_sidecar(_prepared(code), "python")  # type: ignore[arg-type]
    assert first.host == "127.0.0.1"
    held = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    assert pgwire_sidecar.ensure_sidecar(_prepared(code), "python") == first  # type: ignore[arg-type]
    assert pgwire_sidecar._sidecars[("acme", "prod", "shop-src")] is held
    with psycopg.connect(_dsn(first.port), autocommit=True) as conn:
        assert _rows(conn, "SELECT count(*) FROM orders WHERE _nf_n = 2") == [(2,)]
    # Its code changed: a sidecar of the new code, where the engine already dials.
    again = pgwire_sidecar.ensure_sidecar(_prepared(code, content_hash="h2"), "python")  # type: ignore[arg-type]
    assert again == first
    assert pgwire_sidecar._sidecars[("acme", "prod", "shop-src")] is not held
    assert not held.alive()
    forget("shop-src")  # edited, switched to built, or deleted
    assert ("acme", "prod", "shop-src") not in pgwire_sidecar._sidecars
    assert _port_is_free(first.port)


def test_a_built_source_has_no_sidecar(registry, code):
    built = _prepared(code, remote={"host": "10.0.0.5", "port": 7443})
    with pytest.raises(ValueError, match="is built"):
        pgwire_sidecar.ensure_sidecar(built, "python")  # type: ignore[arg-type]
    assert pgwire_sidecar._sidecars == {}


# -- the engines (REQ-2267 part 3: each engine reads a dev-mode source through its sidecar) -------


@pytest.fixture
def engines(monkeypatch, registry):
    """A DuckDB engine's attach connector, the source named to it by the schema build, and the
    sidecar's stops each engine is told of."""
    from provisa.federation import codehost_connectors

    monkeypatch.delenv("PROVISA_PGWIRE_ENGINE_HOST", raising=False)
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    told: list[tuple[str, str]] = []
    pgwire_sidecar.on_stop("test", lambda org, source: told.append((org, source)))
    return told


def _attached_duckdb(code, *, content_hash: str = "h1"):
    """A DuckDB database with the source attached as the engine attaches it: the connector's
    ATTACH, of the sidecar the attach starts."""
    import duckdb

    from provisa.federation.codehost_connectors import DevSource, DuckDBCodeHostConnector

    connector = DuckDBCodeHostConnector("python")
    connector.remember_dev(
        "acme", {"shop-src": DevSource(_prepared(code, content_hash=content_hash), "shop")}
    )
    source = SimpleNamespace(id="shop-src", mapping={"mode": "dev"}, schema_name="shop")
    details = connector.details(source)
    db = duckdb.connect()
    db.execute("LOAD postgres")
    db.execute(details["attach"])
    return db, details["raw_alias"]


def test_duckdb_reads_a_dev_sources_table_through_the_sidecar_its_attach_starts(engines, code):
    assert pgwire_sidecar._sidecars == {}
    db, alias = _attached_duckdb(code)
    try:
        assert db.execute(
            f'SELECT id, "customerName" FROM "{alias}".shop.orders WHERE _nf_n = 3 ORDER BY id'
        ).fetchall() == [(0, "zeta"), (1, "acme"), (2, "zeta")]
        # The engine's filter reaches the function as its read context, the call made on the
        # source's own worker in the pool.
        asked = db.execute(
            f'SELECT DISTINCT asked FROM "{alias}".shop.orders WHERE _nf_n = 4 AND id >= 2'
        ).fetchall()
        assert asked[0][0].startswith("n=4;")
    finally:
        db.close()
    assert ("acme", "prod", "shop-src") in pgwire_sidecar._sidecars


def test_a_forgotten_sources_sidecar_stop_drops_each_engines_catalog_of_it(engines, code):
    from provisa.codesource.source import forget

    db, _alias = _attached_duckdb(code)
    db.close()
    forget("shop-src")
    assert engines == [("acme", "shop-src")]


def test_a_forgotten_source_leaves_another_orgs_sidecar_of_the_same_id(engines, code):
    """Every sandbox of a demo holds the demo's sources under the same ids: one sandbox's source
    edited or pinned stopped every other's sidecar, under its readers."""
    from provisa.codesource.source import forget

    db, alias = _attached_duckdb(code)
    other = _prepared(code)
    other.org_id = "globex"
    pgwire_sidecar.ensure_sidecar(other, "python")  # type: ignore[arg-type]
    theirs = pgwire_sidecar._sidecars[("globex", "prod", "shop-src")]
    db.close()
    forget("shop-src")  # acme's
    assert engines == [("acme", "shop-src")]
    assert pgwire_sidecar._sidecars == {("globex", "prod", "shop-src"): theirs}
    assert theirs.health()


def test_a_sidecar_let_go_answers_until_the_engines_have_dropped_their_catalogs(engines, code):
    """An engine drops a catalog once the statements reading it have ended: until then the sidecar
    they read through runs, rather than closing their connections."""
    from provisa.codesource.source import forget

    db, alias = _attached_duckdb(code)
    held = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    read: list = []

    def _drop(_org: str, _source: str) -> None:
        read.extend(
            db.execute(f'SELECT count(*) FROM "{alias}".shop.orders WHERE _nf_n = 2').fetchall()
        )
        db.close()

    pgwire_sidecar.on_stop("engine", _drop)
    forget("shop-src")
    assert read == [(2,)]
    assert not held.alive() and pgwire_sidecar._ending == {}


def test_a_source_attached_again_while_its_sidecar_is_let_go_gets_one_of_its_own(engines, code):
    """The next read may attach the source again before the old sidecar has ended: the new one
    takes its port, and is not the one stopped."""
    from provisa.codesource.source import forget

    first = pgwire_sidecar.ensure_sidecar(_prepared(code), "python")  # type: ignore[arg-type]
    old = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    again: list = []
    pgwire_sidecar.on_stop(
        "engine",
        lambda _org, _source: again.append(
            pgwire_sidecar.ensure_sidecar(_prepared(code), "python")  # type: ignore[arg-type]
        ),
    )
    forget("shop-src")
    assert again == [first]
    assert not old.alive()
    assert pgwire_sidecar._sidecars[("acme", "prod", "shop-src")].health()


def test_a_content_hash_restart_drops_the_engines_catalog_and_keeps_the_port(engines, code):
    db, alias = _attached_duckdb(code)
    first = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    port = first.ports.pgwire_port
    # The same code: nothing stopped, nothing told.
    assert not pgwire_sidecar.retire_changed(_prepared(code))  # type: ignore[arg-type]
    assert engines == []
    # Its code changed: the schema build stops the old code's sidecar, and the engines are told.
    assert pgwire_sidecar.retire_changed(_prepared(code, content_hash="h2"))  # type: ignore[arg-type]
    assert engines == [("acme", "shop-src")]
    assert not first.alive()
    db.execute(f'DETACH "{alias}"')  # what the engine's drop of its catalog does
    db.close()
    db, alias = _attached_duckdb(code, content_hash="h2")
    try:
        again = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
        assert again.content_hash == "h2" and again.ports.pgwire_port == port
        assert db.execute(
            f'SELECT count(*) FROM "{alias}".shop.orders WHERE _nf_n = 2'
        ).fetchall() == [(2,)]
    finally:
        db.close()


def test_a_changed_credential_stops_the_sidecar_of_the_one_before(engines, code):
    """REQ-1914: the same code reading with another credential is another sidecar."""
    pgwire_sidecar.ensure_sidecar(_prepared(code), "python")  # type: ignore[arg-type]
    first = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    assert pgwire_sidecar.retire_changed(_prepared(code, reads_with="account-b"))  # type: ignore[arg-type]
    assert engines == [("acme", "shop-src")]
    assert not first.alive()


def test_a_sidecar_that_ended_is_started_again_keeping_the_engines_catalogs(engines, code):
    db, alias = _attached_duckdb(code)
    db.close()
    held = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    held.stop()  # it ended on its own
    db, alias = _attached_duckdb(code)
    try:
        assert db.execute(
            f'SELECT count(*) FROM "{alias}".shop.orders WHERE _nf_n = 1'
        ).fetchall() == [(1,)]
    finally:
        db.close()
    assert engines == []  # the same code on the same port: no engine's catalog goes


@pytest.fixture
def ended(engines, code, monkeypatch):
    """An attached source whose sidecar ended on its own (killed, as the system's memory killer
    does), the registry an engine's backend reads, and the DuckDB database still holding the
    attach."""
    from provisa.core.request_context import reset_current_org, set_current_org

    db, alias = _attached_duckdb(code)
    asked = f'SELECT count(*) FROM "{alias}".shop.orders WHERE _nf_n = 2'
    assert db.execute(asked).fetchall() == [(2,)]
    held = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    assert held._process is not None
    held._process.kill()
    held._process.wait(timeout=30)
    state = SimpleNamespace(
        config=None,
        source_catalogs={"shop-src": alias, "pg": "pg"},
        tables=[
            {"source_id": "shop-src", "schema_name": "shop", "table_name": "orders"},
            {"source_id": "pg", "schema_name": "public", "table_name": "customers"},
        ],
    )
    token = set_current_org("acme")
    yield SimpleNamespace(db=db, alias=alias, asked=asked, sidecar=held, state=state)
    reset_current_org(token)
    db.close()


def _statement(sql: str):
    import sqlglot

    from provisa.transpiler.bind_style import BoundStatement

    return BoundStatement(
        text=sql, values=(), style=None, lowered=sqlglot.parse_one(sql, read="duckdb")
    )


def _duckdb_backend(db):
    """A native engine's backend over the database ``db``, every table attached already."""
    from provisa.federation.native_backend import NativeEngineBackend

    class _Runtime:
        def run_sync(self, sql, _params):
            return db.execute(sql).fetchall()

        async def run(self, sql, _params):
            return db.execute(sql).fetchall()

    class _Backend(NativeEngineBackend):
        def _new_runtime(self):
            return _Runtime()

    return _Backend(SimpleNamespace(name="duckdb", native_store="duckdb", dialect="duckdb"))


async def test_a_native_engines_read_starts_a_sidecar_that_ended_on_its_own(ended, engines):
    """The attach stands when a sidecar ends on its own, so nothing attached the source again and
    every later read of it was refused a connection."""
    backend = _duckdb_backend(ended.db)
    port = ended.sidecar.ports.pgwire_port
    assert await backend.execute(ended.state, _statement(ended.asked)) == [(2,)]
    again = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")]
    assert again.health() and again.ports.pgwire_port == port
    assert engines == []  # the same code on the same port: the engine's catalog of it stands
    assert again._process is not None
    running = again._process.pid
    assert backend.execute_sync(ended.state, _statement(ended.asked)) == [(2,)]
    assert again._process.pid == running, "one that serves is left running"


@pytest.mark.parametrize("terminal", ["execute", "execute_sync", "execute_arrow", "execute_stream"])
async def test_a_trino_read_starts_a_sidecar_that_ended_on_its_own(ended, monkeypatch, terminal):
    import provisa.executor.trino_flight as trino_flight
    from provisa.federation.backend import TrinoBackend
    from provisa.federation.engine import build_trino_engine

    backend = TrinoBackend(build_trino_engine())
    monkeypatch.setattr(backend, "_flight_transport", lambda _state: None)
    monkeypatch.setattr(backend, "_flight_context", lambda *_args: None)
    for sent in ("", "_sync", "_arrow", "_stream"):
        monkeypatch.setattr(
            trino_flight,
            f"execute_trino_flight{sent}",
            lambda *_args, **_kw: pgwire_sidecar._sidecars[("acme", "prod", "shop-src")].health(),
        )
    serving = getattr(backend, terminal)(ended.state, _statement(ended.asked))
    if terminal == "execute":
        serving = await serving
    assert serving is True, "the statement reached Trino with the sidecar down"


async def test_a_sidecar_that_cannot_start_again_is_named_to_its_reader_alone(
    ended, monkeypatch, tmp_path
):
    from provisa.federation.backend import SourceNotAttached

    broken = tmp_path / "sidecar.py"
    broken.write_text("import sys\nsys.exit('no room for it')\n")
    monkeypatch.setattr(pgwire_sidecar, "PROGRAM", broken)
    backend = _duckdb_backend(ended.db)
    assert await backend.execute(ended.state, _statement("SELECT 1")) == [(1,)]
    assert not ended.sidecar.alive(), "a statement that reads none of its tables starts nothing"
    with pytest.raises(SourceNotAttached, match="no room for it") as refused:
        await backend.execute(ended.state, _statement(ended.asked))
    assert "'shop.orders' of source 'shop-src'" in str(refused.value)
    assert backend.classify_error(refused.value) == "connection"


def test_a_source_let_go_is_not_started_again_by_a_read(ended):
    pgwire_sidecar.stop_sidecar("acme", "shop-src")  # deleted
    pgwire_sidecar.restart_ended("acme", "shop-src")
    assert pgwire_sidecar._sidecars == {}


def test_a_passthrough_is_not_taken_while_a_sidecar_is_down(ended):
    """A raw passthrough is sent as text, whose reads are not known: the statement is decoded
    instead, which starts the sidecar it reads."""
    from provisa.pgwire.pg_passthrough import PassthroughError

    backend = _duckdb_backend(ended.db)
    runtime = backend._store_runtime()
    runtime.borrow_raw = lambda: "a connection"
    with pytest.raises(PassthroughError, match="shop-src"):
        backend.borrow_raw_pg_connection(ended.state)
    pgwire_sidecar.restart_ended("acme", "shop-src")
    assert backend.borrow_raw_pg_connection(ended.state) == "a connection"


def test_every_call_gives_the_sidecar_the_operators_bounds_as_they_are_then(
    engines, code, monkeypatch
):
    pgwire_sidecar.ensure_sidecar(_prepared(code), "python")  # type: ignore[arg-type]
    port = pgwire_sidecar._sidecars[("acme", "prod", "shop-src")].ports.pgwire_port
    held = code.root / "spill" / "duckdb.json"
    assert json.loads(held.read_text()) == BOUNDS  # the bounds it started with
    changed = {"memory_mb": 384, "threads": 1, "spill_cap_mb": 512}
    monkeypatch.setattr(pgwire_sidecar, "_bounds", lambda: changed)
    with psycopg.connect(_dsn(port), autocommit=True) as conn:
        assert _rows(conn, "SELECT count(*) FROM orders WHERE _nf_n = 2") == [(2,)]
    assert json.loads(held.read_text()) == changed


def _stale_packages(tmp_path: Path) -> Path:
    """A directory holding a stale buenavista and provisa, as a node image's site-packages held
    the previous release's buenavista (2026-12-18)."""
    stale = tmp_path / "stale"
    for package in ("buenavista", "provisa"):
        (stale / package).mkdir(parents=True)
        (stale / package / "__init__.py").write_text("STALE = True\n")
    return stale


def test_the_sidecar_imports_the_buenavista_and_provisa_the_app_runs(code, monkeypatch, tmp_path):
    """2026-12-18, cloud-dev on 518: the sidecar ran as a program, its path its own directory then
    site-packages, so it imported the image's site-packages buenavista (the previous release's,
    importing a module 518 deleted) while the app imported the pushed one; registering a dev-mode
    code source failed at startup. The sidecar's environment puts the app's own provisa and
    buenavista first, ahead of whatever else the interpreter's path holds."""
    import buenavista

    import provisa

    monkeypatch.setenv("PYTHONPATH", str(_stale_packages(tmp_path)))
    program = tmp_path / "program" / "probe.py"
    program.parent.mkdir()
    program.write_text(
        "import buenavista, provisa\nprint(buenavista.__file__)\nprint(provisa.__file__)\n"
    )
    env = _sidecar(code, _free_port()).environment()
    done = subprocess.run(
        [sys.executable, str(program)], capture_output=True, text=True, env=env, check=True
    )
    assert done.stdout.splitlines() == [buenavista.__file__, provisa.__file__]


def test_the_sidecar_starts_with_its_environment(code, monkeypatch, tmp_path):
    running = _sidecar(code, _free_port())
    seen: dict = {}

    def popen(*args, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("recorded")

    monkeypatch.setenv("PYTHONPATH", str(_stale_packages(tmp_path)))
    monkeypatch.setattr(pgwire_sidecar.subprocess, "Popen", popen)
    with pytest.raises(RuntimeError, match="recorded"):
        running.start()
    assert seen["env"] == running.environment()
