# Copyright (c) 2026 Kenneth Stott
# Canary: 8a61d7f0-52cb-4e39-b1f4-0c9e37ad5b28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A repeated Bolt read is answered from its kept plan, its rows written by Rust as they are pulled,
and is the one Python gives: byte for byte, with the same audit record, for each role, on a
PostgreSQL source and on the PostgreSQL engine (REQ-2404, REQ-2194)."""

# Requirements: REQ-2404, REQ-2194, REQ-1949, REQ-074, REQ-2176, REQ-394

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections.abc import Collection, Iterator, Mapping
from types import MappingProxyType
from typing import Any
from unittest import mock

import psycopg
import pytest

from provisa.bolt import messages as msg
from provisa.bolt.kept import Facts, _is_document
from provisa.bolt.packstream import unpack
from provisa.bolt.session import BoltSession, _KeptAnswer
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.row_limit import RowLimit
from tests import bolt_graph as graph
from tests.embedded_pg import start_local_postgres
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_bolt_answer import _PACKED, _SETUP, Client, _table
from tests.unit.test_bolt_answer import postgres as postgres  # noqa: PLC0414 -- its fixture
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PARCELS_COLUMNS,
    _PASSWORD,
    Records,
    _connect,
    _launched,
    _locked,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
)

_MANY = "MATCH (m:Many) RETURN m.id AS id, m.label AS label ORDER BY id"
_ONE = "MATCH (m:Many {id: $id}) RETURN m.id AS id, m.label AS label"
#: A bookmark is its transaction's own.
_BOOKMARK = re.compile(rb"provisa:[0-9a-f]{32}")
#: Numbers inside JSON: an array's elements are read one by one, and a column's number is not.
_SPANS = (
    "CREATE TABLE public.spans (id integer PRIMARY KEY, ends double precision[]);"
    "INSERT INTO public.spans VALUES (1, '{0.5,1}'), (2, '{2}')"
)
#: Of a table with a JSON column, in JSON.
_DOCUMENTS = [q for q in _PACKED if "(p:Parcels) RETURN" in q and "p.seal" not in q]
_KINDS = [q for q in _PACKED if ":Rides)" not in q and q not in _DOCUMENTS]
#: A map made in the statement is DuckDB's to read where that is the engine, and is not kept.
_MAP = "MATCH (t:Trips) RETURN {id: t.id, zone: t.zone} AS m ORDER BY t.id"
_VERSIONS = pytest.mark.parametrize("version", [(5, 4), (4, 4)], ids=["bolt5", "bolt4"])


def _database(on: str) -> str:
    return f"provisa_bolt_kept_{on}"


@pytest.fixture(scope="module", params=["source", "engine"])
def on(request) -> str:
    """What answers the reads: the tables' own source, or the PostgreSQL engine from its copies."""
    return request.param


@contextlib.contextmanager
def _serving(
    postgres: Any,
    on: str,
    database: str,
    *,
    rules: tuple[dict[str, str], ...] = (),
    seen_by: Collection[str] = (),
    pool_max: int = 1,
    setup: Collection[str] = (),
    also: Collection[dict[str, Any]] = (),
    told: Mapping[str, str] = MappingProxyType({}),
    **more: Any,
) -> Iterator[WorkerBoot]:
    """``pool_max``: the source's connections. With one, a read that kept it would leave the next
    without. ``setup`` and ``also``: what is made in the source beside the tables here, and the
    tables registered of it. ``told``: the server's environment beside its engine's."""
    env = {"PROVISA_ENGINE": "duckdb"}
    if on == "engine":
        env = {
            "PROVISA_ENGINE": "pg",
            "PROVISA_ENGINE_URL": postgres.dsn(database),
            "PROVISA_MATERIALIZE_URL": postgres.dsn(database),
        }
    sales = _config("127.0.0.1", postgres.port, database)["sources"][0]
    tables = [
        *graph.tables("fares-pg"),
        _table("fares-pg", "parcels", _PARCELS_COLUMNS),
        _table("fares-pg", "many", {"id": "integer", "score": "decimal(12,1)", "label": "varchar"}),
        _table("fares-pg", "boxes", {"id": "integer", "tags": "text[]", "seen": "timestamptz[]"}),
        _table("fares-pg", "spans", {"id": "integer", "ends": "double[]"}),
        _table("fares-pg", "vast", {"id": "integer", "held": "decimal(25,0)"}),
        *also,
    ]
    for table in tables:
        for column in table["columns"]:
            column["visible_to"] = [*column["visible_to"], *seen_by]
    if on == "engine":
        tables = [{**table, "replicate": 0, "cache_ttl": 3600} for table in tables]
    with _launched(
        postgres,
        database,
        env={**env, **told},
        setup=";".join([_SETUP, graph.SETUP, _SPANS, *setup]),
        columns=({"name": "paid", "data_type": "money"},),
        tables=tuple(tables),
        app="tests.bolt_answer_main:app",
        federation_engine="pg" if on == "engine" else "duckdb",
        relationships=graph.RELATIONSHIPS,
        rls_rules=[
            graph.RULE,
            {
                "description": "Test rule.",
                "table_id": "trips",
                "role_id": "masked",
                "filter": "id <> 3",
            },
            *rules,
        ],
        sources=[
            sales,
            {
                **sales,
                "id": "fares-pg",
                "gql_naming_convention": "hasura-default",
                "pool_min": 1,
                "pool_max": pool_max,
            },
        ],
        **more,
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def server(postgres, on):
    with _serving(postgres, on, _database(on)) as boot:
        yield boot


def _keep(boot: WorkerBoot, keep: bool) -> int:
    """Have the reads that follow kept and answered from kept reads, or by Python alone; how many
    RUNs were answered from one since the last call."""
    return _counts(boot, keep).get("kept", 0)


def _counts(boot: WorkerBoot, keep: bool, *, late: bool = False) -> dict[str, int]:
    """As :func:`_keep`; what was counted since the last call: of RUNs, the ``kept`` and those left
    to Python (``pythons``). ``late``: the debug-trace windows that served a read have passed their
    time (``trace_scope.SNAPSHOT_TTL_SECONDS``) once it is to be kept."""
    with _connect(boot) as sock:
        body = json.dumps({"rows": False, "keep": keep, "late": late}).encode()
        answer = _send(sock, "PUT", "/test/bolt", body, {})
    assert answer.status == 200
    return json.loads(answer.body)


def _whole(client: Client, query: str, given: dict[str, Any], *, ordered: bool = True) -> Any:
    """Every message that answers the RUN and a PULL of all its records. ``ordered``: whether the
    statement says the order of them."""
    (ran,) = client.said(msg.RUN, query, given, {})
    if ran[1] != msg.SUCCESS:
        assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
        return ran
    *records, end = _said(client, msg.PULL, {"n": -1})
    if end[1] != msg.SUCCESS:
        assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
    return ran, records if ordered else sorted(records), end


def _said(client: Client, tag: int, *fields: Any) -> list[bytes]:
    return [_BOOKMARK.sub(b"provisa:", m) for m in client.said(tag, *fields)]


def _made_kept(boot: WorkerBoot, client: Client, query: str, **given: Any) -> None:
    """Reads are kept from here on, and this one is answered from the kept one. It takes Python a
    few answers: the first to a person begins their graph session, known to hold nothing once read
    again (REQ-2176), and none is kept while the debug-trace windows are being read (REQ-1910)."""
    _keep(boot, True)
    for _ in range(6):
        _whole(client, query, given)
        if _keep(boot, True):
            return
    raise AssertionError(f"{query}: {_state(boot)['why']}")


@_VERSIONS
@pytest.mark.parametrize("role", graph.ROLES)
def test_a_repeat_of_each_statement_is_answered_from_its_kept_plan(server, role, version):
    """With other values than it was kept with, as Python answers each."""
    wrong = []
    with Client(server, role, version) as client:
        for name, (query, values) in graph.STATEMENTS.items():
            ordered = "ORDER BY" in query
            asked = graph.turns(values, 4)
            _keep(server, False)
            pythons = [_whole(client, query, v, ordered=ordered) for v in asked]
            _made_kept(server, client, query, **asked[-1])
            kept = [_whole(client, query, v, ordered=ordered) for v in asked]
            served = _keep(server, False)
            if pythons != kept:
                wrong.append((name, "differs", pythons, kept))
            if served != len(asked):
                wrong.append((name, served, _state(server)["why"]))
    assert not wrong, "\n\n".join(str(w)[:1500] for w in wrong)


@_VERSIONS
@pytest.mark.parametrize("role", graph.ROLES)
def test_a_kept_read_of_each_kind_of_value_is_the_one_python_gives(server, on, role, version):
    wrong = []
    with Client(server, role, version) as client:
        for query in [*_KINDS, _MAP] if on == "engine" else _KINDS:
            _keep(server, False)
            python = _whole(client, query, {})
            _made_kept(server, client, query)
            kept = _whole(client, query, {})
            served = _keep(server, False)
            if kept != python:
                wrong.append((query, "differs", python, kept))
            if served != 1:
                wrong.append((query, served, _state(server)["why"]))
    assert not wrong, "\n\n".join(str(w)[:1500] for w in wrong)


@pytest.mark.parametrize("statement", ["fk_count", "aggregate_2hops"])
def test_a_small_table_is_read_and_its_rows_are_not_put_into_the_statement(server, statement):
    """REQ-236: the engine's reads of one have its rows held for the next, which is Python's to
    judge. A read kept here has none held, however often it is asked and by whom."""
    query, values = graph.STATEMENTS[statement]
    for role in graph.ROLES:
        with Client(server, role, (5, 4)) as client:
            _keep(server, False)
            for value in graph.turns(values, 4):
                _whole(client, query, value)
            time.sleep(1)  # as long as holding five rows takes, and more
            _made_kept(server, client, query, **values[0])
            for value in graph.turns(values, 20):
                _whole(client, query, value)
            assert _keep(server, False) == 20, (role, _state(server)["why"])


def test_the_roles_rules_and_masks_hold(server):
    query = "MATCH (p:People) RETURN p.age AS age, p.name AS name ORDER BY p.id"
    seen = {}
    for role in ("org_admin", "masked"):
        with Client(server, role, (5, 4)) as client:
            _made_kept(server, client, query)
            _, records, _ = _whole(client, query, {})
            assert _keep(server, False) == 1
            seen[role] = [unpack(r[2:]) for r in records]
    assert len(seen["org_admin"]) == 40
    assert seen["org_admin"][0] == [19, "person 1"]
    assert seen["masked"] and len(seen["masked"]) < 40
    assert all(age < 23 and name == "***" for age, name in seen["masked"])


@pytest.mark.parametrize("pull", [1, 7, 300, 1000, 1024, 1250, 2500, 2501])
def test_a_client_pulls_as_many_records_as_it_asks_for(server, pull):
    """The last PULL says there are no more, where the records end just there too."""
    answers = []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        for keep in (False, True):
            _keep(server, keep)
            said = _said(client, msg.RUN, _MANY, {}, {})
            more = True
            while more:
                part = _said(client, msg.PULL, {"n": pull})
                more = unpack(part[-1][2:]).get("has_more", False)
                said += part
            answers.append(said)
        assert _keep(server, False) == 1
    assert answers[0] == answers[1]


def test_records_are_passed_over_as_python_passes_them(server):
    answers = []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        for keep in (False, True):
            _keep(server, keep)
            said = _said(client, msg.RUN, _MANY, {}, {})
            said += _said(client, msg.PULL, {"n": 3})
            said += _said(client, msg.DISCARD, {"n": 1500})
            said += _said(client, msg.PULL, {"n": 2})
            said += _said(client, msg.DISCARD, {"n": -1})
            answers.append(said)
        assert _keep(server, False) == 1
    assert answers[0] == answers[1]


def test_several_results_of_a_transaction_are_pulled_by_their_qids(server):
    """Each RUN reads on the source's one connection, which the open one before gave back."""
    answers = []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _made_kept(server, client, _ONE, id=4)
        for keep in (False, True):
            _keep(server, keep)
            said = _said(client, msg.BEGIN, {})
            said += _said(client, msg.RUN, _MANY, {}, {})
            said += _said(client, msg.PULL, {"n": 5})
            said += _said(client, msg.RUN, _ONE, {"id": 9}, {})
            said += _said(client, msg.RUN, _MANY, {}, {})
            said += _said(client, msg.PULL, {"n": 2, "qid": 0})
            said += _said(client, msg.PULL, {"n": -1, "qid": 1})
            said += _said(client, msg.PULL, {"n": -1, "qid": 0})
            said += _said(client, msg.PULL, {"n": 1100, "qid": 2})
            said += _said(client, msg.PULL, {"n": -1, "qid": 2})
            said += _said(client, msg.COMMIT)
            answers.append(said)
        assert _keep(server, False) == 3
    assert answers[0] == answers[1]


_ENDS: dict[str, tuple[bool, tuple[Any, ...] | None]] = {
    "reset": (False, (msg.RESET,)),
    "discard": (False, (msg.DISCARD, {"n": -1})),
    "commit": (True, (msg.COMMIT,)),
    "rollback": (True, (msg.ROLLBACK,)),
    "gone": (False, None),
}


def _running(conn: psycopg.Connection) -> list[tuple[str, str, str]]:
    """The statements of clients that read ``many`` and are not over: whose each is, its state and
    its text. The server's own vacuum of the table names it too and is no client's."""
    return conn.execute(
        "SELECT backend_type, state, query FROM pg_stat_activity "
        "WHERE datname = current_database() AND backend_type = 'client backend' "
        "AND state <> 'idle' AND query LIKE '%many%' AND pid <> pg_backend_pid()"
    ).fetchall()


@pytest.mark.parametrize("how", _ENDS)
def test_an_answer_half_read_gives_its_connection_back_and_records_what_was_given(
    server, postgres, on, how
):
    """REQ-074: its record says the ten rows its client was given, by either path; the next read is
    right, on a source of one connection, and no statement of the first runs on."""
    in_transaction, end = _ENDS[how]
    recorded = []
    for keep in (False, True):
        with Client(server, "org_admin", (5, 4)) as client:
            _made_kept(server, client, _MANY)
            _keep(server, keep)
            records = Records(server)
            if in_transaction:
                client.said(msg.BEGIN, {})
            assert client.said(msg.RUN, _MANY, {}, {})[-1][1] == msg.SUCCESS
            assert len(client.said(msg.PULL, {"n": 10})) == 11
            if end is not None:
                assert client.said(*end)[-1][1] in (msg.SUCCESS, msg.FAILURE)
        recorded += records.take(1)
        assert _keep(server, True) == int(keep)
        with Client(server, "org_admin", (5, 4)) as client:
            for _ in range(2):
                _, whole, _ = _whole(client, _MANY, {})
                assert [unpack(r[2:])[0] for r in whole] == list(range(1, 2501))
        assert _keep(server, False) == 1
        records.take(2)
    assert recorded[0] == recorded[1]
    assert recorded[1]["row_count"] == 10
    with psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn:
        assert _running(conn) == []


def test_a_read_is_kept_though_the_trace_windows_passed_their_time_as_it_was_answered(server):
    """Unit run 53219982788: a person's first read was served under windows read almost 5 s before,
    which had passed their time once it was to be kept. It was not, nor was its session granted the
    reads kept for its role, and Python answered the next read too (REQ-2404, REQ-1910)."""
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
    with Client(server, "org_admin", (5, 4)) as client:
        _counts(server, True, late=True)
        for _ in range(2):
            _whole(client, _MANY, {})
        assert _keep(server, False) == 1, _state(server)["why"]


def test_only_a_clients_statement_is_taken_for_a_read_that_runs_on():
    """The server vacuums a table that was just filled, and lists the worker that does as active on
    a statement that names the table. Here one is kept at it while a client's read is not over."""
    with contextlib.ExitStack() as stack:
        pg = start_local_postgres(settings={"autovacuum_naptime": "1s"})
        stack.callback(pg.stop)
        watch = stack.enter_context(psycopg.connect(pg.dsn(), autocommit=True))
        # It sleeps after each page it reads, and starts for any row inserted.
        watch.execute(
            "CREATE TABLE many (id integer, label text) WITH (autovacuum_vacuum_cost_limit = 1, "
            "autovacuum_vacuum_cost_delay = 100, autovacuum_vacuum_insert_threshold = 0, "
            "autovacuum_vacuum_insert_scale_factor = 0)"
        )
        watch.execute("INSERT INTO many SELECT n, repeat('x', 500) FROM generate_series(1, 5000) n")

        def vacuumed() -> bool:
            return bool(
                watch.execute(
                    "SELECT FROM pg_stat_activity WHERE backend_type = 'autovacuum worker' "
                    "AND state = 'active' AND query LIKE '%many%'"
                ).fetchall()
            )

        _until(vacuumed)
        assert _running(watch) == []
        reader = stack.enter_context(psycopg.connect(pg.dsn()))
        read = "SELECT id FROM many LIMIT 1"
        reader.execute(read)  # its transaction is open still
        assert _running(watch) == [("client backend", "idle in transaction", read)]
        assert vacuumed(), "the vacuum ended before the client's read was looked for"


@pytest.mark.parametrize("on", ["engine"], indirect=True)
def test_an_index_built_on_one_table_s_copy_ends_the_kept_reads_of_that_table_alone(server):
    """The engine's reads are stated by the indexes of the copies they read, which a worker reads
    after they are built (``source_indexes.read_copies``)."""
    people = "MATCH (p:People) RETURN p.id AS id, p.age AS age ORDER BY id"
    with Client(server, "org_admin", (5, 4)) as client:
        _keep(server, False)
        pythons = {query: _whole(client, query, {}) for query in (_MANY, people)}
        for query in pythons:
            _made_kept(server, client, query)
        with _connect(server) as sock:
            body = json.dumps({"table": "people"}).encode()
            changed = _send(sock, "PUT", "/test/index", body, {})
        # Those of its key and of the column its relationship joins by were built.
        assert (changed.status, json.loads(changed.body)) == (200, 2)
        assert _whole(client, _MANY, {}) == pythons[_MANY]
        assert _keep(server, True) == 1, _state(server)["why"]
        assert _whole(client, people, {}) == pythons[people]
        assert _keep(server, True) == 0
        _made_kept(server, client, people)
        assert _whole(client, people, {}) == pythons[people]
        assert _keep(server, False) == 1


_NODES = "MATCH (m:Many) RETURN m ORDER BY m.id"


@pytest.mark.parametrize("pull", [None, 10], ids=["none pulled", "ten pulled"])
@pytest.mark.parametrize("role", ["analyst", "org_admin"], ids=["row limit", "no limit"])
def test_half_read_answers_leave_the_next_read_a_connection(server, role, pull):
    """As many clients as the engine's pool has connections, and ten times the source's, have not
    pulled all of theirs. A second round finds what the first gave back."""
    for _ in range(2):
        with contextlib.ExitStack() as stack:
            clients = [stack.enter_context(Client(server, role, (5, 4))) for _ in range(10)]
            for client in clients:
                _made_kept(server, client, _NODES)
            other = stack.enter_context(Client(server, "analyst", (5, 4)))
            _made_kept(server, other, _ONE, id=1)
            for client in clients:
                assert client.said(msg.RUN, _NODES, {}, {})[-1][1] == msg.SUCCESS
                if pull is not None:
                    assert len(client.said(msg.PULL, {"n": pull})) == pull + 1
            began = time.monotonic()
            _, records, _ = _whole(other, _ONE, {"id": 9})
            assert time.monotonic() - began < 5
            assert [unpack(r[2:])[0] for r in records] == [9]
            for client in clients:
                rest = client.said(msg.PULL, {"n": -1})
                assert rest[-1][1] == msg.SUCCESS
                whole = 100 if role == "analyst" else 2500
                assert len(rest) - 1 == whole - (pull or 0)
            assert _keep(server, False) == 11


def _open_read(half_read: threading.BoundedSemaphore, limit: int | None) -> _KeptAnswer:
    bound = None if limit is None else RowLimit(limit, "role")
    facts = Facts([], bound, "direct", "postgres", None, None, half_read)
    open_read = _KeptAnswer(mock.Mock(), mock.Mock(), facts)
    assert open_read.wait() is open_read.waits
    return open_read


def test_only_part_of_a_pool_waits_for_clients_and_only_with_large_answers():
    half_read = threading.BoundedSemaphore(1)
    assert not _open_read(half_read, 1024).waits
    first = _open_read(half_read, 1025)
    assert first.waits
    assert not _open_read(half_read, None).waits
    first.let_go()
    first.let_go()  # once: a second would raise
    assert _open_read(half_read, None).waits
    assert not _open_read(threading.BoundedSemaphore(0), None).waits


def test_an_answer_that_ends_lets_another_wait():
    half_read = threading.BoundedSemaphore(1)
    result = mock.Mock(owed=None, kept=_open_read(half_read, None))
    BoltSession._settle(result)
    assert result.kept is None
    assert _open_read(half_read, None).waits


@pytest.mark.parametrize(
    ("query", "given"),
    [
        (_MANY, {}),
        (_ONE, {"id": 7}),
        (_ONE, {"id": -1}),
        ("MATCH (t:Trips) RETURN t ORDER BY t.id", {}),
        ("MATCH (t:Trips) RETURN 1 / (t.id - 1) AS x", {}),
    ],
    ids=["cut at the row limit", "one row", "no row", "nodes", "refused by its source"],
)
def test_the_audit_record_is_the_one_python_writes(server, query, given):
    recorded = []
    with Client(server, "analyst", (5, 4)) as client:
        _keep(server, True)
        for _ in range(2):
            _whole(client, query, given)
        for keep in (False, True):
            _keep(server, keep)
            records = Records(server)
            _whole(client, query, given)
            recorded += records.take(1)
    _keep(server, False)
    assert recorded[0] == recorded[1]
    # REQ-1174: an answer's bytes are on its record, a refusal's has none.
    assert recorded[1]["bytes_sent"] == (recorded[1]["status_code"] == 200)


@pytest.mark.parametrize("limit", [2499, 2500, 2501])
def test_an_answer_says_it_was_cut_when_a_row_was_left_out(server, limit):
    """REQ-1949: the row past the limit is asked for, and given to nobody."""
    with Client(server, "analyst", (5, 4)) as client:
        _set(server, limits__default_row_limit=limit)
        try:
            _keep(server, False)
            python = _whole(client, _MANY, {})
            _made_kept(server, client, _MANY)
            kept = _whole(client, _MANY, {})
            assert _keep(server, False) == 1
        finally:
            _set(server, limits__default_row_limit=None)
    assert kept == python
    _, records, end = kept
    assert len(records) == min(limit, 2500)
    told = [n["title"] for n in unpack(end[2:]).get("notifications", [])]
    assert told == (["statement.rows_cut"] if limit < 2500 else [])


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, on):
    recorded, answers = [], []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _set(server, limits__request_timeout=2)
        try:
            for keep in (False, True):
                _keep(server, keep)
                records = Records(server)
                with _reads_wait(server, on) as waiting:
                    start = time.monotonic()
                    answers.append(_whole(client, _MANY, {}))
                    assert 1.5 < time.monotonic() - start < 10
                    _until(lambda: waiting() == 0)  # noqa: B023 -- called here
                recorded += records.take(1)
        finally:
            _set(server, limits__request_timeout=None)
        _keep(server, False)
        assert len(_whole(client, _MANY, {})[1]) == 2500
    assert b"TransactionTimedOut" in answers[0]
    assert answers[0] == answers[1]
    assert recorded[0] == recorded[1]


def _read_tables(conn: Any, on: str, table: str) -> list[str]:
    """What the reads of ``table`` read: it, or the engine's copy of it."""
    if on == "source":
        return [f"public.{table}"]
    copies = conn.execute(
        "SELECT format('%%I.%%I', schemaname, tablename) FROM pg_tables "
        "WHERE tablename LIKE %s AND schemaname <> 'public'",
        [f"%{table}%"],
    ).fetchall()
    assert copies, "the engine holds no copy of it"
    return [copy for (copy,) in copies]


@contextlib.contextmanager
def _reads_wait(boot: WorkerBoot, on: str) -> Iterator[Any]:
    """Every read of ``many`` waits, of the table or of the engine's copy of it."""
    if on == "source":
        with _locked(boot, "many") as waiting:
            yield waiting
        return
    with psycopg.connect(boot.url.replace("postgresql+psycopg", "postgresql")) as holder:
        for copy in _read_tables(holder, on, "many"):
            holder.execute(f"LOCK TABLE {copy} IN ACCESS EXCLUSIVE MODE".encode())
        with psycopg.connect(
            boot.url.replace("postgresql+psycopg", "postgresql"), autocommit=True
        ) as watcher:

            def waiting() -> int:
                row = watcher.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND datname = current_database() AND query LIKE '%many%'"
                ).fetchone()
                assert row is not None
                return row[0]

            yield waiting
        holder.rollback()


def test_nodes_first_seen_by_a_kept_read_get_their_numbers(postgres, on):
    """REQ-394: each way starts with none registered, and leaves the same ones. On a server of its
    own: a number is for good, and one that has given some keeps them."""
    database = f"provisa_bolt_numbers_{on}"
    query = "MATCH p = (a:People {id: $id})-[k:KNOWS]->(b:People) RETURN a, k, b, p ORDER BY b.id"
    left = []
    with (
        _serving(postgres, on, database) as server,
        psycopg.connect(postgres.dsn(database), autocommit=True) as conn,
        Client(server, "org_admin", (5, 4)) as client,
    ):
        (schema,) = conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'node_ids'"
        ).fetchone()
        _made_kept(server, client, query, id=1)
        for keep in (False, True):
            _keep(server, keep)
            conn.execute(
                f'TRUNCATE "{schema}".node_ids, "{schema}".rel_ids RESTART IDENTITY'.encode()
            )
            answer = _whole(client, query, {"id": 30})
            left.append(
                [answer]
                + [
                    conn.execute(f'SELECT * FROM "{schema}".{of} ORDER BY id'.encode()).fetchall()
                    for of in ("node_ids", "rel_ids")
                ]
            )
        assert _keep(server, False) == 1
    assert left[0][1], "none registered"
    assert left[0] == left[1]


@pytest.mark.parametrize(
    ("query", "table", "nan", "was"),
    [
        ("MATCH (t:Trips) RETURN t ORDER BY t.id", "trips", "distance = 'NaN'", "distance = NULL"),
        ("MATCH (s:Spans) RETURN s ORDER BY s.id", "spans", "ends = '{NaN}'", "ends = '{2}'"),
    ],
    ids=["a number", "in an array"],
)
def test_a_number_json_has_no_form_for_is_given_as_python_gives_it(
    server, postgres, on, query, table, nan, was
):
    if on == "engine":
        # Its copy of an array is JSON, which a node of it is not read from there, by either path.
        query, table = "MATCH (t:Trips) RETURN t ORDER BY t.id", "trips"
        nan, was = "distance = 'Infinity'", "distance = NULL"
    answers, recorded = [], []
    with (
        psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn,
        Client(server, "org_admin", (5, 4)) as client,
    ):
        _made_kept(server, client, query)
        conn.execute(f"UPDATE public.{table} SET {nan} WHERE id = 2".encode())
        try:
            for keep in (False, True):
                _keep(server, keep)
                records = Records(server)
                answers.append(_whole(client, query, {}))
                recorded += records.take(1)
        finally:
            conn.execute(f"UPDATE public.{table} SET {was} WHERE id = 2".encode())
        assert _keep(server, False) == 1
    assert answers[0] == answers[1]
    assert recorded[0] == recorded[1]


@pytest.mark.parametrize(
    ("registered", "native", "document"),
    [
        ("varchar", None, False),
        ("varchar", "varchar(20)", False),
        ("jsonb", None, True),
        ("text[]", None, False),
        ("json", "jsonb", True),
        ("json", "text[]", False),
        ("json", "double precision[]", False),
        ("json", "jsonb[]", True),
        ("json", "hstore", True),
        ("json", "hstore[]", True),
        ("json", "a_composite[]", True),
        ("json", "array(map(varchar,int))", True),
    ],
)
def test_a_column_that_may_hold_a_map_is_known_by_its_type(registered, native, document):
    column = ColumnMetadata("held", registered, True, native_type=native)
    assert _is_document(column) is document


@pytest.mark.parametrize("tags", ['{"virtual": true}', '{"nodes": [], "edges": []}'])
def test_json_that_may_hold_a_stored_document_is_python_to_write(server, postgres, on, tags):
    """What such a document is taken for is decided by its value, in whatever row it comes."""
    with (
        psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn,
        Client(server, "org_admin", (5, 4)) as client,
    ):
        tables = _read_tables(conn, on, "parcels")
        for table in tables:
            conn.execute(
                f"INSERT INTO {table} (id) SELECT n FROM generate_series(1000, 1099) n".encode()
            )
        try:
            for query in _DOCUMENTS:
                _keep(server, True)
                for _ in range(3):
                    _whole(client, query, {})
                for table in tables:
                    conn.execute(f"UPDATE {table} SET tags = %s WHERE id = 1099".encode(), [tags])
                after = _whole(client, query, {})
                assert _keep(server, False) == 0
                assert after == _whole(client, query, {})
                for table in tables:
                    conn.execute(f"UPDATE {table} SET tags = NULL WHERE id = 1099".encode())
        finally:
            for table in tables:
                conn.execute(f"DELETE FROM {table} WHERE id >= 1000".encode())


def test_a_kept_answer_pulled_after_its_deadline_ends_as_python_ends_it(server):
    recorded, answers = [], []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _set(server, limits__request_timeout=2)
        try:
            _made_kept(server, client, _MANY)
            for keep in (False, True):
                _keep(server, keep)
                records = Records(server)
                said = _said(client, msg.RUN, _MANY, {}, {}) + _said(client, msg.PULL, {"n": 5})
                time.sleep(2.5)
                said += _said(client, msg.PULL, {"n": -1})
                answers.append(said)
                assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
                recorded += records.take(1)
            assert _keep(server, False) == 1
        finally:
            _set(server, limits__request_timeout=None)
        assert len(_whole(client, _MANY, {})[1]) == 2500
    assert b"TransactionTimedOut" in answers[0][-1]
    assert answers[0] == answers[1]
    assert recorded[0] == recorded[1]


def test_a_run_python_answers_leaves_the_kept_result_before_it_open(server):
    answers = []
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        for keep in (False, True):
            _keep(server, keep)
            said = _said(client, msg.BEGIN, {})
            said += _said(client, msg.RUN, _MANY, {}, {})
            said += _said(client, msg.PULL, {"n": 5})
            said += _said(
                client,
                msg.RUN,
                "MATCH (m:Many) WHERE m.id IN $ids RETURN m.id AS id ORDER BY id",
                {"ids": [3, 4 + keep]},
                {},
            )
            said += _said(client, msg.PULL, {"n": 1, "qid": 1})
            said += _said(client, msg.PULL, {"n": -1, "qid": 0})
            said += _said(client, msg.DISCARD, {"n": -1, "qid": 1})
            said += _said(client, msg.COMMIT)
            answers.append(said)
        assert _keep(server, False) == 1
    assert answers[0] == answers[1]


def test_a_failure_of_a_result_set_aside_is_told_when_it_is_pulled(server):
    """Its rows are read whole before the next RUN is answered, which it does not disturb."""
    failing = "MATCH (m:Many) WHERE m.id < $top RETURN 1 / (m.id - 2400) AS x"
    with Client(server, "org_admin", (5, 4)) as client:
        _made_kept(server, client, failing, top=2000)
        _made_kept(server, client, _ONE, id=4)
        _keep(server, False)
        python = client.said(msg.RUN, failing, {"top": 2450}, {})[-1]
        client.said(msg.RESET)
        _keep(server, True)
        client.said(msg.BEGIN, {})
        (ran,) = client.said(msg.RUN, failing, {"top": 2450}, {})
        assert ran[1] == msg.SUCCESS
        assert client.said(msg.RUN, _ONE, {"id": 9}, {})[-1][1] == msg.SUCCESS
        records = client.said(msg.PULL, {"n": -1, "qid": 1})
        assert unpack(records[0][2:])[0] == 9
        assert client.said(msg.PULL, {"n": -1, "qid": 0})[-1] == python
        client.said(msg.RESET)
        assert _keep(server, False) == 2
        assert len(_whole(client, _MANY, {})[1]) == 2500


def test_a_value_that_is_not_like_the_kept_one_is_answered_as_python_answers_it(server):
    values: list[Any] = [7, 7.0, "7", None, True, 2**40, 2**62, [7], {"a": 1}]
    with Client(server, "org_admin", (5, 4)) as client:
        _keep(server, False)
        pythons = [_whole(client, _ONE, {"id": v}) for v in values]
        _made_kept(server, client, _ONE, id=7)
        assert [_whole(client, _ONE, {"id": v}) for v in values] == pythons
        # Each again: what was kept of one answers no other.
        assert [_whole(client, _ONE, {"id": v}) for v in reversed(values)] == pythons[::-1]
        _keep(server, False)


def test_a_change_of_the_model_reaches_an_open_connection(server):
    with Client(server, "analyst", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _set(server, limits__default_row_limit=3)
        try:
            _, records, _ = _whole(client, _MANY, {})
            assert len(records) == 3
        finally:
            _set(server, limits__default_row_limit=None)
            _keep(server, False)


# -- callers who sign in --------------------------------------------------------------------------


class _SignedIn(Client):
    """A connection of a person who signs in with a password."""

    def said(self, tag: int, *fields: Any) -> list[bytes]:
        if tag == msg.LOGON or tag == msg.HELLO and "principal" in fields[0]:  # before Bolt 5
            fields = ({**fields[0], "credentials": _PASSWORD},)
        return super().said(tag, *fields)


@pytest.fixture(scope="module")
def secured(postgres):
    with _serving(
        postgres,
        "source",
        "provisa_bolt_kept_secured",
        auth={**_AUTH, "default_role": "analyst"},
    ) as boot:
        yield boot


def test_a_signed_in_callers_kept_read_is_recorded_as_python_does(secured):
    recorded = []
    _signed_in(secured, "bolt-reader", "analyst")
    with _SignedIn(secured, "bolt-reader", (5, 4)) as client:
        _made_kept(secured, client, _ONE, id=1)
        for keep in (False, True):
            _keep(secured, keep)
            records = Records(secured)
            _whole(client, _ONE, {"id": 3})
            recorded += records.take(1)
        assert _keep(secured, False) == 1
    assert recorded[0] == recorded[1]
    assert recorded[1]["user_id"] == "bolt-reader"


@pytest.mark.parametrize(
    "gone",
    [
        "DELETE FROM user_role_assignments WHERE user_id = '{0}'",
        "UPDATE public.local_users SET is_active = false WHERE id = '{0}'",
    ],
    ids=["grant", "account"],
)
def test_a_revocation_holds_within_five_seconds_on_an_open_connection(secured, gone):
    name = f"bolt-revoked-{gone.split()[0].lower()}"
    _signed_in(secured, name, "analyst")
    with _SignedIn(secured, name, (5, 4)) as client:
        _made_kept(secured, client, _ONE, id=1)
        _write(secured, gone.format(name))
        saved = time.monotonic()
        answered = 0
        while True:
            began = time.monotonic()
            try:
                (ran,) = client.said(msg.RUN, _ONE, {"id": 2}, {})
            except AssertionError as closed:
                assert "the server closed the connection" in str(closed)  # noqa: PT017
                break
            except ConnectionResetError:  # how macOS says the server closed it
                break
            if ran[1] != msg.SUCCESS:
                break
            assert began - saved < 5
            client.said(msg.PULL, {"n": -1})
            answered += 1
    # Until then, from the kept read. The server reads what changed once a second
    # (access_watch.EVERY_S): when it does so before the first RUN, that one is refused.
    assert _keep(secured, False) > 0 or not answered


def test_what_a_graph_session_holds_is_python_to_read(secured):
    """REQ-2176: once the caller has made a node, their reads are read with their graph session."""
    _signed_in(secured, "bolt-maker", "analyst")
    query = "MATCH (n:Cities) RETURN n.id AS id, n.name AS name ORDER BY id"
    with _SignedIn(secured, "bolt-maker", (5, 4)) as client:
        _made_kept(secured, client, query)
        before = _whole(client, query, {})
        _whole(client, "CREATE (:Note {text: 'mine'})", {})
        _keep(secured, True)
        assert _whole(client, query, {}) == before
        _, records, _ = _whole(client, "MATCH (n:Note) RETURN n.text AS text", {})
        assert [unpack(r[2:]) for r in records] == [["mine"]]
        assert _keep(secured, False) == 0


# -- rules on the caller's own values -------------------------------------------------------------


def test_people_of_one_role_each_read_their_own_rows(postgres, on):
    """A row rule that compares a column with who asks, or with an attribute of theirs: one kept
    read, given each caller's value."""
    names = ["owner", "holder"]
    query = "MATCH (m:Many) WHERE m.id <= 6 RETURN m.id AS id ORDER BY id"
    with _serving(
        postgres,
        on,
        f"provisa_bolt_own_{on}",
        auth={**_AUTH, "default_role": "analyst"},
        roles=[
            {
                "id": name,
                "description": "Test role.",
                "capabilities": ["query_development"],
                "domain_access": ["*"],
            }
            for name in ("masked", *names)
        ],
        rules=(
            {
                "description": "Test rule.",
                "table_id": "many",
                "role_id": "owner",
                "filter": "label = current_setting('provisa.user_id')",
            },
            {
                "description": "Test rule.",
                "table_id": "many",
                "role_id": "holder",
                "filter": "id = CAST(current_setting('provisa.badge') AS INTEGER)",
            },
        ),
        seen_by=names,
    ) as boot:
        people = {
            "row 2": ("owner", [2]),
            "row 5": ("owner", [5]),
            "carol": ("holder", [3]),
            "dave": ("holder", [4]),
        }
        _write(
            boot,
            "INSERT INTO user_attributes (user_id, name, value) "
            "VALUES ('carol', 'badge', '3'), ('dave', 'badge', '4')",
        )
        for name, (role, _) in people.items():
            _signed_in(boot, name, role)
        with contextlib.ExitStack() as stack:
            clients = {n: stack.enter_context(_SignedIn(boot, n, (5, 4))) for n in people}
            for client in clients.values():
                # The attributes are in force once the server has read its model again.
                _until(lambda: len(_whole(client, query, {})[1]) == 1)  # noqa: B023 -- called here
            for client in clients.values():
                _made_kept(boot, client, query)
            for _ in range(3):
                for name, client in clients.items():
                    ran, records, _ = _whole(client, query, {})
                    assert [unpack(r[2:])[0] for r in records] == people[name][1], name
            # A sign-in is read again every few seconds, and the RUN after that is Python's.
            assert _keep(boot, False) >= 2 * len(people)
