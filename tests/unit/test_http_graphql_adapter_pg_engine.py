# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7c2a-3d14-4f86-9a61-2e8c4b7d1f03
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-16): a read on the PostgreSQL federation engine that runs as one
statement is kept for the compiled HTTP adapter and served as a direct PostgreSQL read is, on
connections lent from the engine's read pool; a replica's new generation ends it.

A server of its own on the PostgreSQL engine (control plane, source and engine on one embedded
server with the product's FDW set), whose table is read from its replica in the engine. Each
request is sent both ways: one with a ``baggage`` header is always Python's
(tests/unit/test_http_graphql_adapter.py)."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import psutil
import psycopg
import pytest
from psycopg import sql

from provisa.core import model_epochs
from provisa.federation.replica_address import replica_table_name
from provisa.federation.replica_state import ReplicaRecord
from provisa.federation.replica_state_view import ReplicaStateView
from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_COLUMNS,
    _TRIPS_TABLE,
    Records,
    _ask,
    _connect,
    _query_log,
    _send,
    _state,
)

_ROLES = ["org_admin", "analyst", "masked"]
#: Seconds a replica of the short-lived table is fresh for its reader.
_BRIEF_TTL = 4

_BRIEF_TABLE = "CREATE TABLE public.brief_trips AS SELECT * FROM public.trips"
#: A table whose replica a test drops, so the engine refuses the statement that reads it.
_DOOMED_TABLE = "CREATE TABLE public.doomed_trips AS SELECT * FROM public.trips"


def _trips(table: str, ttl: int) -> dict[str, Any]:
    distance_masks = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": None}},
    ]
    return {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": table,
        "replicate": 0,
        "cache_ttl": ttl,
        "columns": [
            {
                "name": name,
                "data_type": data_type,
                "visible_to": _ROLES,
                "is_primary_key": name == "id",
                **({"masks": distance_masks} if name == "distance" else {}),
            }
            for name, data_type in _TRIPS_COLUMNS.items()
        ],
    }


@contextmanager
def _launched(postgres: Any, database: str) -> Iterator[WorkerBoot]:
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    orders = config["tables"][0]
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        app="tests.kept_reads_main:app",
        database=database,
        engine="pg",
        extra_config={
            "federation_engine": "pg",
            "sources": [sales, fares],
            "tables": [
                orders,
                _trips("trips", 3600),
                _trips("brief_trips", _BRIEF_TTL),
                _trips("doomed_trips", 3600),
            ],
            "roles": [
                {
                    "id": "masked",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": table,
                    "role_id": "masked",
                    "filter": "id <> 3",
                }
                for table in ("trips", "brief_trips")
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_ENGINE_URL": postgres.dsn(database),
            "PROVISA_MATERIALIZE_URL": postgres.dsn(database),
        },
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(_TRIPS_TABLE)
        conn.execute(_BRIEF_TABLE)
        conn.execute(_DOOMED_TABLE)
        for statement in source_login.grant_statements("public"):
            conn.execute(statement)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()
        boot.drop_database()


@pytest.fixture(scope="module")
def postgres(embedded_postgres_fdw):
    with psycopg.connect(embedded_postgres_fdw.dsn(), autocommit=True) as conn:
        for statement in source_login.create_statements("provisa"):
            conn.execute(statement)
        yield embedded_postgres_fdw
        conn.execute(f"DROP OWNED BY {source_login.USER}".encode())
        conn.execute(f"DROP ROLE {source_login.USER}".encode())


@pytest.fixture(scope="module")
def server(postgres):
    with _launched(postgres, "provisa_kept_engine_reads") as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _read(table: str) -> tuple[str, dict[str, Any]]:
    """The first ``n`` trips of ``table``, every column."""
    columns = " ".join(_TRIPS_COLUMNS)
    return (
        f"query($n: Int!) {{ {table}(order_by: {{id: asc}}, limit: $n) {{ {columns} }} }}",
        {"n": 1},
    )


def _served_after(boot: WorkerBoot, *asked: Any, **how: Any) -> int:
    """How many requests the adapter answered of one more like ``asked``."""
    served = _state(boot)["served"]
    _ask(boot, *asked, **how)
    return _state(boot)["served"] - served


def _until_kept(boot: WorkerBoot, *asked: Any, **how: Any) -> None:
    """Ask until the adapter has answered without a break for longer than the server takes to see
    a write (tests/unit/test_http_graphql_adapter.py ``_stays_kept``): what the launch still
    settles in its first seconds, its replicas' first builds read among it, ends what was kept
    before it."""
    since, deadline = None, time.monotonic() + 60
    while since is None or time.monotonic() - since < 2:
        if _served_after(boot, *asked, **how) == 0:
            since = None
        elif since is None:
            since = time.monotonic()
        assert time.monotonic() < deadline, _state(boot)
        time.sleep(0.05)


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("role", ["analyst", "masked"])
@pytest.mark.parametrize("rows", [1, 3])
def test_an_engine_read_is_served_by_the_adapter_as_python_answers_it(
    server, records, role, rows, logged
):
    """The masked role's row rule and mask hold in the kept statement, as in Python's."""
    query, variables = _read("trips")
    variables = {"n": rows}
    _query_log(server, logged)
    pythons = _ask(server, query, variables, role=role, **_PYTHONS)
    assert pythons.status == 200, pythons
    body = json.loads(pythons.body)
    assert "errors" not in body, pythons
    ids = [row["id"] for row in body["data"]["trips"]]
    assert ids == ([1, 2] if role == "masked" else [1, 2, 3])[:rows]
    if role == "masked":
        assert {row["distance"] for row in body["data"]["trips"]} == {None}
    _until_kept(server, query, variables, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, query, variables, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(2)
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert kept == records.take(2)
    else:
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert records.rest() == []


def test_a_kept_engine_read_ends_when_its_replica_is_stale_and_its_new_generation_is_read(
    server,
):
    """Kept until the replica is past its reader's TTL; the next request is Python's, which has
    the replica built again, and the new generation it then reads moves the epoch."""
    query, variables = _read("brief_trips")
    _until_kept(server, query, variables)
    generation = _state(server)["generation"]
    expected = _ask(server, query, variables, **_PYTHONS)
    time.sleep(_BRIEF_TTL + 0.5)
    assert _served_after(server, query, variables) == 0
    deadline = time.monotonic() + 60
    while (
        _state(server)["generation"] == generation or _served_after(server, query, variables) == 0
    ):
        assert time.monotonic() < deadline, _state(server)
        time.sleep(0.2)
    assert _ask(server, query, variables) == expected


def test_a_statement_the_engine_refuses_is_answered_as_python_answers_it(server, postgres):
    """The kept read's replica is dropped from the engine: the engine refuses the statement, the
    adapter hands the request to Python, and both answer with the engine's own error (a 500
    naming it), as for a request that was never kept (REQ-2404)."""
    query, variables = _read("doomed_trips")
    _until_kept(server, query, variables)
    replica = replica_table_name("fares-pg", "public", "doomed_trips")
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        schemas = [
            row[0]
            for row in conn.execute(
                "SELECT table_schema FROM information_schema.tables WHERE table_name = %s",
                (replica,),
            )
        ]
        assert len(schemas) == 1, (replica, schemas)
        conn.execute(sql.SQL("DROP TABLE {} CASCADE").format(sql.Identifier(schemas[0], replica)))
    pythons = _ask(server, query, variables, **_PYTHONS)
    assert pythons.status == 500, pythons
    assert _ask(server, query, variables) == pythons
    assert _ask(server, query, variables, **_PYTHONS) == pythons


def test_the_processors_time_a_kept_engine_read_takes(server, capsys):
    query, variables = _read("trips")
    _query_log(server, False)
    _until_kept(server, query, variables)
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 4000

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(server) as sock:
        sent = {"X-Provisa-Role": "analyst"}
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(server)["served"], spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/graphql", body, sent)
        took = time.monotonic() - start
        time.sleep(1.0)
        cpu = spent() - before
    assert _state(server)["served"] == served + count
    each = cpu / count * 1000
    with capsys.disabled():
        print(
            f"\nkept engine trips_1, query log off: {each:.3f} ms of CPU and "
            f"{took / count * 1000:.3f} ms a request"
        )
    assert each < 1.0


def _record(completed: datetime, verified: datetime | None = None) -> ReplicaRecord:
    return ReplicaRecord(
        key=("fares-pg", "public", "trips"),
        build_state="idle",
        requested_at=None,
        requested_reason=None,
        build_started_at=None,
        build_holder=None,
        build_method="copy",
        rows_copied=3,
        completed_at=completed,
        next_refresh_at=None,
        content_hash=None,
        built_store="engine",
        last_error=None,
        failed_at=None,
        waiting_on=None,
        definition_hash="d",
        built_columns=None,
        model_stamp=None,
        load_kind=None,
        retired_at=None,
        verified_at=verified,
    )


def test_a_replicas_new_generation_moves_the_epoch_and_reading_it_again_does_not():
    view = ReplicaStateView()
    key = ("fares-pg", "public", "trips")
    built = datetime(2026, 12, 16, 12, tzinfo=UTC)
    view.read("default", key, _record(built))  # the first copy: nothing was kept under another
    at = model_epochs.current()
    view.read("default", key, _record(built))
    assert model_epochs.current() == at
    view.read("default", key, _record(built + timedelta(minutes=5)))
    assert model_epochs.current() != at
    at = model_epochs.current()
    view.read("default", key, _record(built + timedelta(minutes=5), built + timedelta(hours=1)))
    assert model_epochs.current() != at  # its probe found it current later: fresh for longer
    at = model_epochs.current()
    view.await_definition("default", key, "e")
    assert model_epochs.current() != at
    at = model_epochs.current()
    view.await_definition("default", key, "e")
    assert model_epochs.current() == at


def test_the_background_readers_new_generation_moves_no_epoch_until_a_read_answers_from_it():
    """The background reader's publish of a replica's new generation keeps the facts current and
    moves no epoch: a replica rebuilt while nothing reads it ends no kept read of another table.
    The first read that answers from the new generation moves it, as a read that re-read the
    record itself does, and the next read from it does not (REQ-2404)."""
    view = ReplicaStateView()
    key = ("fares-pg", "public", "brief_trips")
    built = datetime(2026, 12, 16, 12, tzinfo=UTC)
    view.read("default", key, _record(built))
    view.answered_from("default", key, _record(built))
    at = model_epochs.current()
    view.read("default", key, _record(built + timedelta(seconds=6)), by_read=False)
    assert model_epochs.current() == at
    view.answered_from("default", key, _record(built + timedelta(seconds=6)))
    assert model_epochs.current() != at
    at = model_epochs.current()
    view.answered_from("default", key, _record(built + timedelta(seconds=6)))
    assert model_epochs.current() == at
    # A read that re-reads the record the reader already published still moves it.
    view.read("default", key, _record(built + timedelta(seconds=12)), by_read=False)
    assert model_epochs.current() == at
    view.read("default", key, _record(built + timedelta(seconds=12)))
    assert model_epochs.current() != at
    at = model_epochs.current()
    view.answered_from("default", key, _record(built + timedelta(seconds=12)))
    assert model_epochs.current() == at
