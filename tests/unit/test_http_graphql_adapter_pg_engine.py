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
connections lent from the engine's read pool. Each request's replicas are judged by the worker's
replica facts (amended 2026-12-14 and 2026-12-24): fresh, or an old copy of a source with no
freshness guarantee, whose refresh is asked for after, with the warning when the last one failed,
the adapter answers; anything else is Python's. A refresh ends no kept
read: the next request reads the new copy, and its records say when that one was built.

A server of its own on the PostgreSQL engine (control plane, source and engine on one embedded
server with the product's FDW set), whose table is read from its replica in the engine. Each
request is sent both ways: one with a ``baggage`` header is always Python's
(tests/unit/test_http_graphql_adapter.py)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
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
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_COLUMNS,
    _TRIPS_TABLE,
    Answer,
    Records,
    _ask,
    _connect,
    _query_log,
    _send,
    _set,
    _state,
)

_ROLES = ["org_admin", "analyst", "masked"]
#: Seconds a replica of the short-lived table is fresh for its reader.
_BRIEF_TTL = 4

_BRIEF_TABLE = "CREATE TABLE public.brief_trips AS SELECT * FROM public.trips"
#: A table whose replica a test drops, so the engine refuses the statement that reads it.
_DOOMED_TABLE = "CREATE TABLE public.doomed_trips AS SELECT * FROM public.trips"
#: The tables of one kind of freshness each, copies of ``trips`` as well.
_KINDS = {
    "held_trips": {"cache_ttl": _BRIEF_TTL},  # its refresh is held up by a lock
    "broken_trips": {"cache_ttl": _BRIEF_TTL},  # its refresh fails
    "fixed_trips": {"cache_ttl": -1},  # it never expires (REQ-2031)
    "guarded_trips": {"cache_ttl": _BRIEF_TTL, "load_protected": True},  # REQ-1141
    # REQ-1907: the masked role takes a copy an hour old, any other one of the brief TTL.
    "patient_trips": {"cache_ttl": _BRIEF_TTL, "role_ttl": {"masked": 3600}},
    "gated_trips": {"cache_ttl": 3600, "source_id": "gated-pg"},  # REQ-860
}
#: Indexed anew by each landing, on a server of its own: ``_trips``.
_KEYED_KINDS = {"keyed_trips": {"cache_ttl": _BRIEF_TTL, "keyed": True}}


def _trips(table: str, ttl: int, *, keyed: bool = True, **more: Any) -> dict[str, Any]:
    """``keyed``: the model declares its primary key, which each landing of its replica indexes
    anew. The worker that reads the indexes between the two moves the epochs
    (``source_indexes.read_copies``), which ends the kept reads of EVERY table of the server, and
    a table with a brief TTL lands again every few seconds, read or not. So no table of the shared
    server has both; the one that does has a server of its own (``keyed_server``)."""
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
                "is_primary_key": keyed and name == "id",
                **({"masks": distance_masks} if name == "distance" else {}),
            }
            for name, data_type in _TRIPS_COLUMNS.items()
        ],
        **more,
    }


@contextmanager
def _launched(
    postgres: Any, database: str, kinds: dict[str, dict[str, Any]]
) -> Iterator[WorkerBoot]:
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    gated = {**fares, "id": "gated-pg", "freshness_gate": True}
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
            # The least there is: what a refresh does to the kept reads of any table is seen by
            # the process as soon as it can be, not by chance.
            "server": {"config_reload_interval": 0.5},
            "sources": [sales, fares, gated],
            "tables": [
                orders,
                _trips("trips", 3600),
                _trips("brief_trips", _BRIEF_TTL, keyed=False),
                _trips("doomed_trips", 3600),
                *(
                    _trips(table, **{"ttl": 0, "keyed": False, **kind})
                    for table, kind in kinds.items()
                ),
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
                for table in ("trips", "brief_trips", *kinds)
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_ENGINE_URL": postgres.dsn(database),
            "PROVISA_MATERIALIZE_URL": postgres.dsn(database),
            # No scheduled read of the sources' indexes while these tests count what the adapter
            # answers: it drops those of a source no read has asked since the one before, which
            # ends every kept read (``source_indexes.read_answered``), at an instant none chooses.
            "PROVISA_SOURCE_INDEXES_MINUTES": "1440",
        },
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(_TRIPS_TABLE)
        conn.execute(_BRIEF_TABLE)
        conn.execute(_DOOMED_TABLE)
        for table in kinds:
            copy = sql.SQL("CREATE TABLE public.{} AS SELECT * FROM public.trips")
            conn.execute(copy.format(sql.Identifier(table)))
        for statement in source_login.grant_statements("public"):
            conn.execute(statement)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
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
    with _launched(postgres, "provisa_kept_engine_reads", _KINDS) as boot:
        yield boot


@pytest.fixture
def keyed_server(postgres):
    with _launched(postgres, "provisa_kept_keyed_reads", _KEYED_KINDS) as boot:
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


#: Why the adapter may leave a kept read to Python however fresh its copy is, for how fast the
#: machine is alone (rust/ops/http_graphql/src/core/why.rs): the served requests' spans are written
#: behind (``Traces``), or no engine connection was free before the request's deadline (``Closed``).
_MACHINE_PASSES = {
    "too many served requests' spans are still to be written",
    "its source was closed, or opened again",
}


def _passes_between(before: dict[str, Any], after: dict[str, Any]) -> dict[str, int]:
    """The requests the adapter left to Python between two ``_state`` s, by why."""
    left = {why: times - before["passed"].get(why, 0) for why, times in after["passed"].items()}
    return {why: times for why, times in left.items() if times}


def _moves(boot: WorkerBoot, since: float) -> list[str]:
    """Where each move of the epochs from ``since`` on came from: what ended the kept reads."""
    with _connect(boot) as sock:
        moves = json.loads(_send(sock, "GET", "/test/moves", b"", {}).body)
    return [where for at, where in moves if at >= since]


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


def _until(what: Callable[[], bool], boot: WorkerBoot, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < deadline, _state(boot)
        time.sleep(0.05)


def _replicas(record: dict[str, Any]) -> list[dict[str, Any]]:
    """The replicas a record says its rows were read from."""
    return record["data_age"]["replicas"]


def _refreshed(boot: WorkerBoot, records: Records, built_at: str, *asked: Any, **how: Any) -> None:
    """Ask until the rows are of another build of the replica than ``built_at``'s."""

    def newer() -> bool:
        records.settled()
        _ask(boot, *asked, **how)
        [replica] = _replicas(records.take(2)[0])
        return replica["built_at"] != built_at

    _until(newer, boot)


def _alike(boot: WorkerBoot, records: Records, *asked: Any, **how: Any) -> Answer:
    """The adapter's answer to ``asked``, which is Python's to the byte, and leaves the records
    Python's own leaves."""
    records.settled()
    for _ in range(20):
        served = _state(boot)["served"]
        answer = _ask(boot, *asked, **how)
        kept = records.take(2)
        pythons = _ask(boot, *asked, **how, **_PYTHONS)
        its = records.take(2)
        # A refresh that lands between the two is read by the second alone.
        if _state(boot)["served"] == served + 1 and _replicas(kept[0]) == _replicas(its[0]):
            assert answer == pythons
            assert kept == its
            return answer
    raise AssertionError(f"the adapter never answered beside Python: {_state(boot)}")


@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_engine_read_outlives_the_refreshes_of_its_replica(server, records, role):
    """A refresh changes what the facts say of the replica, and no plan: the read goes on being
    served, of each new copy, whose build its records name (REQ-2404, amended 2026-12-14)."""
    query, variables = _read("brief_trips")
    _query_log(server, True)
    _until_kept(server, query, variables, role=role)
    since, generation = time.time(), _state(server)["generation"]
    built = set()
    for _ in range(3):
        _alike(server, records, query, variables, role=role)
        _ask(server, query, variables, role=role)
        kept = records.take(2)
        assert _replicas(kept[0]) == _replicas(kept[1])
        built.add(built_at := _replicas(kept[0])[0]["built_at"])
        _refreshed(server, records, built_at, query, variables, role=role)
        _until(lambda: _served_after(server, query, variables, role=role) == 1, server)
        records.settled()
    assert len(built) == 3, built
    assert _state(server)["generation"] == generation, _moves(server, since)


def test_a_kept_read_of_an_indexed_replica_comes_back_after_each_refresh(keyed_server):
    """A replica with a primary key is indexed anew by each landing, and a worker that reads what
    is built between the two moves the epochs (``source_indexes.read_copies``). That is all of a
    refresh that ends a kept read: Python answers it once, keeps it again, and the adapter's next
    answers are of the new copy, as Python's are."""
    server, records = keyed_server, Records(keyed_server)
    query, variables = _read("keyed_trips")
    _query_log(server, True)
    _until_kept(server, query, variables)
    since, built = time.time(), set()
    for _ in range(4):
        _alike(server, records, query, variables)
        _ask(server, query, variables)
        built.add(built_at := _replicas(records.take(2)[0])[0]["built_at"])
        _refreshed(server, records, built_at, query, variables)
        _until(lambda: _served_after(server, query, variables) == 1, server)
        records.settled()
    assert len(built) == 4, built
    assert [where for where in _moves(server, since) if "in read_copies" not in where] == []


@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_an_old_copy_answers_while_its_refresh_runs(server, records, postgres, role):
    """REQ-860: past its freshness, and its refresh asked for and held up: the adapter answers
    from the copy there is, as Python does, and says nothing of it."""
    query, variables = _read("held_trips")
    _query_log(server, True)
    _until_kept(server, query, variables, role=role)
    with psycopg.connect(postgres.dsn(server.database)) as conn:
        # Held for as long as the test asks, though nothing more is said on it.
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        conn.execute("LOCK TABLE public.held_trips IN ACCESS EXCLUSIVE MODE")
        time.sleep(_BRIEF_TTL + 1)
        _until(lambda: _served_after(server, query, variables, role=role) == 1, server)
        answer = _alike(server, records, query, variables, role=role)
        assert "warnings" not in json.loads(answer.body)["extensions"]
        # Under load it is the adapter's as a fresh copy's read is, however long the refresh is held
        # up: of 2000 reads by 8 clients, none is left to Python for the copy's age, and none for an
        # end of the kept read, by the adapter's own count of why it left each one.
        since, before = time.time(), _state(server)
        with ThreadPoolExecutor(8) as many:
            burst = list(many.map(lambda _: _ask(server, query, variables, role=role), range(2000)))
        assert set(map(lambda a: a.body, burst)) == {answer.body}
        after = _state(server)
        passes = _passes_between(before, after)
        moves = _moves(server, since)
        assert after["served"] - before["served"] + sum(passes.values()) == 2000, (passes, moves)
        assert set(passes) <= _MACHINE_PASSES, (passes, moves)
    _until(lambda: _served_after(server, query, variables, role=role) == 1, server)


def test_an_old_copy_whose_refresh_failed_is_answered_with_its_warning(server, records, postgres):
    """REQ-860, REQ-1350: the adapter says what Python says, in the document and in the header a
    page of another origin is sent too, and its records say the copy was past its freshness. The
    build's own error is in neither. The read recovers with the source."""
    query, variables = _read("broken_trips")
    first_seen = "{ broken_trips(order_by: {id: asc}) { id zone } }"
    _query_log(server, True)
    _set(server, replication__retry_interval=600, replication__retry_interval_max=600)
    for role in ("analyst", "masked"):
        _until_kept(server, query, variables, role=role)

    def warned(role: str = "analyst") -> bool:
        said = json.loads(_ask(server, query, variables, role=role, **_PYTHONS).body)
        return "warnings" in said["extensions"]

    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.broken_trips RENAME TO gone_trips")
        try:
            _until(warned, server)
            page = {"Origin": "https://app.example"}
            for role in ("analyst", "masked"):
                # The second read is asked for the first time in the outage, and kept in it.
                for asked in ((query, variables), (first_seen, None)):
                    for sent in ({}, page):
                        for _ in range(3):
                            _ask(server, *asked, role=role, **sent)
                        answer = _alike(server, records, *asked, role=role, **sent)
                        [told] = json.loads(answer.body)["extensions"]["warnings"]
                        assert told["code"] == "statement.old_copy_served"
                        assert told["params"]["table"] == "fares-pg.public.broken_trips"
                        assert json.loads(dict(answer.headers)["x-provisa-warnings"]) == [told]
                        assert b"does not exist" not in answer.body
            _ask(server, query, variables)
            for record in records.take(2):
                [replica] = _replicas(record)
                assert replica["past_freshness"] is True
        finally:
            conn.execute("ALTER TABLE public.gone_trips RENAME TO broken_trips")
            _set(server, replication__retry_interval=1, replication__retry_interval_max=1)
    _until(lambda: not warned(), server)
    _until(lambda: _served_after(server, query, variables) == 1, server)
    answer = _ask(server, query, variables)
    assert "warnings" not in json.loads(answer.body)["extensions"]
    assert "x-provisa-warnings" not in dict(answer.headers)


@pytest.mark.parametrize("role", ["analyst", "masked"])
@pytest.mark.parametrize("table", ["fixed_trips", "guarded_trips"])
def test_a_copy_that_no_age_makes_stale_is_always_the_adapters(server, records, table, role):
    """A table that never expires (REQ-2031), and one whose source is protected from the reads'
    load (REQ-1141): past any age, every read is the adapter's."""
    query, variables = _read(table)
    _query_log(server, True)
    _until_kept(server, query, variables, role=role)
    until = time.monotonic() + _BRIEF_TTL + 1.5
    while time.monotonic() < until:
        since = time.time()
        served = _served_after(server, query, variables, role=role)
        assert served == 1, _moves(server, since - 1)
        time.sleep(0.1)
    _alike(server, records, query, variables, role=role)


@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_read_of_a_source_gated_on_freshness_stays_pythons(server, role):
    """REQ-860: its predicate is asked on every read."""
    query, variables = _read("gated_trips")
    assert _ask(server, query, variables, role=role).status == 200
    time.sleep(2)
    assert [_served_after(server, query, variables, role=role) for _ in range(5)] == [0] * 5


def test_one_copy_is_judged_by_each_roles_own_tolerance(server, records):
    """REQ-1907: past the analyst's freshness and within the masked role's, whose every read is
    the adapter's, and says nothing of the copy's age. The analyst's first read of that same
    copy is the adapter's too, at once, and its refresh is asked for after (REQ-2404, amended
    2026-12-24)."""
    query, variables = _read("patient_trips")
    _query_log(server, True)
    for role in ("analyst", "masked"):
        _until_kept(server, query, variables, role=role)
    records.settled()
    since, brief = time.time(), timedelta(seconds=_BRIEF_TTL)
    told = False
    # The server refreshes the replica of its own accord too, some seconds past the brief TTL: the
    # copy is read until one is past it, and the analyst then meets that same one.
    while not told:
        assert time.time() - since < 60, _state(server)
        asked = datetime.now(UTC)
        served = _served_after(server, query, variables, role="masked")
        assert served == 1, _moves(server, since)
        for record in records.take(2):
            [replica] = _replicas(record)
            assert "past_freshness" not in replica
        if asked - datetime.fromisoformat(replica["built_at"]) > brief:
            analysts = _served_after(server, query, variables, role="analyst")
            told = _replicas(records.take(2)[0]) == [replica]
            assert not told or analysts == 1, _moves(server, since)
        time.sleep(0.1)

    def refreshed() -> bool:
        records.settled()
        _ask(server, query, variables, role="masked")
        return _replicas(records.take(2)[0]) != [replica]

    _until(refreshed, server)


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


def _measured(boot: WorkerBoot, *asked: Any, seconds: float) -> tuple[float, float, float]:
    """``asked`` again and again on one connection for ``seconds``: the worker's CPU in ms and the
    requests a second, and the share of them the adapter answered."""
    query, variables = asked
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(boot.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(boot) as sock:
        sent = {"X-Provisa-Role": "analyst"}
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(boot)["served"], spent(), time.monotonic()
        count = 0
        while time.monotonic() - start < seconds:
            _send(sock, "POST", "/data/graphql", body, sent)
            count += 1
        took = time.monotonic() - start
        time.sleep(1.0)
        cpu = spent() - before
    return cpu / count * 1000, count / took, (_state(boot)["served"] - served) / count


def test_the_processors_time_a_kept_engine_read_takes(server, postgres, capsys):
    """By the kind of its replica's freshness: fresh, refreshed every few seconds under the reads,
    and an old copy whose refresh failed."""
    _query_log(server, False)
    _set(server, replication__retry_interval=600, replication__retry_interval_max=600)
    said = {}
    for kind, table in (("fresh", "trips"), ("refreshed", "brief_trips")):
        asked = _read(table)
        _until_kept(server, *asked)
        said[kind] = _measured(server, *asked, seconds=10)
    asked = _read("broken_trips")
    _until_kept(server, *asked)
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.broken_trips RENAME TO gone_trips")
        try:
            _until(lambda: b"old_copy_served" in _ask(server, *asked, **_PYTHONS).body, server)
            for _ in range(3):
                _ask(server, *asked)
            said["old, warned"] = _measured(server, *asked, seconds=10)
        finally:
            conn.execute("ALTER TABLE public.gone_trips RENAME TO broken_trips")
            _set(server, replication__retry_interval=1, replication__retry_interval_max=1)
    with capsys.disabled():
        for kind, (each, rate, share) in said.items():
            print(
                f"\nkept engine read, {kind}, query log off: {each:.3f} ms of CPU a request, "
                f"{rate:.0f} requests a second, {share:.1%} the adapter's"
            )
    for kind, (each, _rate, share) in said.items():
        assert each < 1.0 and share > 0.98, (kind, said)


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


def test_a_replicas_new_generation_moves_no_epoch():
    """A build that completed, or a probe that found the source unchanged, changes the facts each
    request is judged by, whoever read the record; only the copy ceasing to fit the model ends the
    kept reads of it (REQ-2404, amended 2026-12-14)."""
    view = ReplicaStateView()
    key = ("fares-pg", "public", "trips")
    built = datetime(2026, 12, 16, 12, tzinfo=UTC)
    view.read("default", key, _record(built))
    at = model_epochs.current()
    later = built + timedelta(minutes=5)
    for record in (_record(built), _record(later), _record(later, built + timedelta(hours=1))):
        for by_read in (True, False):
            view.read("default", key, record, by_read=by_read)
            assert view.known("default", key) == (True, record)
    assert model_epochs.current() == at
    view.await_definition("default", key, "e")
    assert model_epochs.current() != at
    at = model_epochs.current()
    view.await_definition("default", key, "e")
    assert model_epochs.current() == at
