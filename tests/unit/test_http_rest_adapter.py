# Copyright (c) 2026 Kenneth Stott
# Canary: 91c4a7de-25b8-4f03-8c6e-d07f3b5a1e92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``GET /data/rest/{domain}/{table}`` read kept for the compiled HTTP adapter is
answered as Python answers it: a table's rows, its groups and its aggregate.

Each answer is compared with that of a pipeline that keeps nothing (tests/kept_reads_main.py): a
server of its own (``plain``), or, where the test changes the server or its data, a request to the
same one that carries a ``baggage`` header."""

# Requirements: REQ-2404, REQ-222, REQ-1359

from __future__ import annotations

import functools
import json
import time
import urllib.parse
from typing import Any

import psutil
import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit import test_http_sql_adapter as sql_adapter
from tests.unit.test_http_cypher_adapter import _LINKS
from tests.unit.test_http_cypher_adapter import _MODEL as _CYPHERS
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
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
from tests.unit.test_http_sql_adapter import _KINDS_COLUMNS, _LIMIT, _TABLES, _role, _rule, _table

_KINDS = {**_table("kinds", _KINDS_COLUMNS), "enable_group_by": True}
_STOPS_TABLE = """
CREATE TABLE public.stops (
    id integer PRIMARY KEY, booked integer, picked timestamptz, day date, fare numeric(10, 2),
    ratio double precision, shared boolean, zone text);
INSERT INTO public.stops VALUES
    (1, 1, '2024-01-01 00:57:55+02', '2024-01-01', 17.70, 1.72, false, 'Ün"it\\'),
    (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (3, 2, '1999-12-31 23:59:59.123456Z', '1999-12-31', -0.50, 1e-7, true, '')
"""
_STOPS = _table(
    "stops",
    {
        "id": "integer",
        "booked": "integer",
        "picked": "timestamp with time zone",
        "day": "date",
        "fare": "decimal(10,2)",
        "ratio": "double",
        "shared": "boolean",
        "zone": "varchar",
    },
)


def _relationship(name: str, source: str, target: str, on: tuple[str, str], many: bool) -> dict:
    return {
        "id": f"{source}-{name}",
        "source_table_id": source,
        "target_table_id": target,
        "source_column": on[0],
        "target_column": on[1],
        "cardinality": "one-to-many" if many else "many-to-one",
        "graphql_alias": name,
    }


_MODEL: dict[str, Any] = {
    "setup": f"{_CYPHERS['setup']};{_STOPS_TABLE}",
    "tables": (*(t for t in _TABLES if t["table"] != "kinds"), _KINDS, _LINKS, _STOPS),
    "relationships": [
        _relationship("order", "stops", "orders", ("booked", "id"), many=False),
        _relationship("links", "stops", "links", ("id", "trip_id"), many=True),
        # Two links share an order: a to-one path that matches several rows.
        _relationship("link", "orders", "links", ("id", "order_id"), many=False),
    ],
}


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_rest", **_MODEL) as boot:
        yield boot


@pytest.fixture(scope="module")
def plain(postgres):  # noqa: F811
    """The same model and rows, where no REST read is kept."""
    with _launched(
        postgres, "provisa_kept_rest_plain", **_MODEL, env={"KEPT_READS_NO_REST": "1"}
    ) as boot:
        yield boot
        assert _state(boot)["served"] == 0


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


@pytest.fixture(scope="module")
def secured(postgres):  # noqa: F811
    """Callers sign in, and a role's rows are the caller's own."""
    with _launched(
        postgres,
        "provisa_kept_rest_secured",
        **_MODEL,
        auth=_AUTH,
        env={"PROVISA_CONFIG_RELOAD_INTERVAL": "600"},
        roles=[
            _role("masked"),
            _role("owner"),
            _role("limited", rate_limit={"requests_per_second": _LIMIT}),
            _role("brief", rate_limit={"max_query_time_ms": 1500}),
        ],
        rls_rules=[_rule("owner", "owner = current_setting('provisa.user_id')")],
    ) as boot:
        yield boot


Where = tuple[str, str, Any]


def _target(table: str, *where: Where, **params: Any) -> str:
    """A table's path, with ``where``'s entries as its filter and ``params`` as they are."""
    if where:
        params["filter"] = json.dumps(
            [{"field": f, "comparator": c, "value": v} for f, c, v in where], ensure_ascii=False
        )
    string = urllib.parse.urlencode(params)
    return f"/data/rest/sales/{table}{'?' + string if string else ''}"


def _ask(
    boot: WorkerBoot,
    target: str,
    *,
    method: str = "GET",
    role: str = "analyst",
    accept: str | None = None,
    **headers: str,
) -> Answer:
    sent: dict[str, str] = {"X-Provisa-Role": role, **headers}
    if accept is not None:
        sent["Accept"] = accept
    with _connect(boot) as sock:
        return _send(sock, method, target, b"", sent)


_kept = functools.partial(sql_adapter._kept, ask=_ask)
_stays_kept = functools.partial(sql_adapter._stays_kept, ask=_ask)
_never_kept = functools.partial(sql_adapter._never_kept, ask=_ask)


def _data(answer: Answer) -> Any:
    assert answer.status == 200, answer
    return json.loads(answer.body)["data"]


def _order(field: str, direction: str = "asc") -> str:
    return json.dumps([{"field": field, "direction": direction}])


_BY_ID = _order("id")
_ROWS = _target("orders", orderBy=_BY_ID)
READS: dict[str, str] = {
    "nothing asked": _target("orders"),
    "rows": _ROWS,
    "every kind of value": _target("trips", orderBy=_BY_ID),
    "other kinds of value": _target("parcels", orderBy=_BY_ID),
    "arrays, floats and moments": _target("kinds", orderBy=_BY_ID),
    "some fields": _target("orders", fields="region,id", orderBy=_BY_ID),
    "a page": _target("stops", fields="id", orderBy=_order("id", "desc"), limit=1, offset=1),
    "no row": _target("orders", ("id", "eq", 99)),
    "a bound number": _target("orders", ("id", "eq", 1)),
    "bound text": _target("stops", ("zone", "neq", "x"), fields="id,zone", orderBy=_BY_ID),
    "a list": _target("stops", ("id", "in", [1, 3]), fields="id", orderBy=_BY_ID),
    "a pattern": _target("orders", ("region", "like", "e%"), orderBy=_BY_ID),
    "related rows": _target("stops", fields="id,links.id", orderBy=_BY_ID),
    "groups with their rows": _target(
        "kinds", groupBy="owner", aggregate="count", includeNodes="id,team"
    ),
    "a related row": _target("stops", fields="id,order.region", orderBy=_BY_ID),
    "an aggregate": _target("stops", aggregate="count,max", fields="id,fare"),
    "every aggregate": _target("orders", aggregate="true"),
    "an aggregate asked for barely": _target("orders") + "?aggregate",
    "an aggregate of some": _target("stops", ("id", "gt", 1), aggregate="count"),
    "groups": _target("kinds", groupBy="owner", aggregate="count,sum", fields="team"),
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(
    server, plain, records, name, logged, role
):
    target = READS[name]
    _query_log(server, logged)
    pythons = _ask(plain, target, role=role)
    if pythons.status != 200:
        # A role that may not read a column, or test one it reads masked, is refused alike.
        assert role == "masked" and pythons.status in (400, 403), pythons
        assert _never_kept(server, target, role=role) == pythons
        return
    _kept(server, target, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, target, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(1)
        _ask(server, target, role=role, **_PYTHONS)  # a record names this server's tables
        assert kept == records.take(1)
    else:
        assert records.rest() == []


def test_the_reads_compared_hold_what_they_are_named_for(server):
    """So that no comparison above is of two empty answers."""
    assert [r["id"] for r in _data(_kept(server, READS["a page"]))] == [2]
    assert [r["id"] for r in _data(_kept(server, READS["a list"]))] == [1, 3]
    assert _data(_kept(server, READS["a related row"]))[0]["order"] == {"region": "east"}
    assert _data(_kept(server, READS["an aggregate of some"])) == {"count": 2}
    assert len(_data(_kept(server, READS["groups"]))) == 2
    assert _data(_kept(server, READS["related rows"]))[0]["links"]
    assert len(_data(_kept(server, READS["groups with their rows"]))) == 2


# -- a filter's values ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "field", "comparator", "values"),
    [
        ("orders", "id", "eq", [1, 2, 99, -2147483648]),
        ("stops", "id", "gte", [1, 3, 0]),
        ("stops", "id", "lt", [3, 1]),
        ("stops", "zone", "eq", ["", "it's", "é\U0001f600", 'Ün"it\\']),
        ("stops", "zone", "neq", ["a", "b\0c", "a\nb"]),
        ("stops", "fare", "gt", ["0", "17.7", "18.00"]),
        ("stops", "day", "eq", ["2024-01-01", "1999-12-31", "no day"]),
        ("stops", "picked", "lte", ["2024-01-01T00:00:00Z", "1999-01-01 00:00:00+02"]),
        ("stops", "shared", "eq", ["true", "false"]),
        ("stops", "id", "eq", ["1", "3"]),
        ("parcels", "code", "eq", ["00000000-0000-0000-0000-000000000007", "x"]),
    ],
)
def test_reads_that_differ_in_a_filters_value_are_each_answered_as_python_does(
    server, plain, records, table, field, comparator, values
):
    """One caller's value is in no other's answer or record, whether or not the plan is shared."""
    _query_log(server, True)

    def of(value: Any) -> str:
        return _target(table, (field, comparator, value), fields="id", orderBy=_BY_ID)

    for _ in range(3):
        for value in values:
            _ask(server, of(value))
    for value in values:
        pythons = _ask(plain, of(value))
        records.settled()
        assert _ask(server, of(value)) == pythons, value
        kept = records.take(1)
        _ask(server, of(value), **_PYTHONS)
        assert kept == records.take(1), value


@pytest.mark.parametrize(
    ("field", "comparator", "value", "refused"),
    [("id", "eq", "1", "x"), ("id", "eq", 1, 1.5), ("fare", "gt", "0", 0)],
)
def test_a_value_the_endpoint_refuses_is_refused_as_python_refuses_it(
    server, plain, field, comparator, value, refused
):
    """A value that is none of its column's type, sent where a kept read binds another's."""
    _stays_kept(server, _target("stops", (field, comparator, value), fields="id"))
    other = _target("stops", (field, comparator, refused), fields="id")
    answer = _ask(server, other)
    assert answer.status == 400
    assert answer == _ask(plain, other)


@pytest.mark.parametrize(
    ("table", "field", "comparator", "first", "second"),
    [
        ("orders", "id", "eq", 1, 2),
        ("stops", "id", "gt", 2, 1),
        ("stops", "zone", "neq", "a", "b"),
    ],
)
def test_reads_that_differ_in_a_filters_value_share_one_plan(
    server, plain, table, field, comparator, first, second
):
    one, other = (_target(table, (field, comparator, v), orderBy=_BY_ID) for v in (first, second))
    _stays_kept(server, one)
    state = _state(server)
    assert _ask(server, other) == _ask(plain, other)
    assert _state(server)["served"] == state["served"] + 1
    assert _state(server)["kept"] == state["kept"]


def test_two_values_of_one_filter_are_bound_each_in_its_place(server, plain):
    def of(low: int, high: int, zone: str) -> str:
        where = (("id", "gte", low), ("zone", "neq", zone), ("id", "lte", high))
        return _target("stops", *where, fields="id", orderBy=_BY_ID)

    _stays_kept(server, of(1, 3, "a"))
    served = _state(server)["served"]
    for bounds in ((1, 1, "b"), (3, 3, "c"), (3, 1, "d"), (1, 3, "")):
        assert _ask(server, of(*bounds)) == _ask(plain, of(*bounds)), bounds
    assert _state(server)["served"] == served + 4


def test_the_last_of_two_values_for_one_comparison_is_the_one_read(server, plain):
    def of(first: int, last: int) -> str:
        return _target("orders", ("id", "eq", first), ("id", "eq", last))

    _stays_kept(server, of(1, 2))
    for pair in ((2, 1), (1, 1), (2, 2), (99, 1)):
        assert _ask(server, of(*pair)) == _ask(plain, of(*pair)), pair


def test_a_to_one_path_that_matches_several_rows_answers_one_as_python_does(server, plain):
    """Order 1 has one link and order 2 has two: the statement reads one row of a to-one
    (compiler/sql_selection.py), so the adapter and Python answer the same one."""

    def of(order: int) -> str:
        return _target("orders", ("id", "eq", order), fields="id,link.toll")

    _stays_kept(server, of(1))
    served = _state(server)["served"]
    several = _ask(server, of(2))
    assert _state(server)["served"] == served + 1
    assert several == _ask(plain, of(2))
    assert list(_data(several)[0]["link"]) == ["toll"]


# -- what stays Python's --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "how"),
    [
        (_ROWS, {"accept": "text/csv"}),
        (_ROWS, {"accept": "application/vnd.apache.arrow.stream"}),
        (_ROWS, {"X-Provisa-Stats": "true"}),
        (_ROWS, {"X-Provisa-Cache": "true"}),
        (_ROWS, {"method": "HEAD"}),
        (_ROWS, {"method": "POST"}),
        (_ROWS + "&domains=sales", {}),
        (_ROWS + "&limit=1&limit=2", {}),
        (_target("orders", filter="[{"), {}),
        (_target("orders", filter="{}"), {}),
        (_target("orders", filter="[1]"), {}),
        (_target("orders", limit="x"), {}),
        (_target("orders", fields="nothing"), {}),
        (_target("orders", ("nothing", "eq", 1)), {}),
        (_target("nowhere"), {}),
        (_target("orders", groupBy="region"), {}),
        ("/data/rest/sales/orders?", {}),
        ("/data/rest/sales", {}),
    ],
)
def test_what_only_python_answers_is_never_kept(server, plain, target, how):
    if how.get("method") == "HEAD":
        # An answer without its body: its head alone is read.
        _stays_kept(server, target)
        served = _state(server)["served"]
        assert _head(server, target) == _head(plain, target)
        assert _state(server)["served"] == served
        return
    pythons = _ask(plain, target, **how)
    answer = _never_kept(server, target, **how)
    # The time split and the cache's age are each answer's own; so is an Arrow stream's framing.
    if not how.keys() & {"X-Provisa-Stats", "X-Provisa-Cache"}:
        assert _any_order(answer) == _any_order(pythons)


def _any_order(answer: Answer) -> Answer:
    """``answer`` with the methods of its Allow header sorted: Starlette names those of a set, in
    each process's own order."""
    headers = [
        (k, ", ".join(sorted(v.split(", "))) if k == "allow" else v) for k, v in answer.headers
    ]
    return answer._replace(headers=headers)


def _head(boot: WorkerBoot, target: str) -> bytes:
    with _connect(boot) as sock:
        sock.sendall(
            f"HEAD {target} HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
            "Connection: close\r\n\r\n".encode()
        )
        got = b""
        while data := sock.recv(1 << 16):
            got += data
    return b"\r\n".join(
        line for line in got.split(b"\r\n") if not line.lower().startswith(b"date:")
    )


def test_a_post_to_a_kept_reads_path_is_refused_as_python_refuses_it(server, plain):
    _stays_kept(server, _ROWS)
    served = _state(server)["served"]
    refused = _ask(server, _ROWS, method="POST")
    assert refused.status == 405
    assert _any_order(refused) == _any_order(_ask(plain, _ROWS, method="POST"))
    assert _state(server)["served"] == served


def test_a_path_written_another_way_is_answered_as_python_answers_it(server, plain):
    _stays_kept(server, _ROWS)
    other = _ROWS.replace("orders", "%6Frders")
    assert _ask(server, other) == _ask(plain, other) == _ask(plain, _ROWS)


# -- the data, the model and the limits -----------------------------------------------------------


def _write_source(boot: WorkerBoot, statement: str) -> None:
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text(statement))
    engine.dispose()


def test_a_write_is_read_by_the_next_request(server):
    before = _kept(server, _ROWS)
    _write_source(server, "UPDATE public.orders SET region = region || '!' WHERE id = 1")
    try:
        assert _data(_ask(server, _ROWS)) != _data(before)
        assert _ask(server, _ROWS) == _ask(server, _ROWS, **_PYTHONS)
    finally:
        _write_source(server, "UPDATE public.orders SET region = rtrim(region, '!') WHERE id = 1")


def test_a_masked_role_and_a_ruled_one_read_their_own(server):
    target = _target("orders", fields="id,region", orderBy=_BY_ID)
    whole = _data(_kept(server, target))
    assert len(whole) == 2 and {r["region"] for r in whole} == {"east", "west"}
    part = _data(_kept(server, target, role="masked"))
    assert part == [{"id": 1, "region": "***"}]


def test_a_kept_reads_bytes_are_metered_as_pythons_are(server):
    target = READS["every kind of value"]
    size = len(_kept(server, target).body)

    def metered() -> int:
        time.sleep(1.5)  # the adapter's are given by the thread that tends it
        with _connect(server) as sock:
            return json.loads(_send(sock, "GET", "/test/egress", b"", {}).body)["default"]

    def of(headers: dict[str, str]) -> int:
        before = metered()
        for _ in range(7):
            _ask(server, target, **headers)
        return metered() - before

    served = _state(server)["served"]
    kept = of({})
    assert _state(server)["served"] == served + 7
    assert kept == of(_PYTHONS) == 7 * size


def test_a_kept_read_that_reaches_the_role_s_row_limit_is_pythons(server):
    target = _target("trips", fields="id", orderBy=_BY_ID)
    _set(server, limits__default_row_limit=4)
    try:
        assert _kept(server, target) == _ask(server, target, **_PYTHONS)
        _write_source(server, "INSERT INTO public.trips (id) VALUES (40), (41)")
        try:
            served = _state(server)["served"]
            cut = _ask(server, target)
            assert _state(server)["served"] == served
            assert cut == _ask(server, target, **_PYTHONS)
            assert "x-provisa-warnings" in dict(cut.headers)
        finally:
            _write_source(server, "DELETE FROM public.trips WHERE id IN (40, 41)")
    finally:
        _set(server, limits__default_row_limit=None)


def test_an_answer_with_a_list_of_the_role_s_limit_is_pythons(server):
    """A list of exactly as many entries may have been cut, which the answer says (REQ-005)."""

    def of(stop: int) -> str:
        return _target("stops", ("id", "eq", stop), fields="id,links.id")

    _set(server, limits__default_row_limit=2)
    try:
        _stays_kept(server, of(3))  # of one link
        served = _state(server)["served"]
        full = _ask(server, of(1))
        assert _state(server)["served"] == served
        assert full == _ask(server, of(1), **_PYTHONS)
        assert "x-provisa-warnings" in dict(full.headers)
    finally:
        _set(server, limits__default_row_limit=None)


def test_a_list_of_the_role_s_limit_past_the_first_rows_read_is_pythons(server):
    """The rows are read 32 at a time. The request's own limit is below the role's, so nothing but
    the list itself says that the answer may be cut."""
    target = _target("stops", fields="id,links.id", orderBy=_BY_ID, limit=35)
    _set(server, limits__default_row_limit=40)
    _write_source(server, "INSERT INTO public.stops (id) SELECT generate_series(101, 140)")
    try:
        _stays_kept(server, target)
        assert len(_data(_ask(server, target))) == 35
        _write_source(
            server,
            "INSERT INTO public.links (id, trip_id) SELECT n, 132 FROM generate_series(201, 240) n",
        )
        served = _state(server)["served"]
        full = _ask(server, target)
        assert _state(server)["served"] == served
        assert full == _ask(server, target, **_PYTHONS)
        assert _data(full)[34]["id"] == 132 and len(_data(full)[34]["links"]) == 40
        assert "x-provisa-warnings" in dict(full.headers)
    finally:
        _write_source(server, "DELETE FROM public.links WHERE id > 200")
        _write_source(server, "DELETE FROM public.stops WHERE id > 100")
        _set(server, limits__default_row_limit=None)


def test_a_result_over_the_delivery_threshold_is_pythons(postgres):  # noqa: F811
    env = {"PROVISA_REDIRECT_ENABLED": "true", "PROVISA_REDIRECT_THRESHOLD": "2"}
    with _launched(postgres, "provisa_kept_rest_delivering", **_MODEL, env=env) as boot:

        def of(least: int) -> str:
            return _target("stops", ("id", "gt", least), fields="id", orderBy=_BY_ID)

        assert _kept(boot, of(1)) == _ask(boot, of(1), **_PYTHONS)
        served = _state(boot)["served"]
        over = _ask(boot, of(0))
        assert _state(boot)["served"] == served
        assert over.status == _ask(boot, of(0), **_PYTHONS).status
        # Groups and aggregates are never delivered elsewhere.
        groups = READS["groups"]
        assert _kept(boot, groups) == _ask(boot, groups, **_PYTHONS)


def test_the_sources_failure_is_answered_as_python_answers_it(server):
    _kept(server, _ROWS)
    _write_source(server, "ALTER TABLE public.orders RENAME TO orders_away")
    try:
        failed = _ask(server, _ROWS)
        pythons = _ask(server, _ROWS, **_PYTHONS)
    finally:
        _write_source(server, "ALTER TABLE public.orders_away RENAME TO orders")
    assert failed.status == 500
    assert failed == pythons
    assert _ask(server, _ROWS).status == 200


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    _query_log(server, True)
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, _ROWS)
        records.settled()
        with _locked(server, "orders") as waiting:
            start = time.monotonic()
            late = _ask(server, _ROWS)
            assert 1.5 < time.monotonic() - start < 10
            kept = records.take(1)
            pythons = _ask(server, _ROWS, **_PYTHONS)
            _until(lambda: waiting() == 0)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(1)]
        assert _ask(server, _ROWS).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    _kept(server, _ROWS)
    with _locked(server, "orders") as waiting:
        with _connect(server) as sock:
            sock.sendall(
                f"GET {_ROWS} HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n\r\n".encode()
            )
            _until(lambda: waiting() == 1)
        _until(lambda: waiting() == 0)
    assert _ask(server, _ROWS).status == 200


# -- callers who sign in --------------------------------------------------------------------------

_OWN = _target("kinds", fields="id,owner", orderBy=_BY_ID)


def test_one_callers_rows_are_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are: each reads their own rows."""
    callers = {name: _signed_in(secured, name, "owner") for name in ("alice", "bob")}
    for name in ("alice", "bob", "alice"):
        who = callers[name]
        pythons = _ask(secured, _OWN, role="owner", **who, **_PYTHONS)
        assert {r["owner"] for r in _data(pythons)} == {name}
        _stays_kept(secured, _OWN, role="owner", **who)
        assert _ask(secured, _OWN, role="owner", **who) == pythons


def test_a_caller_without_the_role_or_the_token_is_refused_as_python_refuses(secured):
    _stays_kept(secured, _ROWS, **_signed_in(secured, "holds", "analyst"))
    lacks = _signed_in(secured, "lacks", "masked")
    refused = _ask(secured, _ROWS, **lacks)
    assert refused.status == 403
    assert refused == _ask(secured, _ROWS, **lacks, **_PYTHONS)
    nobody = _ask(secured, _ROWS)
    assert nobody.status == 401
    assert nobody == _ask(secured, _ROWS, **_PYTHONS)


def test_a_revocation_holds_within_five_seconds(secured):
    who = _signed_in(secured, "rest-revoked", "analyst")
    _stays_kept(secured, _ROWS, **who)
    _write(secured, "DELETE FROM user_role_assignments WHERE user_id = 'rest-revoked'")
    saved = time.monotonic()
    while (refused := _ask(secured, _ROWS, **who)).status not in (401, 403):
        assert time.monotonic() - saved < 6
    assert refused == _ask(secured, _ROWS, **who, **_PYTHONS)


def test_a_roles_rate_limit_counts_both_paths_requests(secured):
    who = _signed_in(secured, "rest-counted", "limited")
    _stays_kept(secured, _OWN, role="limited", pause_s=1.0 / _LIMIT + 0.05, **who)
    time.sleep(1.2)  # out of the role's window
    served = _state(secured)["served"]
    for _ in range(_LIMIT):
        assert _ask(secured, _OWN, role="limited", **who).status == 200
    assert _state(secured)["served"] == served + _LIMIT
    refused = _ask(secured, _OWN, role="limited", **who)
    assert refused.status == 429
    assert refused == _ask(secured, _OWN, role="limited", **who, **_PYTHONS)


def test_a_roles_own_time_limit_ends_a_kept_read_as_python_ends_it(secured):
    who = _signed_in(secured, "rest-hurried", "brief")
    _stays_kept(secured, _OWN, role="brief", **who)
    with _locked(secured, "kinds") as waiting:
        start = time.monotonic()
        late = _ask(secured, _OWN, role="brief", **who)
        assert 1.0 < time.monotonic() - start < 8
        pythons = _ask(secured, _OWN, role="brief", **who, **_PYTHONS)
        _until(lambda: waiting() == 0)
    assert late.status == 504
    assert late == pythons


# -- spans, metrics, the access log and the processor's time --------------------------------------


@pytest.fixture(scope="module")
def traced(postgres):  # noqa: F811
    with _launched(
        postgres, "provisa_kept_rest_traced", **_MODEL, env={"OTEL_SDK_DISABLED": "false"}
    ) as boot:
        yield boot


@pytest.mark.parametrize("name", ["rows", "every aggregate", "a related row"])
def test_a_kept_reads_span_and_metrics_are_pythons(traced, name):
    target = READS[name]
    path = target.partition("?")[0]
    agent = {"User-Agent": "kept/1"}

    def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        time.sleep(1.5)  # the adapter's are written by the thread that tends it
        with _connect(traced) as sock:
            seen = json.loads(
                _send(sock, "GET", f"/test/signals?path={path}&method=GET", b"", {}).body
            )
        span = seen["spans"][0]
        assert span.pop("duration_ms") > 0
        for own in ("ts", "trace_id", "span_id"):
            del span[own]
        assert span["attrs"].pop("net.peer.port") > 0
        return span, seen["counted"][-1:]

    _ask(traced, target, **agent, **_PYTHONS)
    pythons_span, pythons_counted = signals()
    _kept(traced, target, **agent)
    span, counted = signals()
    facts, pythons_facts = span.pop("attrs"), pythons_span.pop("attrs")
    differ = {
        k: (facts.get(k), pythons_facts.get(k))
        for k in facts.keys() | pythons_facts.keys()
        if facts.get(k) != pythons_facts.get(k)
    }
    # A kept read runs none of the pipeline's stages, nor the compile stage that names the field.
    assert all(k.startswith("stage.") or k == "graphql.field" for k in differ), differ
    assert facts["db.row_count"] == pythons_facts["db.row_count"] > 0
    assert (span, counted) == (pythons_span, pythons_counted)


def test_a_kept_reads_span_names_its_own_filter_and_no_other_callers(traced):
    """The plan is one caller's; each request's span holds the query string it was sent with."""

    def of(zone: str) -> str:
        return _target("stops", ("zone", "neq", zone), fields="id")

    def url() -> str:
        time.sleep(1.5)
        with _connect(traced) as sock:
            asked = "/test/signals?path=/data/rest/sales/stops&method=GET"
            seen = json.loads(_send(sock, "GET", asked, b"", {}).body)
        return urllib.parse.unquote_plus(seen["spans"][0]["attrs"]["http.url"])

    _stays_kept(traced, of("first-callers"))
    served = _state(traced)["served"]
    _ask(traced, of("second & café"))
    assert _state(traced)["served"] == served + 1
    kept = url()
    assert "second & café" in kept and "first-callers" not in kept
    _ask(traced, of("second & café"), **_PYTHONS)
    assert url() == kept


@pytest.mark.parametrize("name", ["rows", "a bound number", "an aggregate"])
def test_the_processors_time_a_kept_read_takes(server, name, capsys):
    """Requests a second and CPU a request, on one connection, by each path."""
    target = READS[name]
    _query_log(server, False)
    _stays_kept(server, target)
    worker = psutil.Process(server.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    def measured(sock: Any, count: int, headers: dict[str, str]) -> tuple[float, float]:
        asked = {"X-Provisa-Role": "analyst", **headers}
        _send(sock, "GET", target, b"", asked)
        before, start = spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "GET", target, b"", asked)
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
                f"\n/data/rest {name}, {path}: "
                f"{cpu:.3f} ms of CPU a request, {rate:.0f} requests a second"
            )
    assert after[0] < before[0] / 5
