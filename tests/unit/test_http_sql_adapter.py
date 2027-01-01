# Copyright (c) 2026 Kenneth Stott
# Canary: a2306e10-dbc9-4e6a-927f-53d2a6f021c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/sql`` read kept for the compiled HTTP adapter is answered as Python
answers it.

As tests/unit/test_http_graphql_adapter.py does for GraphQL, each request is sent both ways: one
that carries a ``baggage`` header is always Python's, and is answered as one without it."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psutil
import pytest
import sqlalchemy as sa

from tests import source_login
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PARCELS_COLUMNS,
    _PARCELS_TABLE,
    _PYTHONS,
    _TRIPS_COLUMNS,
    _TRIPS_TABLE,
    Answer,
    Records,
    _connect,
    _launched,
    _locked,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
    postgres,  # noqa: F401 -- the fixture the servers stand on
)

_KINDS_TABLE = """
CREATE TABLE public.kinds (
    id integer PRIMARY KEY, small smallint, ratio real, whole double precision, price numeric,
    tags text[], counts integer[], costs numeric(10, 2)[], parts double precision[], fare numeric(10, 2), held interval, seen timestamptz,
    code character(4), owner text, team integer, odd numeric DEFAULT 5, doc json);
INSERT INTO public.kinds VALUES
    (1, 7, 0.1, 1e300, 12345678901234567890.10, '{a,"b c",NULL}', '{1,2}', '{1.50}', '{5,NaN,1e-7,0.00001}', 5.00, '1 mon 2 days', '2024-01-01 00:00:00.5+00', 'ab', 'alice', 7),
    (2, NULL, NULL, '-0', NULL, NULL, NULL, NULL, '{Infinity}', 'NaN', NULL, 'infinity', NULL, 'bob', 8),
    (3, -1, 'NaN', 5, 0, '{}', '{}', '{}', '{}', -0.10, '-3 days', '0044-03-15 12:00:00+00 BC', '', 'alice', 8);
UPDATE public.kinds SET odd = 'NaN' WHERE id = 2;
UPDATE public.kinds SET doc = '{"ns": [1.10, 1e-7, 1E+3, -0, 12345678901234567890123], "é": "a\\u0001\\n\\u00e9", "n" : {"k": null, "k": 2.50}}' WHERE id = 1;
UPDATE public.kinds SET doc = '"NaN"' WHERE id = 2;
UPDATE public.kinds SET doc = '[ ]' WHERE id = 3
"""
_KINDS_COLUMNS = {
    "id": "integer",
    "small": "smallint",
    "ratio": "real",
    "whole": "double",
    "price": "numeric",
    "tags": "text[]",
    "counts": "integer[]",
    "costs": "numeric(10,2)[]",
    "parts": "double[]",
    "fare": "numeric(10,2)",
    "held": "interval",
    "seen": "timestamp with time zone",
    "code": "char(4)",
    "owner": "varchar",
    "team": "integer",
    "odd": "integer",
    "doc": "json",
}
_ROLES = ["org_admin", "analyst", "masked", "owner", "holder", "member", "limited", "brief"]
#: The requests a second of the role whose requests are counted.
_LIMIT = 5


def _table(name: str, columns: dict[str, str], **more: Any) -> dict[str, Any]:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": n, "data_type": t, "visible_to": _ROLES, "is_primary_key": n == "id", **more}
            for n, t in columns.items()
        ],
    }


_TABLES = (_table("parcels", _PARCELS_COLUMNS), _table("kinds", _KINDS_COLUMNS))
_SETUP = ";".join((_TRIPS_TABLE, _PARCELS_TABLE, _KINDS_TABLE))


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_sql", setup=_SETUP, tables=_TABLES) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _role(name: str, **more: Any) -> dict[str, Any]:
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": ["query_development"],
        "domain_access": ["*"],
        **more,
    }


def _rule(role: str, written: str) -> dict[str, str]:
    return {
        "description": "Test rule.",
        "table_id": "kinds",
        "role_id": role,
        "filter": written,
    }


@pytest.fixture(scope="module")
def secured(postgres):  # noqa: F811
    """Callers sign in, and two roles' rows are the caller's own."""
    with _launched(
        postgres,
        "provisa_kept_sql_secured",
        setup=_SETUP,
        tables=_TABLES,
        auth=_AUTH,
        env={"PROVISA_CONFIG_RELOAD_INTERVAL": "600"},
        roles=[
            _role("masked"),
            _role("owner"),
            _role("holder"),
            _role("limited", rate_limit={"requests_per_second": _LIMIT}),
            _role("brief", rate_limit={"max_query_time_ms": 1500}),
            _role("member", session_vars={"team": "7"}),
        ],
        rls_rules=[
            _rule("owner", "owner = current_setting('provisa.user_id')"),
            _rule("holder", "team = CAST(current_setting('provisa.badge') AS INTEGER)"),
            _rule("member", "team = CAST(current_setting('provisa.team') AS INTEGER)"),
        ],
    ) as boot:
        yield boot


def _sent(sql: str, params: list[Any] | None, more: dict[str, Any]) -> bytes:
    body: dict[str, Any] = {"sql": sql, **more}
    if params is not None:
        body["params"] = params
    return json.dumps(body).encode()


def _ask(
    boot: WorkerBoot,
    sql: str,
    params: list[Any] | None = None,
    *,
    role: str = "analyst",
    body: dict[str, Any] | None = None,
    **headers: str,
) -> Answer:
    sent = {"X-Provisa-Role": role, **headers}
    with _connect(boot) as sock:
        return _send(sock, "POST", "/data/sql", _sent(sql, params, body or {}), sent)


def _kept(boot: WorkerBoot, *asked: Any, ask: Any = _ask, **how: Any) -> Answer:
    """The adapter's answer to a request, once Python has answered one like it."""
    answer = None
    for _ in range(4):
        before = _state(boot)["served"]
        answer = ask(boot, *asked, **how)
        if _state(boot)["served"] > before:
            return answer
    raise AssertionError(f"no read was kept: {_state(boot)}, {answer}")


def _stays_kept(
    boot: WorkerBoot, *asked: Any, pause_s: float = 0.05, ask: Any = _ask, **how: Any
) -> None:
    """Ask until the adapter alone has answered for two seconds."""
    since, deadline = None, time.monotonic() + 30
    while since is None or time.monotonic() - since < 2:
        served = _state(boot)["served"]
        ask(boot, *asked, **how)
        if _state(boot)["served"] == served:
            since = None
        elif since is None:
            since = time.monotonic()
        assert time.monotonic() < deadline, _state(boot)
        time.sleep(pause_s)


def _never_kept(boot: WorkerBoot, *asked: Any, ask: Any = _ask, **how: Any) -> Answer:
    before = _state(boot)["served"]
    answers = [ask(boot, *asked, **how) for _ in range(4)]
    assert _state(boot)["served"] == before, answers[-1]
    return answers[-1]


READS: dict[str, tuple[str, list[Any] | None]] = {
    "rows": ("SELECT id, region FROM sales.orders ORDER BY id", None),
    "every kind of value": (
        f"SELECT {', '.join(_TRIPS_COLUMNS)} FROM sales.trips ORDER BY id",
        None,
    ),
    "other kinds of value": (
        f"SELECT {', '.join(_PARCELS_COLUMNS)} FROM sales.parcels ORDER BY id",
        None,
    ),
    "arrays, floats and moments": (
        f"SELECT {', '.join(c for c in _KINDS_COLUMNS if c not in ('costs', 'fare', 'odd'))} "
        "FROM sales.kinds ORDER BY id",
        None,
    ),
    "decimals, one of them a NaN": ("SELECT id, fare FROM sales.kinds ORDER BY id", None),
    "no row": ("SELECT id, region FROM sales.orders WHERE id = 99", None),
    "a bound number": ("SELECT id, region FROM sales.orders WHERE id = $1", [1]),
    "bound text": ("SELECT id, zone FROM sales.trips WHERE zone <> $1 ORDER BY id", [""]),
    "a bound limit": ("SELECT id FROM sales.orders ORDER BY id LIMIT $1", [1]),
    "no parameters in a list": ("SELECT id FROM sales.orders ORDER BY id", []),
    "rows alike": ("SELECT shared, 1 AS one FROM sales.trips WHERE id IN (1, 1)", None),
    "an aggregate": ("SELECT count(*) AS n, sum(fare) AS total FROM sales.trips", None),
    "a join": (
        "SELECT t.id, p.code FROM sales.trips t JOIN sales.trips u ON t.id = u.id "
        "JOIN sales.parcels p ON p.id = 1 WHERE t.id < 3 ORDER BY t.id",
        None,
    ),
    "quoted names": (
        'SELECT id AS "An \\"Id\\" é" FROM sales.orders ORDER BY id'.replace('\\"', '""'),
        None,
    ),
    "text written in it": ("SELECT id FROM sales.trips WHERE zone = 'it''s' OR id = 1", None),
}
#: What the masked role's own mask or rule leaves of a read it may not join.
_JOINED = {"a join"}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(server, records, name, logged, role):
    sql, params = READS[name]
    _query_log(server, logged)
    pythons = _ask(server, sql, params, role=role, **_PYTHONS)
    if name in _JOINED and pythons.status != 200:
        assert _never_kept(server, sql, params, role=role) == pythons
        return
    assert pythons.status == 200, pythons
    _kept(server, sql, params, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, sql, params, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(1)
        _ask(server, sql, params, role=role, **_PYTHONS)
        assert kept == records.take(1)
    else:
        _ask(server, sql, params, role=role, **_PYTHONS)
        assert records.rest() == []


def test_a_float_or_decimal_that_is_no_number_is_its_text_and_never_null(server):
    """REQ-1908, REQ-2171: as GraphQL writes it, by either path, in an array too."""
    sql = "SELECT ratio, parts, fare FROM sales.kinds ORDER BY id"
    for answer in (_ask(server, sql, **_PYTHONS), _kept(server, sql)):
        first, second, third = json.loads(answer.body)["data"]["sql"]
        assert first["parts"] == [5, "NaN", 1e-7, 0.00001]
        assert second == {"ratio": None, "parts": ["Infinity"], "fare": "NaN"}
        assert third["ratio"] == "NaN"


def test_a_json_column_is_its_json_and_no_string_of_it(server):
    """REQ-1965: by either path, a number in it with the digits it was stored with."""
    sql = "SELECT id, doc FROM sales.kinds ORDER BY id"
    for answer in (_ask(server, sql, **_PYTHONS), _kept(server, sql)):
        docs = [row["doc"] for row in json.loads(answer.body)["data"]["sql"]]
        assert docs == [
            {"ns": [1.1, 1e-7, 1000, 0, 12345678901234567890123], "é": "a\x01\né", "n": {"k": 2.5}},
            "NaN",
            [],
        ]
        assert b'"ns":[1.10,1e-7,1E+3,0,12345678901234567890123]' in answer.body


def test_a_nan_in_a_column_registered_as_an_integer_is_refused_as_python_refuses_it(server):
    sql = "SELECT id, odd FROM sales.kinds WHERE id = $1"
    _kept(server, sql, [1])
    served = _state(server)["served"]
    refused = _ask(server, sql, [2])
    assert refused.status >= 400
    assert refused == _ask(server, sql, [2], **_PYTHONS)
    assert _state(server)["served"] == served


def test_a_page_of_another_origin_reads_the_answer(server):
    sql, _ = READS["rows"]
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    pythons = _ask(server, sql, **origin, **_PYTHONS)
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _kept(server, sql, **origin) == pythons


def test_a_masked_role_and_a_ruled_one_read_their_own(server):
    sql = "SELECT id, region FROM sales.orders ORDER BY id"
    whole = json.loads(_kept(server, sql).body)["data"]["sql"]
    assert len(whole) > 1 and "***" not in {row["region"] for row in whole}
    part = json.loads(_kept(server, sql, role="masked").body)["data"]["sql"]
    assert part == [{"id": 1, "region": "***"}]


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        ("SELECT id, region FROM sales.orders WHERE id = $1", [[1], [2], [99], [-2147483648]]),
        ("SELECT id, zone FROM sales.trips WHERE zone = $1", [[""], ["it's"], ["é\U0001f600"]]),
        (
            "SELECT id FROM sales.trips WHERE id >= $1 AND zone <> $2 ORDER BY id",
            [[1, "a"], [3, "b"]],
        ),
        ("SELECT id FROM sales.trips WHERE id IN ($1, $2) ORDER BY id", [[1, 2], [3, 3]]),
        ("SELECT id FROM sales.trips WHERE fare > $1 ORDER BY id", [[0], [18]]),
        (
            "SELECT id FROM sales.trips WHERE day = $1 AND zone <> 'x' ORDER BY id",
            [["2024-01-01"], ["1999-12-31"]],
        ),
    ],
)
def test_a_parameters_other_values_are_answered_from_the_same_read(server, sql, values):
    _kept(server, sql, values[0])
    kept = _state(server)["kept"]
    for given in values:
        served = _state(server)["served"]
        answer = _ask(server, sql, given)
        assert _state(server)["served"] == served + 1, given
        assert answer.status == 200
        assert answer == _ask(server, sql, given, **_PYTHONS)
    assert _state(server)["kept"] == kept


@pytest.mark.parametrize(
    ("sql", "first", "other"),
    [
        ("SELECT id FROM sales.orders ORDER BY id LIMIT $1", [1], [2]),
        ("SELECT id FROM sales.trips WHERE zone = $1", ["a"], [None]),
        ("SELECT id FROM sales.trips WHERE fare > $1 ORDER BY id", [1], [1.5]),
        ("SELECT id FROM sales.trips WHERE id = $1 + 1", [1], [2]),
    ],
)
def test_a_value_that_decides_or_is_of_another_type_is_another_read(server, sql, first, other):
    _kept(server, sql, first)
    served = _state(server)["served"]
    answer = _ask(server, sql, other)
    assert _state(server)["served"] == served
    assert answer == _ask(server, sql, other, **_PYTHONS)


def test_the_record_holds_the_statement_as_it_was_sent(server, records):
    """The text of a request answered by the adapter is the client's, its values not in it."""
    sql = "SELECT id FROM sales.orders WHERE id = $1"
    _query_log(server, True)
    _kept(server, sql, [1])
    records.settled()
    _ask(server, sql, [2])
    _ask(server, sql, [2], **_PYTHONS)
    kept, pythons = records.take(2)
    assert kept == pythons


def test_a_kept_reads_bytes_are_metered_as_pythons_are(server):
    sql, _ = READS["every kind of value"]
    size = len(_kept(server, sql).body)

    def metered() -> int:
        time.sleep(1.5)  # the adapter's are given by the thread that tends it
        with _connect(server) as sock:
            return json.loads(_send(sock, "GET", "/test/egress", b"", {}).body)["default"]

    def of(headers: dict[str, str]) -> int:
        before = metered()
        for _ in range(7):
            _ask(server, sql, **headers)
        return metered() - before

    served = _state(server)["served"]
    kept = of({})
    assert _state(server)["served"] == served + 7
    assert kept == of(_PYTHONS) == 7 * size


def test_a_statement_another_endpoint_runs_is_not_kept_for_this_one(server):
    """``/data/query`` runs its SQL through this endpoint: what its body calls ``sql`` is nobody's
    statement."""
    named = "SELECT region FROM sales.orders WHERE id = 1"
    body = {"query": "SELECT id FROM sales.orders ORDER BY id", "target": "sql", "sql": named}
    with _connect(server) as sock:
        for _ in range(3):
            sent = {"X-Provisa-Role": "analyst"}
            ran = _send(sock, "POST", "/data/query", json.dumps(body).encode(), sent)
            assert ran.status == 200, ran
            assert json.loads(ran.body)["columns"] == ["id"]
    pythons = _ask(server, named, **_PYTHONS)
    assert json.loads(pythons.body)["columns"] == ["region"]
    assert _ask(server, named) == pythons
    assert _kept(server, named) == pythons


# -- what stays Python's --------------------------------------------------------------------------

_ROWS = "SELECT id FROM sales.orders ORDER BY id"


@pytest.mark.parametrize(
    ("sql", "params", "how"),
    [
        (_ROWS, None, {"body": {"results": "each"}}),
        (_ROWS, None, {"Accept": "text/csv"}),
        (_ROWS, None, {"Accept": "application/x-ndjson"}),
        (_ROWS, None, {"X-Provisa-Stats": "true"}),
        (f"{_ROWS}; {_ROWS}", None, {}),
        ("SELECT id, id FROM sales.orders ORDER BY id", None, {}),
        ("SELECT costs FROM sales.kinds ORDER BY id", None, {}),
        ("SELECT id FROM sales.orders WHERE id = $1", [1, 2], {}),
        ("SELECT nothing FROM sales.orders", None, {}),
        ("SELECT id FROM sales.nowhere", None, {}),
        ("SELEC", None, {}),
        ("CREATE TEMP TABLE t AS SELECT 1 AS a; SELECT a FROM t", None, {}),
        (_ROWS, None, {"body": {"role": "masked"}}),
    ],
)
def test_what_only_python_answers_is_never_kept(server, sql, params, how):
    pythons = _ask(server, sql, params, **how, **_PYTHONS)
    answer = _never_kept(server, sql, params, **how)
    if "X-Provisa-Stats" not in how:
        assert answer == pythons


def test_a_read_of_no_table_is_kept_and_run_for_each_request(server):
    """The engine runs it, so it is kept (REQ-2404), and no request is given another's time."""
    sql = "SELECT now() AS at"

    def told(answer: Answer) -> tuple[datetime, dict[str, Any]]:
        document = json.loads(answer.body)
        [row] = document["data"].pop("sql")
        assert answer.status == 200 and list(row) == ["at"]
        return datetime.fromisoformat(row["at"]), document

    before, pythons = told(_ask(server, sql, **_PYTHONS))
    _kept(server, sql)
    served = _state(server)["served"]
    first, second = (told(_ask(server, sql)) for _ in range(2))
    assert _state(server)["served"] == served + 2
    assert before < first[0] < second[0]
    assert first[1] == second[1] == pythons


def test_a_body_that_names_the_role_it_is_sent_as_is_kept(server):
    """As the Python client sends each statement."""
    pythons = _ask(server, _ROWS, body={"role": "analyst"}, **_PYTHONS)
    assert _kept(server, _ROWS, body={"role": "analyst"}) == pythons


def test_a_write_is_pythons_and_the_next_read_sees_it(server):
    read = "SELECT id, region FROM sales.orders WHERE id = 1"
    before = _kept(server, read)
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("UPDATE public.orders SET region = region || '!' WHERE id = 1"))
        try:
            assert _ask(server, read) != before
            assert _ask(server, read) == _ask(server, read, **_PYTHONS)
        finally:
            conn.execute(
                sa.text("UPDATE public.orders SET region = rtrim(region, '!') WHERE id = 1")
            )
    engine.dispose()


# -- limits, failures, the deadline and the client that leaves ------------------------------------


def test_an_answer_over_the_role_s_row_limit_is_pythons(server):
    """What the limit cut is said in the answer, once Python has looked for another row."""
    sql = "SELECT t.id FROM sales.trips t WHERE t.id > $1 ORDER BY t.id"
    _set(server, limits__default_row_limit=2)
    try:
        assert _kept(server, sql, [2]) == _ask(server, sql, [2], **_PYTHONS)
        cut, served = _ask(server, sql, [0]), _state(server)["served"]
        pythons = _ask(server, sql, [0], **_PYTHONS)
        assert _state(server)["served"] == served
        assert cut == pythons
        assert "warnings" in json.loads(cut.body)["extensions"]
    finally:
        _set(server, limits__default_row_limit=None)


def test_the_sources_failure_is_answered_as_python_answers_it(server):
    sql = "SELECT id FROM sales.orders WHERE id < $1"
    _kept(server, sql, [2])
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("ALTER TABLE public.orders RENAME TO orders_away"))
        try:
            failed = _ask(server, sql, [3])
            pythons = _ask(server, sql, [3], **_PYTHONS)
        finally:
            conn.execute(sa.text("ALTER TABLE public.orders_away RENAME TO orders"))
    engine.dispose()
    assert failed.status == 400
    assert failed == pythons
    assert _ask(server, sql, [3]).status == 200


def test_a_value_its_column_does_not_hold_is_refused_as_python_refuses_it(server):
    sql = "SELECT id FROM sales.trips WHERE day = $1"
    _kept(server, sql, ["2024-01-01"])
    failed = _ask(server, sql, ["no day"])
    assert failed.status == 400
    assert failed == _ask(server, sql, ["no day"], **_PYTHONS)


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    sql, _ = READS["rows"]
    _query_log(server, True)
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, sql)
        records.settled()
        with _locked(server, "orders") as waiting:
            start = time.monotonic()
            late = _ask(server, sql)
            assert 1.5 < time.monotonic() - start < 10
            kept = records.take(1)
            pythons = _ask(server, sql, **_PYTHONS)
            _until(lambda: waiting() == 0)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(1)]
        assert _ask(server, sql).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    sql, _ = READS["rows"]
    _kept(server, sql)
    with _locked(server, "orders") as waiting:
        body = _sent(sql, None, {})
        with _connect(server) as sock:
            sock.sendall(
                b"POST /data/sql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            _until(lambda: waiting() == 1)
        _until(lambda: waiting() == 0)
    assert _ask(server, sql).status == 200


# -- the threshold over which a result is delivered elsewhere (REQ-1224) --------------------------


def _ids(answer: Answer) -> list[int]:
    assert answer.status == 200, answer
    return [row["id"] for row in json.loads(answer.body)["data"]["sql"]]


def test_a_result_within_the_threshold_is_kept_and_one_over_it_is_pythons(server):
    sql = "SELECT id FROM sales.trips WHERE id > $1 ORDER BY id"
    # Stored as an operator saves them: they outrank the launch's environment, and hold at once.
    _set(server, redirect__enabled=True, redirect__threshold=2)
    try:
        assert _kept(server, sql, [1]) == _ask(server, sql, [1], **_PYTHONS)
        served = _state(server)["served"]
        over = _ask(server, sql, [0])
        assert _state(server)["served"] == served
        pythons = _ask(server, sql, [0], **_PYTHONS)
        assert over.status == pythons.status
        assert json.loads(over.body).keys() == json.loads(pythons.body).keys()
        # A page its caller bounds is not measured against it.
        paged = {"body": {"paged": True}}
        whole = _kept(server, sql, [0], **paged)
        assert _ids(whole) == [1, 2, 3]
        assert whole == _ask(server, sql, [0], **paged, **_PYTHONS)
    finally:
        _set(server, redirect__enabled=None, redirect__threshold=None)


# -- the processor's time and the GIL -------------------------------------------------------------


def test_a_kept_read_is_answered_while_python_holds_the_gil(server, tmp_path):
    sql, _ = READS["every kind of value"]
    _stays_kept(server, sql)
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    expected = _ask(server, sql)
    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    answers = [_ask(server, sql) for _ in range(20)]
    assert not ended, "the GIL was let go before the requests were answered"
    assert answers == [expected] * 20
    holder.join()


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
def test_the_processors_time_a_kept_read_takes(server, logged, capsys):
    """Requests a second and CPU a request, on one connection, by each path."""
    sql, params = "SELECT id, region FROM sales.orders WHERE id = $1", [1]
    _query_log(server, logged)
    _stays_kept(server, sql, params)
    body = _sent(sql, params, {})
    worker = psutil.Process(server.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    def measured(sock: socket.socket, count: int, headers: dict[str, str]) -> tuple[float, float]:
        sent = {"X-Provisa-Role": "analyst", **headers}
        _send(sock, "POST", "/data/sql", body, sent)
        before, start = spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/sql", body, sent)
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        return (spent() - before) / count * 1000, count / took

    with _connect(server) as sock:
        before = measured(sock, 500, _PYTHONS)
        served = _state(server)["served"]
        after = measured(sock, 4000, {})
    assert _state(server)["served"] == served + 4001
    with capsys.disabled():
        for path, (cpu, rate) in (("Python", before), ("kept", after)):
            print(
                f"\n/data/sql one row, query log {'on' if logged else 'off'}, {path}: "
                f"{cpu:.3f} ms of CPU a request, {rate:.0f} requests a second"
            )
    assert after[0] < 1.0


# -- callers who sign in --------------------------------------------------------------------------


def test_one_callers_session_is_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are: each reads their own rows."""
    sql = "SELECT id FROM sales.kinds ORDER BY id"
    alice = _signed_in(secured, "alice", "owner")
    bob = _signed_in(secured, "bob", "owner")
    _stays_kept(secured, sql, role="owner", **alice)
    assert _ids(_ask(secured, sql, role="owner", **alice)) == [1, 3]
    his = _ask(secured, sql, role="owner", **bob, **_PYTHONS)
    assert _ids(his) == [2]
    _stays_kept(secured, sql, role="owner", **alice)  # whatever his first request changed
    kept, answered = _state(secured)["kept"], 0
    deadline = time.monotonic() + 30
    while answered < 10:  # the first are Python's: it has yet to say who he is
        served = _state(secured)["served"]
        assert _ask(secured, sql, role="owner", **bob) == his
        answered += _state(secured)["served"] - served
        assert time.monotonic() < deadline, "his is not answered by the adapter"
    assert _state(secured)["kept"] == kept, "his is not answered from the read alice's kept"
    assert _ids(_ask(secured, sql, role="owner", **alice)) == [1, 3]


#: A condition that reads the session, and how many kinds it holds for, for the caller whose
#: ``name`` is alice and ``badge`` 3 and for the one whose are bob and 2.
_GROUPED: list[tuple[str, int, int]] = [
    ("owner = current_setting('provisa.name')", 2, 1),
    ("CAST(id AS text) = current_setting('provisa.badge')", 1, 1),
    # One variable of two types, each place with its own.
    (
        "id <> CAST(current_setting('provisa.badge') AS INTEGER) "
        "AND owner <> current_setting('provisa.badge')",
        2,
        2,
    ),
    ("owner = current_setting('provisa.badge') OR id = current_setting('provisa.badge')", 1, 1),
]


@pytest.fixture(scope="module")
def grouping(secured) -> list[dict[str, str]]:
    """The two callers of ``_GROUPED``."""
    callers = []
    for user, name, badge in (("grouping-a", "alice", "3"), ("grouping-b", "bob", "2")):
        callers.append(_signed_in(secured, user, "analyst"))
        for held, value in (("name", name), ("badge", badge)):
            _write(
                secured,
                "INSERT INTO user_attributes (user_id, name, value) "
                f"VALUES ('{user}', '{held}', '{value}')",
            )
    return callers


@pytest.mark.parametrize("condition", range(len(_GROUPED)))
def test_a_statement_grouped_by_a_comparison_with_the_session_is_kept(secured, grouping, condition):
    """One value, one parameter: PostgreSQL groups by an expression only where the select list
    holds the same one."""
    said, *held = _GROUPED[condition]
    sql = f"SELECT {said} AS mine, count(*) AS n FROM sales.kinds GROUP BY {said} ORDER BY 1"

    def groups(answer: Answer) -> list[tuple[bool, int]]:
        assert answer.status == 200, answer
        return [(row["mine"], row["n"]) for row in json.loads(answer.body)["data"]["sql"]]

    for who, n in zip(grouping, held, strict=True):
        counts = [(False, 3 - n), (True, n)]
        _until(lambda: groups(_ask(secured, sql, **who, **_PYTHONS)) == counts)
        _stays_kept(secured, sql, **who)
        assert groups(_ask(secured, sql, **who)) == counts


def test_a_callers_attribute_is_read_over_the_roles_own_value(secured):
    sql = "SELECT id FROM sales.kinds WHERE id < $1 ORDER BY id"
    plain = _signed_in(secured, "plain", "member")
    _write(
        secured,
        "INSERT INTO user_attributes (user_id, name, value) VALUES ('other', 'team', '8')",
    )
    other = _signed_in(secured, "other", "member")
    _until(lambda: _ids(_ask(secured, sql, [9], role="member", **other, **_PYTHONS)) != [1])
    for who, ids in ((plain, [1]), (other, [2, 3]), (plain, [1])):
        pythons = _ask(secured, sql, [9], role="member", **who, **_PYTHONS)
        assert _ids(pythons) == ids
        _stays_kept(secured, sql, [9], role="member", **who)
        assert _ask(secured, sql, [9], role="member", **who) == pythons


@pytest.mark.parametrize(
    ("change", "after"),
    [
        ("UPDATE user_attributes SET value = '8' WHERE user_id = '{0}'", [2, 3]),
        ("DELETE FROM user_attributes WHERE user_id = '{0}'", []),
    ],
    ids=["changed", "taken away"],
)
def test_an_attribute_that_changes_changes_the_rows_of_a_read_already_kept(secured, change, after):
    sql = "SELECT id, code FROM sales.kinds ORDER BY id"
    name = f"moved-{change.split()[0].lower()}"
    _write(
        secured,
        f"INSERT INTO user_attributes (user_id, name, value) VALUES ('{name}', 'badge', '7')",
    )
    who = _signed_in(secured, name, "holder")
    _until(lambda: _ids(_ask(secured, sql, role="holder", **who, **_PYTHONS)) == [1])
    _stays_kept(secured, sql, role="holder", **who)
    _write(secured, change.format(name))
    saved = time.monotonic()
    while (ids := _ids(_ask(secured, sql, role="holder", **who))) != after:
        assert ids == [1]
        assert time.monotonic() - saved < 5
    _stays_kept(secured, sql, role="holder", **who)
    kept = _ask(secured, sql, role="holder", **who)
    assert kept == _ask(secured, sql, role="holder", **who, **_PYTHONS)
    assert _ids(kept) == after


def test_a_caller_without_the_value_a_rule_reads_reads_no_row(secured):
    """A value nobody gave is NULL, whoever's read was kept: the holder's, then the other's."""
    sql = "SELECT id, owner FROM sales.kinds ORDER BY id"
    _write(
        secured,
        "INSERT INTO user_attributes (user_id, name, value) VALUES ('badged', 'badge', '8')",
    )
    badged = _signed_in(secured, "badged", "holder")
    bare = _signed_in(secured, "bare", "holder")
    _until(lambda: _ids(_ask(secured, sql, role="holder", **badged, **_PYTHONS)) != [])
    for who, ids in ((badged, [2, 3]), (bare, []), (badged, [2, 3])):
        pythons = _ask(secured, sql, role="holder", **who, **_PYTHONS)
        assert _ids(pythons) == ids
        _stays_kept(secured, sql, role="holder", **who)
        assert _ask(secured, sql, role="holder", **who) == pythons


def test_a_value_the_rule_cannot_read_is_refused_as_python_refuses_it(secured):
    sql = "SELECT id, team FROM sales.kinds ORDER BY id"
    plain = _signed_in(secured, "first", "member")
    _write(
        secured,
        "INSERT INTO user_attributes (user_id, name, value) VALUES ('worded', 'team', 'blue')",
    )
    worded = _signed_in(secured, "worded", "member")
    _until(lambda: _ask(secured, sql, role="member", **worded, **_PYTHONS).status == 400)
    _stays_kept(secured, sql, role="member", **plain)
    refused = _ask(secured, sql, role="member", **worded)
    assert refused.status == 400
    assert refused == _ask(secured, sql, role="member", **worded, **_PYTHONS)


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
def test_a_signed_in_callers_kept_read_is_answered_and_recorded_as_python_does(secured, logged):
    sql, _ = READS["every kind of value"]
    _query_log(secured, logged)
    who = _signed_in(secured, f"sql-reader-{logged}", "analyst")
    pythons = _ask(secured, sql, **who, **_PYTHONS)
    assert pythons.status == 200, pythons
    _stays_kept(secured, sql, **who)
    records = Records(secured)
    served = _state(secured)["served"]
    assert _ask(secured, sql, **who) == pythons
    assert _state(secured)["served"] == served + 1
    if logged:
        kept = records.take(1)
        assert {row["user_id"] for row in kept} == {f"sql-reader-{logged}"}
        _ask(secured, sql, **who, **_PYTHONS)
        assert kept == records.take(1)
    else:
        assert records.rest() == []


def test_a_caller_without_the_role_or_the_token_is_refused_as_python_refuses(secured):
    sql, _ = READS["rows"]
    _stays_kept(secured, sql, **_signed_in(secured, "holds", "analyst"))
    lacks = _signed_in(secured, "lacks", "masked")
    refused = _ask(secured, sql, **lacks)
    assert refused.status == 403
    assert refused == _ask(secured, sql, **lacks, **_PYTHONS)
    nobody = _ask(secured, sql)
    assert nobody.status == 401
    assert nobody == _ask(secured, sql, **_PYTHONS)


@pytest.mark.parametrize(
    "gone",
    [
        "DELETE FROM user_role_assignments WHERE user_id = '{0}'",
        "UPDATE public.local_users SET is_active = false WHERE id = '{0}'",
    ],
    ids=["grant", "account"],
)
def test_a_revocation_holds_within_five_seconds(secured, gone):
    sql, _ = READS["rows"]
    name = f"sql-revoked-{gone.split()[0].lower()}"
    who = _signed_in(secured, name, "analyst")
    _stays_kept(secured, sql, **who)
    _write(secured, gone.format(name))
    saved = time.monotonic()
    while (refused := _ask(secured, sql, **who)).status not in (401, 403):
        assert time.monotonic() - saved < 6
    assert refused == _ask(secured, sql, **who, **_PYTHONS)


def test_a_roles_rate_limit_counts_both_paths_requests(secured):
    sql = "SELECT id FROM sales.kinds ORDER BY id"
    who = _signed_in(secured, "counted", "limited")
    # A new caller's first request records them, and Python resolves them once more when the
    # watcher reads that write: about a second later. Asked no faster than the role may ask.
    _stays_kept(secured, sql, role="limited", pause_s=1.0 / _LIMIT + 0.05, **who)
    time.sleep(1.2)  # out of the role's window
    served = _state(secured)["served"]
    for _ in range(_LIMIT):
        assert _ask(secured, sql, role="limited", **who).status == 200
    assert _state(secured)["served"] == served + _LIMIT
    refused = _ask(secured, sql, role="limited", **who)
    assert refused.status == 429
    assert refused == _ask(secured, sql, role="limited", **who, **_PYTHONS)


#: How the check of the sources' column types reads the scale of an unsized numeric column.
_TYPE_CHECK = "SELECT MAX(SCALE("


@contextmanager
def _kinds_locked(boot: WorkerBoot) -> Iterator[Callable[[], tuple[list[str], list[str]]]]:
    """Every read of ``kinds`` waits. Gives the texts of the requests' statements that do, and of
    the column-type checks that do: a worker begins one every 15 minutes and after each build
    (REQ-2320), and being no request's it has no time limit to end at. A sign-in after a write to
    the model builds it again whatever the reload interval, so the tests of attributes start one
    that may reach ``kinds`` while a later test holds it."""
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with _locked(boot, "kinds"), engine.connect() as watcher:

        def waiting() -> tuple[list[str], list[str]]:
            texts = watcher.execute(
                sa.text(
                    "SELECT query FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND datname = current_database() AND query LIKE '%kinds%'"
                )
            ).scalars()
            requests, checks = [], []
            for text in texts:
                (checks if text.startswith(_TYPE_CHECK) else requests).append(text)
            return requests, checks

        yield waiting
    engine.dispose()


def _ended(waiting: Callable[[], tuple[list[str], list[str]]]) -> None:
    """Wait until no request's statement waits any more; one that still does is named."""
    deadline = time.monotonic() + 20
    while left := waiting()[0]:
        assert time.monotonic() < deadline, left
        time.sleep(0.05)


def test_a_roles_own_time_limit_ends_a_kept_read_as_python_ends_it(secured):
    sql = "SELECT id FROM sales.kinds ORDER BY id"
    who = _signed_in(secured, "hurried", "brief")
    _stays_kept(secured, sql, role="brief", **who)
    with _kinds_locked(secured) as waiting:
        start = time.monotonic()
        late = _ask(secured, sql, role="brief", **who)
        assert 1.0 < time.monotonic() - start < 8
        pythons = _ask(secured, sql, role="brief", **who, **_PYTHONS)
        _ended(waiting)
    assert late.status == 504
    assert late == pythons


@pytest.mark.parametrize("sent", [{}, _PYTHONS], ids=["kept", "Python's"])
def test_a_statement_its_source_reads_after_the_time_limit_is_ended_too(secured, sent):
    """The source's sessions stand still, as on a machine with too much to do, until the request has
    been answered: its cancel finds them idle, and PostgreSQL drops it. What they then begin waits
    on a lock, and holds a connection of the source's for nobody."""
    sql = "SELECT id FROM sales.kinds ORDER BY id"
    who = _signed_in(secured, f"hurried-{len(sent)}", "brief")
    _stays_kept(secured, sql, role="brief", **who)
    with _kinds_locked(secured) as waiting:
        engine = sa.create_engine(secured.url)
        with engine.connect() as conn:
            sessions = conn.execute(
                sa.text(
                    "SELECT pid FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = :source"
                ),
                {"source": source_login.USER},
            ).scalars()
            stopped = [psutil.Process(pid) for pid in sessions]
        engine.dispose()
        assert stopped
        try:
            for session in stopped:
                session.suspend()
            assert _ask(secured, sql, role="brief", **who, **sent).status == 504
        finally:
            for session in stopped:
                session.resume()
        time.sleep(0.5)  # what they were sent has begun
        _ended(waiting)


def test_the_check_of_the_sources_column_types_is_no_requests_statement(server):
    """A worker reads the scale of each unsized numeric column every 15 minutes and after each build
    (REQ-2320). Begun while the table is locked, that read is no request's and waits as long as the
    lock is held; the statements of the requests beside it end at their time limit."""
    sql = "SELECT id FROM sales.kinds ORDER BY id"
    described = "UPDATE registered_tables SET description = {} WHERE table_name = 'kinds'"
    _set(server, limits__request_timeout=2)
    try:
        with ThreadPoolExecutor(1) as caller, _kinds_locked(server) as waiting:
            _write(server, described.format("'Built again.'"))
            # It begins once the build's warm-up has ended. That builds every role's surface and holds
            # at most a quarter of the loop (app_loaders._WARM_SHARE), so each takes four times what
            # its build does: on a busy machine more than 20 s in all.
            _until(lambda: len(waiting()[1]) == 1, within_s=120)
            for sent in ({}, _PYTHONS):
                late = caller.submit(_ask, server, sql, **sent)
                _until(lambda: len(waiting()[0]) == 1)  # the request's own statement is counted
                assert late.result().status == 504
                _ended(waiting)
            assert len(waiting()[1]) == 1
    finally:
        _write(server, described.format("NULL"))
        _set(server, limits__request_timeout=None)


def test_callers_at_once_each_read_their_own(secured):
    """Requests of one kept read, side by side on many connections: no answer is another's."""
    sql = "SELECT id FROM sales.kinds WHERE id < $1 ORDER BY id"
    callers = [
        (_signed_in(secured, name, "owner"), ids)
        for name, ids in (("alice-2", [1, 3]), ("bob-2", [2]))
    ]
    _write(secured, "UPDATE public.kinds SET owner = owner || '-2'")
    try:
        for who, _ids_read in callers:
            _stays_kept(secured, sql, [9], role="owner", **who)
        served, wrong = _state(secured)["served"], []

        def ask(who: dict[str, str], ids: list[int]) -> None:
            for _ in range(40):
                answer = _ask(secured, sql, [9], role="owner", **who)
                if answer.status != 200 or _ids(answer) != ids:
                    wrong.append((ids, answer))

        threads = [threading.Thread(target=ask, args=caller) for caller in callers * 4]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert wrong == []
        assert _state(secured)["served"] > served + 200
    finally:
        _write(secured, "UPDATE public.kinds SET owner = left(owner, -2)")


# -- spans and metrics ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def traced(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_sql_traced", env={"OTEL_SDK_DISABLED": "false"}) as boot:
        yield boot


def test_a_kept_reads_span_and_metrics_are_pythons(traced):
    sql, _ = READS["rows"]
    agent = {"User-Agent": "kept/1"}

    def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        time.sleep(1.5)  # the adapter's are written by the thread that tends it
        with _connect(traced) as sock:
            path = "/test/signals?path=/data/sql"
            seen = json.loads(_send(sock, "GET", path, b"", {}).body)
        span = seen["spans"][0]
        assert span.pop("duration_ms") > 0
        for own in ("ts", "trace_id", "span_id"):
            del span[own]
        assert span["attrs"].pop("net.peer.port") > 0
        return span, seen["counted"][-1:]

    _ask(traced, sql, **agent, **_PYTHONS)
    pythons_span, pythons_counted = signals()
    _kept(traced, sql, **agent)
    span, counted = signals()
    facts, pythons_facts = span.pop("attrs"), pythons_span.pop("attrs")
    differ = {
        k: (facts.get(k), pythons_facts.get(k))
        for k in facts.keys() | pythons_facts.keys()
        if facts.get(k) != pythons_facts.get(k)
    }
    assert all(k.startswith("stage.") for k in differ), differ
    assert facts["db.row_count"] == pythons_facts["db.row_count"] > 0
    assert (span, counted) == (pythons_span, pythons_counted)
    assert span["org"] == "default"  # REQ-1349: shown to the org whose request it was
