# Copyright (c) 2026 Kenneth Stott
# Canary: a8f63a86-0ef8-4ae6-aa3a-ea1d6bf03a7a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2444: a DIRECT read of a SQLite source is kept for the compiled HTTP adapter, which reads
the file with its own SQLite driver, and is answered and recorded as Python answers and records it.

A server of its own, with the default demo's pet store file and a file of this test's own as its
sources. Each request is sent both ways: one with a ``baggage`` header is always Python's
(tests/unit/test_http_graphql_adapter.py)."""

# Requirements: REQ-2444, REQ-2404

from __future__ import annotations

import json
import shutil
import sqlite3
import statistics
import threading
import time
import warnings
import urllib.parse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil
import pytest

from provisa.federation.runtime_support import _STREAM_BATCH_ROWS
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    Records,
    _ask,
    _connect,
    _kept,
    _launched,
    _query_log,
    _send,
    _set,
    _state,
    _stays_kept,
    _until,
    _with_stats,
    postgres,  # noqa: F401 -- the fixture the servers are launched on
)

_DEMO_FILE = Path(__file__).resolve().parents[2] / "demo" / "files" / "pet_store.sqlite"
_ROLES = ["org_admin", "analyst", "masked"]

#: The demo's pets, as its configuration registers them.
_PETS_COLUMNS = {
    "id": "integer",
    "name": "varchar",
    "species": "varchar",
    "breed_name": "varchar",
    "price": "double",
    "available": "integer",
}

#: A file whose columns hold, row by row, values of every storage class SQLite has.
_ODD_TABLE = """
CREATE TABLE odds (id INTEGER PRIMARY KEY, anything, big INTEGER, ratio REAL, seal BLOB, at TEXT);
INSERT INTO odds VALUES
    (1, 7, 9223372036854775807, 0.1, x'00ff', '2024-01-01 10:00:00'),
    (2, 'text é "q" \\', -9223372036854775808, 1e300, x'', '2024-01-01T10:00:00'),
    (3, 2.5, 0, -0.0, NULL, NULL),
    (4, NULL, NULL, NULL, x'61', NULL),
    (5, 'a' || char(0) || 'b', 9007199254740993, 3.0, NULL, '2024-06-01 00:00:00');
CREATE TABLE many (id INTEGER PRIMARY KEY, label TEXT);
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 90000)
INSERT INTO many SELECT i, 'label ' || i FROM n;
CREATE TABLE steps (most INTEGER);
INSERT INTO steps VALUES (1);
CREATE VIEW slow AS WITH RECURSIVE n(i) AS
    (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < (SELECT most FROM steps))
    SELECT count(*) AS id FROM n;
"""
_ODD_COLUMNS = {
    "id": "integer",
    "anything": "varchar",
    "big": "bigint",
    "ratio": "double",
    "seal": "varbinary",
    "at": "timestamp",
}


def _table(source: str, schema: str, name: str, columns: dict[str, str], **more: Any) -> dict:
    price_masks = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": None}},
    ]
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": schema,
        "table": name,
        "enable_aggregates": True,
        "columns": [
            {
                "name": column,
                "data_type": data_type,
                "visible_to": _ROLES,
                "is_primary_key": column == "id",
                **({"masks": price_masks} if column == "price" else {}),
            }
            for column, data_type in columns.items()
        ],
        **more,
    }


@contextmanager
def _served(postgres: Any, files: Path, database: str) -> Iterator[WorkerBoot]:  # noqa: F811
    shutil.copy(_DEMO_FILE, files / "pet_store.sqlite")
    with sqlite3.connect(files / "odd.sqlite") as conn:
        conn.executescript(_ODD_TABLE)
    conn.close()
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    convention = {"gql_naming_convention": "hasura-default"}
    pets = {"id": "pets-file", "type": "sqlite", "path": str(files / "pet_store.sqlite")}
    odd = {"id": "odd-file", "type": "sqlite", "path": str(files / "odd.sqlite")}
    visits = {"id": "integer", "pet_id": "integer", "visit_date": "varchar", "reason": "varchar"}
    with _launched(
        postgres,
        database,
        tables=(
            _table("pets-file", "pet_store", "pets", _PETS_COLUMNS),
            _table("pets-file", "pet_store", "pet_visits", visits),
            _table("odd-file", "odd", "odds", _ODD_COLUMNS),
            _table(
                "odd-file",
                "odd",
                "many",
                {"id": "integer", "label": "varchar"},
                write_grants=[{"role": "org_admin", "operation": "update", "columns": ["label"]}],
            ),
            _table("odd-file", "odd", "slow", {"id": "integer"}),
        ),
        sources=[
            sales,
            {**sales, "id": "fares-pg", **convention},
            {**pets, **convention},
            {**odd, **convention},
        ],
        rls_rules=[
            {
                "description": "Test rule.",
                "table_id": "pets",
                "role_id": "masked",
                "filter": "species <> 'cat'",
            }
        ],
        relationships=[
            {
                "id": "pet-visits",
                "source_table_id": "pets",
                "target_table_id": "pet_visits",
                "source_column": "id",
                "target_column": "pet_id",
                "cardinality": "one-to-many",
                "graphql_alias": "visits",
            }
        ],
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def files(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("sqlite-sources")


@pytest.fixture(scope="module")
def server(postgres, files):  # noqa: F811
    with _served(postgres, files, "provisa_kept_sqlite") as boot:
        yield boot


def _direct(server: WorkerBoot) -> None:
    """Once the types the files declare are read, which a build of the model leaves behind it."""
    _until(lambda: _state(server)["declared"] == 2)


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


_PETS_LIST = f"{{ pet_store_pets(order_by: {{id: asc}}) {{ {' '.join(_PETS_COLUMNS)} }} }}"
READS: dict[str, tuple[str, dict[str, Any] | None, int]] = {
    "the demo's pets": (_PETS_LIST, None, 1),
    "limited": ("{ pet_store_pets(order_by: {id: asc}, limit: 2) { id name price } }", None, 1),
    "two roots": (
        "{ a: pet_store_pets(order_by: {id: asc}) { id } b: pet_store_pets(order_by: {id: desc}) { name } }",
        None,
        2,
    ),
    "a bound number": (
        "query($id: Int) { pet_store_pets(where: {id: {_eq: $id}}) { id name price } }",
        {"id": 1},
        1,
    ),
    "bound text": (
        "query($s: String) { pet_store_pets(where: {species: {_neq: $s}}, order_by: {id: asc}) { id species } }",
        {"s": "dog"},
        1,
    ),
    "no row": ("{ pet_store_pets(where: {id: {_eq: 9999}}) { id } }", None, 1),
    "one row by its key": (
        "query($id: Int!) { pet_store_pets_by_pk(id: $id) { id name price } }",
        {"id": 1},
        1,
    ),
    "no row by its key": ("{ pet_store_pets_by_pk(id: 9999) { id } }", None, 1),
    "a nested list": (
        "{ pet_store_pets(order_by: {id: asc}) { id visits(order_by: {id: asc}) { id reason } } }",
        None,
        1,
    ),
    "an aggregate": ("{ pet_store_pets_aggregate { aggregate { count max { id } } } }", None, 1),
    "every storage class": (
        f"{{ odd_odds(order_by: {{id: asc}}) {{ {' '.join(_ODD_COLUMNS)} }} }}",
        None,
        1,
    ),
    "many rows": ("{ odd_many(order_by: {id: asc}, limit: 99) { id label } }", None, 1),
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(server, records, name, logged, role):
    query, variables, fields = READS[name]
    _query_log(server, logged)
    pythons = _ask(server, query, variables, role=role, **_PYTHONS)
    assert pythons.status == 200, pythons
    assert "errors" not in json.loads(pythons.body), pythons
    _kept(server, query, variables, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, query, variables, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(fields + 1)
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert kept == records.take(fields + 1)
    else:
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert records.rest() == []


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_files_kept_read_is_the_adapters_with_query_stats_on(server, name, role):
    """REQ-2441: its stats are those Python gives of the same read."""
    query, variables, fields = READS[name]
    pythons = _with_stats(server, query, variables, role=role, **_PYTHONS)
    assert len(pythons[1]["sources"]) >= fields, pythons
    _kept(server, query, variables, role=role)
    served = _state(server)["served"]
    assert _with_stats(server, query, variables, role=role) == pythons
    assert _state(server)["served"] == served + 1


#: What a request that names it is answered by: the engine, as every read of the file was before it
#: was read directly (REQ-1660).
_ENGINES = "# @provisa route=federated\n"

#: More shapes than the kept ones: each is answered alike by the file and by the engine.
SHAPES: dict[str, tuple[str, dict[str, Any] | None]] = {
    **{name: (query, variables) for name, (query, variables, _) in READS.items()},
    "a list in an unordered list": ("{ pet_store_pets { id visits { id reason } } }", None),
    "a list limited": (
        "{ pet_store_pets(order_by: {id: asc}) { id visits(order_by: {id: desc}, limit: 1) { reason } } }",
        None,
    ),
    "a list filtered": (
        "{ pet_store_pets(order_by: {id: asc}) { id visits(where: {id: {_gt: 2}}, order_by: {id: asc}) { id } } }",
        None,
    ),
    "a filter on a list": (
        "{ pet_store_pets(where: {visits: {id: {_gt: 2}}}, order_by: {id: asc}) { id } }",
        None,
    ),
    "a list of values": (
        "query($ids: [Int!]) { pet_store_pets(where: {id: {_in: $ids}}, order_by: {id: asc}) { id price } }",
        {"ids": [1, 3, 9999]},
    ),
    "a pattern": (
        '{ pet_store_pets(where: {name: {_ilike: "%A%"}}, order_by: {id: asc}) { id name } }',
        None,
    ),
    "a missing value": ("{ odd_odds(where: {at: {_is_null: true}}) { id anything } }", None),
    "an untyped column compared": (
        '{ odd_odds(where: {anything: {_eq: "7"}}) { id anything } }',
        None,
    ),
    "an untyped column ordered by": ("{ odd_odds(order_by: {anything: asc}) { id } }", None),
    "a fraction in an aggregate": (
        "{ pet_store_pets_aggregate { aggregate { count sum { price } avg { price } min { price } max { price name } } nodes { id price } } }",
        None,
    ),
    "a whole number summed": (
        "{ odd_odds_aggregate { aggregate { count sum { id } avg { id } } } }",
        None,
    ),
    "a page": (
        "{ pet_store_pets(order_by: {name: desc}, limit: 3, offset: 2) { id price } }",
        None,
    ),
    "an alias": ("{ pet_store_pets(order_by: {id: asc}) { of: id called: name } }", None),
    "a column twice": ("{ pet_store_pets(order_by: {id: asc}) { id id name } }", None),
    "a type's name": ("{ pet_store_pets(order_by: {id: asc}) { __typename id } }", None),
}

#: Those the file answers itself; the engine keeps the others (transpiler/sqlite_direct.py).
_OF_THE_FILE = {
    *READS,
    "a list in an unordered list",
    "a list limited",
    "a list filtered",
    "a filter on a list",
    "a list of values",
    "a missing value",
    "a page",
    "an alias",
    "a column twice",
    "a type's name",
}


def _in_any_order(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _in_any_order(held) for name, held in value.items()}
    if isinstance(value, list):
        return sorted((_in_any_order(held) for held in value), key=repr)
    return value


def _untimed(answer: Any) -> bytes:
    body = json.loads(answer.body)
    body.get("extensions", {}).pop("timings", None)
    return json.dumps(body).encode()


def _why(server: WorkerBoot) -> str:
    """Why the engine was last left a read of a file, and the statement."""
    with _connect(server) as sock:
        reasons = json.loads(_send(sock, "GET", "/test/engines", b"", {}).body)
    return "\n".join(reasons[-1]) if reasons else "no read of a file was left to the engine"


def _routes(records: Records, fields: int) -> set[str]:
    """The routes the last request's ``fields`` statements took, as the audit log has them."""
    return {str(row["route"]) for row in records.rest()[-fields:]}


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("name", SHAPES)
def test_the_file_answers_as_the_engine_does(server, records, name, role):
    query, variables = SHAPES[name]
    fields = 2 if name == "two roots" else 1
    _query_log(server, True)
    _direct(server)
    records.settled()
    engines = _ask(server, _ENGINES + query, variables, role=role, **_PYTHONS)
    assert engines.status == 200, engines
    routes = {"engine": _routes(records, fields)}
    records.settled()
    files = _ask(server, query, variables, role=role, **_PYTHONS)
    routes["file"] = _routes(records, fields)
    assert files.status == 200, files
    if name == "a list in an unordered list":
        assert _in_any_order(json.loads(files.body)["data"]) == _in_any_order(
            json.loads(engines.body)["data"]
        )
    else:
        assert _untimed(files) == _untimed(engines)
    assert "direct" not in routes["engine"], routes
    assert (routes["file"] == {"direct"}) == (name in _OF_THE_FILE), (routes, _why(server))


def test_a_nested_list_is_objects(server):
    _direct(server)
    query = READS["a nested list"][0]
    pets = json.loads(_ask(server, query, **_PYTHONS).body)["data"]["pet_store_pets"]
    visits = [visit for pet in pets for visit in pet["visits"]]
    assert visits and all(set(visit) == {"id", "reason"} for visit in visits)


#: SQL a client sends, whose columns carry the types a PostgreSQL client is told.
_STATEMENTS = {
    "columns": "SELECT id, name, price, available FROM sales.pets ORDER BY id",
    "a join": "SELECT p.id, v.reason FROM sales.pets p JOIN sales.pet_visits v ON v.pet_id = p.id ORDER BY p.id, v.id",
    "an aggregate": "SELECT species, COUNT(*) AS n, MAX(price) AS top FROM sales.pets GROUP BY species ORDER BY species",
    "an aggregate of no name": "SELECT COUNT(*), MIN(species) FROM sales.pets",
    "an untyped column": "SELECT id, anything FROM sales.odds ORDER BY id",
    "a function": "SELECT id, upper(name) AS loud FROM sales.pets ORDER BY id",
    "constants": "SELECT id, 1.5 AS half, 'a' AS letter, NULL AS nothing FROM sales.pets ORDER BY id",
    "nothing found": "SELECT id, price FROM sales.pets WHERE id < 0",
}


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("name", _STATEMENTS)
def test_the_sql_route_answers_as_the_engine_does(server, name, role):
    _direct(server)

    def sent(sql: str) -> Any:
        body = json.dumps({"sql": sql}).encode()
        with _connect(server) as sock:
            return _send(sock, "POST", "/data/sql", body, {"X-Provisa-Role": role})

    engines = sent("-- @provisa route=federated\n" + _STATEMENTS[name])
    files = sent(_STATEMENTS[name])
    assert files.status == engines.status == 200, (files, engines)
    assert _untimed(files) == _untimed(engines)


def test_the_masks_and_the_row_rule_hold_in_a_kept_read(server):
    """The comparison above is of two answers; this one says what they are."""
    whole = json.loads(_kept(server, _PETS_LIST).body)["data"]["pet_store_pets"]
    masked = json.loads(_kept(server, _PETS_LIST, role="masked").body)["data"]["pet_store_pets"]
    assert any(p["species"] == "cat" for p in whole)
    assert all(p["price"] is not None for p in whole)
    assert masked == [{**p, "price": None} for p in whole if p["species"] != "cat"]


def test_an_answer_of_every_row_is_pythons_to_the_byte(server):
    """More rows than Python reads of a statement before it answers (65,536)."""
    _set(server, limits__default_row_limit=200000)
    try:
        query = "{ odd_many(order_by: {id: asc}, limit: 90000) { id label } }"
        pythons = _ask(server, query, role="org_admin", **_PYTHONS)
        assert len(json.loads(pythons.body)["data"]["odd_many"]) == 90000
        assert _kept(server, query, role="org_admin") == pythons
    finally:
        _set(server, limits__default_row_limit=None)


def _egress(boot: WorkerBoot) -> int:
    with _connect(boot) as sock:
        return sum(json.loads(_send(sock, "GET", "/test/egress", b"", {}).body).values())


def _metered(boot: WorkerBoot, **headers: str) -> int:
    """The bytes one request of the demo's list is metered as."""
    before = _egress(boot)
    _ask(boot, _PETS_LIST, **headers)
    _until(lambda: _egress(boot) > before)
    return _egress(boot) - before


def test_a_kept_read_is_metered_as_pythons(server):
    _stays_kept(server, _PETS_LIST)
    time.sleep(1.0)  # what the requests before it owe is metered by now
    served = _state(server)["served"]
    kept = _metered(server)
    assert _state(server)["served"] == served + 1
    # The timings an answer says differ from one request to the next by a few digits.
    assert abs(kept - _metered(server, **_PYTHONS)) < 16


def test_a_bound_variables_other_values_are_answered_from_the_same_read(server):
    query = "query($id: Int) { pet_store_pets(where: {id: {_eq: $id}}) { id name } }"
    _kept(server, query, {"id": 1})
    kept = _state(server)["kept"]
    for value in (2, 3, 4, None):
        served = _state(server)["served"]
        answer = _ask(server, query, {"id": value})
        if value is not None:
            assert _state(server)["served"] == served + 1
        assert answer == _ask(server, query, {"id": value}, **_PYTHONS)
    assert _state(server)["kept"] <= kept + 1


@pytest.mark.parametrize("written", ["in the query", "in a variable"])
def test_a_timestamp_is_compared_as_python_compares_it(server, written):
    """SQLite compares text: ``2024-01-01T10:00:00`` and ``2024-01-01 10:00:00`` are two values,
    and the compiler decides which one its statement holds."""
    for value in ("2024-01-01T10:00:00", "2024-01-01 10:00:00", "2024-06-01T00:00:00"):
        if written == "in the query":
            asked: tuple[Any, ...] = (
                f'{{ odd_odds(where: {{at: {{_eq: "{value}"}}}}) {{ id }} }}',
            )
        else:
            asked = (
                "query($at: DateTime) { odd_odds(where: {at: {_eq: $at}}) { id } }",
                {"at": value},
            )
        pythons = _ask(server, *asked, **_PYTHONS)
        assert pythons.status == 200, pythons
        assert [_ask(server, *asked) for _ in range(4)] == [pythons] * 4


@contextmanager
def _locked(file: Path) -> Iterator[None]:
    """Another process's hold on the file: no one reads it."""
    import subprocess
    import sys

    script = (
        "import sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "conn.execute('BEGIN EXCLUSIVE')\n"
        "print('held', flush=True)\n"
        "sys.stdin.read()\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", script, str(file)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None and holder.stdout.readline() == "held\n"
    try:
        yield
    finally:
        holder.communicate("")


def test_a_read_of_a_locked_file_waits_for_it_as_long_as_the_request_has(server, files):
    """REQ-1660: a read is not failed because the file is being written. It waits for the lock, and
    ends as any read does whose time is over."""
    query = READS["limited"][0]
    whole = _kept(server, query)
    for how in ({}, _PYTHONS):
        with ThreadPoolExecutor(1) as asking:
            with _locked(files / "pet_store.sqlite"):
                waiting = asking.submit(_ask, server, query, **how)
                time.sleep(1)
                assert not waiting.done()
            assert waiting.result() == whole
    _set(server, limits__request_timeout=2)
    try:
        with _locked(files / "pet_store.sqlite"):
            late = _ask(server, query)
            assert late == _ask(server, query, **_PYTHONS)
        assert late.status == 504
    finally:
        _set(server, limits__request_timeout=None)
    assert _ask(server, query) == whole


def _written(file: Path, statement: str) -> None:
    """``statement`` run on the file by another process than the server, once nothing reads it."""
    conn = sqlite3.connect(file, timeout=20)
    try:
        conn.executescript(statement)
    finally:
        conn.close()


@contextmanager
def _slowly(file: Path) -> Iterator[None]:
    """A read of ``slow`` takes hours."""
    _written(file, "UPDATE steps SET most = 1000000000000")
    try:
        yield
    finally:
        _written(file, "UPDATE steps SET most = 1")


_SLOW = "{ odd_slow { id } }"


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, files, records):
    _query_log(server, True)
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, _SLOW)
        records.settled()
        with _slowly(files / "odd.sqlite"):
            start = time.monotonic()
            late = _ask(server, _SLOW)
            assert 1.5 < time.monotonic() - start < 10
            kept = records.take(2)
            pythons = _ask(server, _SLOW, **_PYTHONS)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(2)]
        assert _ask(server, _SLOW).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server, files):
    _kept(server, _SLOW)
    served = _state(server)["served"]
    body = json.dumps({"query": _SLOW}).encode()
    # Leaving the block writes the file, which waits until nothing reads it.
    with _slowly(files / "odd.sqlite"):
        with _connect(server) as sock:
            sock.sendall(
                b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            time.sleep(0.25)  # under way, and not yet too slow for the pool
    assert _ask(server, _SLOW).status == 200
    assert _state(server)["served"] > served


def test_the_files_failure_is_answered_as_python_answers_it(server, files):
    query = "{ odd_many(order_by: {id: asc}, limit: 7) { id label } }"
    _kept(server, query)
    _written(files / "odd.sqlite", "ALTER TABLE many RENAME TO away")
    try:
        failed = _ask(server, query)
        pythons = _ask(server, query, **_PYTHONS)
    finally:
        _written(files / "odd.sqlite", "ALTER TABLE away RENAME TO many")
    assert failed.status == 500
    assert failed == pythons
    assert _ask(server, query).status == 200


def test_a_file_that_fails_part_way_is_told_as_pythons_is(server, files):
    _set(server, limits__default_row_limit=200000)
    query = "{ odd_many(order_by: {id: asc}, limit: 90000) { id label } }"
    odd, at = files / "odd.sqlite", _STREAM_BATCH_ROWS + 20_000
    try:
        _kept(server, query, role="org_admin")
        _written(odd, "ALTER TABLE many RENAME TO away")
        # The same columns, one of them now read by a path that is none at row `at`.
        _written(
            odd,
            f"CREATE VIEW many AS SELECT id, CASE WHEN id = {at} "
            "THEN json_extract('{}', 'row-' || id) ELSE label END AS label FROM away",
        )
        try:
            served = _state(server)["served"]
            failed = _ask(server, query, role="org_admin")
            assert _state(server)["served"] == served + 1
            pythons = _ask(server, query, role="org_admin", **_PYTHONS)
        finally:
            _written(odd, "DROP VIEW many")
            _written(odd, "ALTER TABLE away RENAME TO many")
    finally:
        _set(server, limits__default_row_limit=None)
    assert json.loads(failed.body)["errors"] == json.loads(pythons.body)["errors"]
    assert b"row-" not in failed.body


def test_neither_a_write_nor_a_read_fails_for_the_other(server, files):
    """REQ-1660: the file is written through Provisa while four clients read it without a pause.
    No write is refused, no read fails, every answer is a whole state of the table, and the file is
    sound after."""
    query = "{ odd_many(order_by: {id: asc}, limit: 3000) { id label } }"
    _kept(server, query, role="org_admin")
    ended = threading.Event()
    seen: list[set[str]] = []
    failed: list[Any] = []

    def read() -> None:
        while not ended.is_set():
            answer = _ask(server, query, role="org_admin")
            if answer.status != 200:
                failed.append(answer)
                continue
            rows = json.loads(answer.body)["data"]["odd_many"]
            seen.append({row["label"].split()[0] for row in rows})

    readers = [threading.Thread(target=read) for _ in range(4)]
    for reader in readers:
        reader.start()
    refused: list[Any] = []
    took: list[float] = []
    try:
        for n in range(25):
            since = time.monotonic()
            answer = _ask(
                server,
                "mutation($set: odd_many_set_input!) "
                "{ update_odd_many(where: {id: {_lte: 90000}}, _set: $set) { affected_rows } }",
                {"set": {"label": f"w{n} x"}},
                role="org_admin",
            )
            took.append(time.monotonic() - since)
            if answer.status != 200 or "errors" in json.loads(answer.body):
                refused.append(answer)
    finally:
        ended.set()
        for reader in readers:
            reader.join()
    torn = [labels for labels in seen if len(labels) > 1]
    warnings.warn(
        f"{len(refused)} of 25 writes refused, {len(failed)} of "
        f"{len(failed) + len(seen)} reads failed, {len(torn)} torn; a write took "
        f"{statistics.median(took):.2f} s, at most {max(took):.2f} s",
        stacklevel=1,
    )
    assert not refused, refused[:2]
    assert not failed, failed[:2]
    assert not torn, torn[:3]
    with sqlite3.connect(files / "odd.sqlite") as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    conn.close()


def test_a_kept_read_is_answered_while_python_holds_the_gil(server, tmp_path):
    """Not one part of answering it takes the GIL: the process's only one is held throughout."""
    _stays_kept(server, _PETS_LIST)
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    expected = _ask(server, _PETS_LIST)
    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    start = time.monotonic()
    answers = [_ask(server, _PETS_LIST) for _ in range(20)]
    took = time.monotonic() - start
    assert not ended, "the GIL was let go before the requests were answered"
    assert took < held_s / 2
    assert answers == [expected] * 20
    holder.join()


def test_the_sql_route_still_reads_the_file_through_python(server):
    """``/data/sql`` keeps no read of a SQLite source: every request of it is Python's."""
    body = json.dumps({"sql": "SELECT id, name FROM sales.pets ORDER BY id"}).encode()
    served = _state(server)["served"]
    with _connect(server) as sock:
        sent = {"X-Provisa-Role": "analyst"}
        answers = [_send(sock, "POST", "/data/sql", body, sent) for _ in range(4)]
    assert answers[0].status == 200, answers[0]
    assert answers == [answers[0]] * 4
    assert _state(server)["served"] == served


def _measured(boot: WorkerBoot, count: int, query: str, **headers: str) -> tuple[float, float]:
    """The worker's CPU and the time a request of the demo's list takes, in milliseconds."""
    body = json.dumps({"query": query}).encode()
    worker = psutil.Process(boot.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(boot) as sock:
        sent = {"X-Provisa-Role": "analyst", **headers}
        for _ in range(20):
            _send(sock, "POST", "/data/graphql", body, sent)
        before, start = spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/graphql", body, sent)
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    return cpu / count * 1000, took / count * 1000


def test_the_time_the_demos_pets_list_takes(server):
    """The engine's route is what every read of the file took before REQ-1660 was amended."""
    _query_log(server, True)
    engines = _measured(server, 300, _ENGINES + _PETS_LIST)
    _stays_kept(server, _PETS_LIST)
    before = _measured(server, 300, _PETS_LIST, **_PYTHONS)
    _stays_kept(server, _PETS_LIST)
    served = _state(server)["served"]
    after = _measured(server, 4000, _PETS_LIST)
    assert _state(server)["served"] == served + 4020
    said = "; ".join(
        f"{name}: {cpu:.3f} ms of CPU and {took:.3f} ms a request"
        for name, (cpu, took) in (
            ("the engine", engines),
            ("the file through Python", before),
            ("the file through the adapter", after),
        )
    )
    # A warning: the one thing of a test that passed under xdist that the run's log says.
    warnings.warn(f"demo pets list, {said}", stacklevel=1)
    assert after[0] < before[0] / 2
    assert before[0] < engines[0]
