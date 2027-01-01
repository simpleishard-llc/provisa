# Copyright (c) 2026 Kenneth Stott
# Canary: 66283ce0-df33-4d26-a3e3-38e874554bd2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tests for PEP 249 DB-API 2.0 interface (AK3)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
import respx
import httpx

from provisa_client import adbc_connect, connect
from provisa_client.dbapi import (
    Connection,
    DataError,
    OperationalError,
    ProgrammingError,
    _is_graphql,
)

BASE = "http://localhost:8001"


# ── _is_graphql() ─────────────────────────────────────────────────────────────


def test_is_graphql_curly_brace():
    assert _is_graphql("{ orders { id } }") is True


def test_is_graphql_query_keyword():
    assert _is_graphql("query GetOrders { orders { id } }") is True


def test_is_graphql_mutation_keyword():
    assert _is_graphql("mutation CreateOrder { createOrder { id } }") is True


def test_is_graphql_case_insensitive():
    assert _is_graphql("  Query GetOrders { orders { id } }") is True


def test_is_not_graphql_sql():
    assert _is_graphql("SELECT id FROM orders") is False


def test_is_not_graphql_select_lower():
    assert _is_graphql("select * from orders") is False


# ── connect() authentication ──────────────────────────────────────────────────


@respx.mock
def test_connect_authenticates_and_stores_token():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "my-token"})
    )
    conn = connect(BASE, username="alice", password="secret", role="analyst")
    assert conn._token == "my-token"
    assert conn._role == "analyst"


def _connect_dbapi(url: str = BASE, **given):
    return connect(url, username="testuser", password="wrong", **given)


def _connect_adbc(url: str = BASE, **given):
    with patch("pyarrow.flight.connect", return_value=MagicMock()):
        return adbc_connect(url, user="testuser", password="wrong", **given)


both_clients = pytest.mark.parametrize("sign_in", [_connect_dbapi, _connect_adbc])

_NO_SIGN_IN = {
    "detail": "This deployment has no sign-in",
    "code": "auth.no_password_sign_in",
    "params": {},
}


@both_clients
@pytest.mark.parametrize(
    "answer, said",
    [
        (
            httpx.Response(401, json={"detail": "Invalid username or password", "code": "x"}),
            ["401", "Invalid username or password"],
        ),
        (httpx.Response(429, json={"detail": "Too many attempts"}), ["429", "Too many attempts"]),
        (httpx.Response(503, text="upstream unavailable"), ["503", "upstream unavailable"]),
        # Not this server's "no sign-in here": the URL names something else.
        (httpx.Response(404, json={"detail": "Not Found"}), ["404", "Not Found"]),
        (httpx.Response(200, json={"token": "old-shape"}), ["access_token"]),
        (httpx.Response(200, text="<html>a proxy's page</html>"), ["access_token"]),
    ],
)
@respx.mock
def test_a_refused_sign_in_raises_with_the_servers_reason(sign_in, answer, said):
    respx.post(f"{BASE}/auth/login").mock(return_value=answer)
    with pytest.raises(OperationalError) as refused:
        sign_in()
    for part in said:
        assert part in str(refused.value)


@both_clients
@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
@respx.mock
def test_a_server_that_cannot_be_reached_raises(sign_in, failure):
    respx.post(f"{BASE}/auth/login").mock(side_effect=failure)
    with pytest.raises(OperationalError, match=f"cannot reach {BASE}.*{failure}"):
        sign_in(role="analyst")


@both_clients
@respx.mock
def test_a_deployment_with_no_sign_in_takes_the_username_as_the_requested_role(sign_in):
    """REQ-486: that server authenticates nobody and honours the role it is asked for."""
    respx.post(f"{BASE}/auth/login").mock(return_value=httpx.Response(404, json=_NO_SIGN_IN))
    conn = sign_in()
    assert conn._token is None
    assert conn._role == "testuser"
    assert sign_in(role="steward")._role == "steward"


@both_clients
@respx.mock
def test_a_url_ending_in_a_slash_signs_in(sign_in):
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    assert sign_in(f"{BASE}/")._token == "tok"


@respx.mock
def test_connect_context_manager():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    with connect(BASE, username="u", password="p") as conn:
        assert not conn._closed
    assert conn._closed


# ── execute() GraphQL ─────────────────────────────────────────────────────────


@respx.mock
def test_execute_graphql_returns_rows():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"orders": [{"id": 1, "amount": 9.99}, {"id": 2, "amount": 4.50}]}},
        )
    )
    conn = connect(BASE, username="u", password="p", role="analyst")
    cur = conn.cursor()
    cur.execute("{ orders { id amount } }")
    rows = cur.fetchall()
    assert rows == [(1, 9.99), (2, 4.50)]


@respx.mock
def test_execute_graphql_sets_description():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"orders": [{"id": 1, "name": "foo"}]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("{ orders { id name } }")
    assert cur.description is not None
    col_names = [d[0] for d in cur.description]
    assert col_names == ["id", "name"]


@respx.mock
def test_execute_graphql_raises_on_errors():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"errors": [{"message": "field not found"}]},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    with pytest.raises(ProgrammingError):
        cur.execute("{ badField { id } }")


# ── execute() SQL ─────────────────────────────────────────────────────────────


@respx.mock
def test_execute_sql_returns_rows():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/sql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"_sql": [{"id": 10, "status": "active"}]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("SELECT id, status FROM orders")
    rows = cur.fetchall()
    assert rows == [(10, "active")]


@respx.mock
def test_execute_sql_list_response():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/sql").mock(
        return_value=httpx.Response(
            200,
            json=[{"id": 5, "val": "x"}],
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("SELECT id, val FROM t")
    assert cur.fetchall() == [(5, "x")]


# ── parameters ────────────────────────────────────────────────────────────────


def _sent(query: str, parameters) -> dict:
    """The body the cursor posts for ``query`` with ``parameters``."""
    with respx.mock:
        route = respx.post(url__regex=f"{BASE}/data/(sql|graphql)").mock(
            return_value=httpx.Response(200, json={"data": {"sql": []}})
        )
        Connection(base_url=BASE, token="tok").cursor().execute(query, parameters)
        return json.loads(route.calls.last.request.content)


@pytest.mark.parametrize(
    "value",
    ["Alice", "O'Brien", "x' OR '1'='1", "a -- b", "$1 :v", 42, 9.99, True, False, None],
)
def test_a_value_is_sent_beside_the_statement_and_never_in_it(value):
    body = _sent("SELECT * FROM t WHERE c = :v", {"v": value})
    assert body["sql"] == "SELECT * FROM t WHERE c = $1"
    assert len(body["params"]) == 1
    assert body["params"][0] == value and type(body["params"][0]) is type(value)


@pytest.mark.parametrize(
    "query, sql, params",
    [
        ("SELECT :a, :ab", "SELECT $1, $2", ["A", "AB"]),
        ("SELECT :ab, :a, :ab", "SELECT $1, $2, $1", ["AB", "A"]),
        ("SELECT ':a', 'it''s :a', :a", "SELECT ':a', 'it''s :a', $1", ["A"]),
        (r"SELECT E'it\'s :a', :a", r"SELECT E'it\'s :a', $1", ["A"]),
        ('SELECT "x:a", ":a", :a', 'SELECT "x:a", ":a", $1', ["A"]),
        ("SELECT :a -- not :ab\n, 1", "SELECT $1 -- not :ab\n, 1", ["A"]),
        ("SELECT /* not :ab */ :a", "SELECT /* not :ab */ $1", ["A"]),
        ("SELECT $$ :ab $$, $t$ :ab $t$, :a", "SELECT $$ :ab $$, $t$ :ab $t$, $1", ["A"]),
        ("SELECT :a::date, x::a", "SELECT $1::date, x::a", ["A"]),
        ("SELECT x[1:2], :a", "SELECT x[1:2], $1", ["A"]),
    ],
)
def test_a_placeholder_is_a_whole_name_outside_quotes_and_comments(query, sql, params):
    assert _sent(query, {"a": "A", "ab": "AB"}) == {"sql": sql, "params": params}


@pytest.mark.parametrize("parameters", [None, {}])
def test_a_statement_with_no_parameters_is_sent_as_written(parameters):
    query = "SELECT ':a', x::date FROM t"
    assert _sent(query, parameters) == {"sql": query}


@pytest.mark.parametrize(
    "value, sql, sent",
    [
        (dt.date(2026, 1, 2), "CAST($1 AS DATE)", "2026-01-02"),
        (dt.datetime(2026, 1, 2, 3, 4, 5), "CAST($1 AS TIMESTAMP)", "2026-01-02 03:04:05"),
        (
            dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC),
            "CAST($1 AS TIMESTAMP WITH TIME ZONE)",
            "2026-01-02 03:04:05+00:00",
        ),
        (dt.time(3, 4, 5), "CAST($1 AS TIME)", "03:04:05"),
        (Decimal("12345678901234567.89"), "CAST($1 AS DECIMAL(19, 2))", "12345678901234567.89"),
        (Decimal("-0.005"), "CAST($1 AS DECIMAL(3, 3))", "-0.005"),
        (Decimal("1E+3"), "CAST($1 AS DECIMAL(4, 0))", "1000"),
    ],
)
def test_a_value_json_has_no_form_for_is_sent_as_text_and_read_as_its_type(value, sql, sent):
    body = _sent("SELECT :v", {"v": value})
    assert body["sql"] == f"SELECT {sql}"
    assert body["params"] == [sent]


@pytest.mark.parametrize("value", [b"x", float("nan"), Decimal("Infinity"), object()])
def test_a_value_that_cannot_be_sent_is_refused_by_name(value):
    cur = Connection(base_url=BASE, token="tok").cursor()
    with pytest.raises(DataError, match="'v'"):
        cur.execute("SELECT :v", {"v": value})


@pytest.mark.parametrize(
    "query, parameters, named",
    [
        ("SELECT :a, :b", {"a": 1}, "'b'"),
        ("SELECT $1, :a", {"a": 1}, r"\$1"),  # its value would be taken for :a's
        ("SELECT :a", [1], "by name"),
    ],
)
def test_parameters_that_do_not_fit_the_statement_are_refused(query, parameters, named):
    cur = Connection(base_url=BASE, token="tok").cursor()
    with pytest.raises(ProgrammingError, match=named):
        cur.execute(query, parameters)


def test_a_graphql_querys_parameters_are_its_variables():
    query = "query Q($region: String) { o: orders(region: $region) { id } }"
    body = _sent(query, {"region": "x' OR '1'='1", "orders": "a name in the text"})
    assert body["query"] == query
    assert body["variables"] == {"region": "x' OR '1'='1", "orders": "a name in the text"}


# ── fetchone / fetchmany / fetchall ───────────────────────────────────────────


@respx.mock
def test_fetchone_returns_single_row():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"items": [{"id": 1}, {"id": 2}, {"id": 3}]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("{ items { id } }")
    assert cur.fetchone() == (1,)
    assert cur.fetchone() == (2,)
    assert cur.fetchone() == (3,)
    assert cur.fetchone() is None


@respx.mock
def test_fetchmany_respects_size():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"items": [{"id": i} for i in range(5)]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("{ items { id } }")
    batch = cur.fetchmany(3)
    assert len(batch) == 3
    rest = cur.fetchall()
    assert len(rest) == 2


@respx.mock
def test_fetchmany_uses_arraysize_default():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"items": [{"id": 1}, {"id": 2}]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.arraysize = 1
    cur.execute("{ items { id } }")
    assert cur.fetchmany() == [(1,)]


# ── rowcount ──────────────────────────────────────────────────────────────────


@respx.mock
def test_rowcount_set_after_execute():
    respx.post(f"{BASE}/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "tok"})
    )
    respx.post(f"{BASE}/data/graphql").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"items": [{"id": 1}, {"id": 2}]}},
        )
    )
    conn = connect(BASE, username="u", password="p")
    cur = conn.cursor()
    cur.execute("{ items { id } }")
    assert cur.rowcount == 2


# ── closed cursor / connection ────────────────────────────────────────────────


def test_closed_cursor_raises():
    conn = Connection(base_url=BASE, token=None, role="admin")
    cur = conn.cursor()
    cur.close()
    with pytest.raises(OperationalError):
        cur.execute("SELECT 1")


def test_closed_connection_raises_on_cursor():
    conn = Connection(base_url=BASE, token=None, role="admin")
    conn.close()
    with pytest.raises(OperationalError):
        conn.cursor()


# ── no-op commit / rollback ───────────────────────────────────────────────────


def test_commit_is_noop():
    conn = Connection(base_url=BASE, token=None, role="admin")
    conn.commit()  # must not raise


def test_rollback_is_noop():
    conn = Connection(base_url=BASE, token=None, role="admin")
    conn.rollback()  # must not raise
