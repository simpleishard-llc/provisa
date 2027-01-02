# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7e4c19-8f3a-4d62-b05e-9a1c6d3f7e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``GET`` or ``POST /data/sparql`` read kept for the compiled HTTP adapter is answered
as Python answers it, in every form the endpoint writes a SELECT and an ASK in.

Each answer is compared with that of a pipeline that keeps nothing (tests/kept_reads_main.py): a
server of its own (``plain``), or, where the test changes the server or its data, a request to the
same one that carries a ``baggage`` header."""

# Requirements: REQ-2404, REQ-2135, REQ-2176

from __future__ import annotations

import contextlib
import functools
import json
import time
import urllib.parse
from collections.abc import Iterator
from typing import Any

import psutil
import pytest
import sqlalchemy as sa
from rdflib import Graph, URIRef

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit import test_http_cypher_adapter as cypher
from tests.unit import test_http_sql_adapter as sql_adapter
from tests.unit.test_http_cypher_adapter import _MODEL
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
from tests.unit.rdflib_writers import rdflib_select
from tests.unit.test_http_sql_adapter import _LIMIT, _role, _rule

#: server.public_url, which every subject IRI and the vocabulary start with.
_BASE = "https://data.example"
_V = f"{_BASE}/vocab/sales"
_PREFIXES = (
    f"PREFIX o: <{_V}/orders#> PREFIX t: <{_V}/trips#> PREFIX k: <{_V}/kinds#> "
    f"PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> "
)
_ORDERS, _TRIPS, _KINDS = f"<{_V}/orders>", f"<{_V}/trips>", f"<{_V}/kinds>"


def _public(boot: WorkerBoot) -> None:
    _set(boot, server__public_url=_BASE)


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_sparql", **_MODEL) as boot:
        _public(boot)
        yield boot


@pytest.fixture(scope="module")
def plain(postgres):  # noqa: F811
    """The same model and rows, where no SPARQL read is kept."""
    with _launched(
        postgres, "provisa_kept_sparql_plain", **_MODEL, env={"KEPT_READS_NO_SPARQL": "1"}
    ) as boot:
        _public(boot)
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
        "provisa_kept_sparql_secured",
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
        _public(boot)
        yield boot


#: How a query is sent (SPARQL 1.1 Protocol, section 2.1).
METHODS = ("get", "post", "form")


def _ask(
    boot: WorkerBoot,
    query: str,
    *,
    method: str = "get",
    role: str = "analyst",
    accept: str | None = None,
    path: str = "/data/sparql",
    **headers: str,
) -> Answer:
    sent: dict[str, str] = {"X-Provisa-Role": role, **headers}
    if accept is not None:
        sent["Accept"] = accept
    text = _PREFIXES + query
    if method == "get":
        asked = urllib.parse.urlencode({"query": text})
        target, body = f"{path}{'&' if '?' in path else '?'}{asked}", b""
    elif method == "post":
        target, body = path, text.encode()
        sent.setdefault("Content-Type", "application/sparql-query")
    else:
        target, body = path, urllib.parse.urlencode({"query": text}).encode()
        sent.setdefault("Content-Type", "application/x-www-form-urlencoded")
    with _connect(boot) as sock:
        return _send(sock, method.upper() if method == "get" else "POST", target, body, sent)


_kept = functools.partial(sql_adapter._kept, ask=_ask)
_stays_kept = functools.partial(sql_adapter._stays_kept, ask=_ask)
_never_kept = functools.partial(sql_adapter._never_kept, ask=_ask)


def _bindings(answer: Answer) -> list[dict[str, Any]]:
    assert answer.status == 200, answer
    return json.loads(answer.body)["results"]["bindings"]


#: Every read of more than one row is ordered to the last tie: two servers may give tied rows in
#: either order.
READS: dict[str, str] = {
    "rows": f"SELECT ?o ?region WHERE {{ ?o a {_ORDERS} ; o:region ?region }} ORDER BY ?o",
    # Each column of every type a trip has, under the predicate it is published by.
    "every kind of value": f"SELECT ?t ?p ?v WHERE {{ ?t a {_TRIPS} ; ?p ?v }} ORDER BY ?t ?p ?v",
    "nothing bound": f"SELECT ?t ?zone WHERE {{ ?t a {_TRIPS} OPTIONAL {{ ?t t:zone ?zone }} }} ORDER BY ?t",
    "a value written in it": "SELECT ?o WHERE { ?o o:region 'east' }",
    "a filter": ("SELECT ?t ?fare WHERE { ?t t:fare ?fare FILTER(?fare < 18.5) } ORDER BY ?fare"),
    "no row": "SELECT ?o WHERE { ?o o:region 'nowhere' }",
    "a limit": f"SELECT ?o WHERE {{ ?o a {_ORDERS} }} ORDER BY ?o LIMIT 1",
    "an aggregate": f"SELECT (COUNT(?t) AS ?n) WHERE {{ ?t a {_TRIPS} }}",
    "distinct": "SELECT DISTINCT ?region WHERE { ?o o:region ?region } ORDER BY ?region",
    "a class": "SELECT ?o ?c WHERE { ?o a ?c . ?o o:region 'east' } ORDER BY ?o ?c",
}
ASKS: dict[str, str] = {
    "true": f"ASK {{ ?o a {_ORDERS} }}",
    "false": "ASK { ?o o:region 'nowhere' }",
}
#: An Accept header, and the form it asks a SELECT's answer in.
ACCEPTS: dict[str, str | None] = {
    "json": "application/sparql-results+json",
    "xml": "application/sparql-results+xml",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "none": None,
    "any": "*/*",
    "json by alias": "application/json",
    "ranked": "text/csv;q=0.4, application/sparql-results+xml;q=0.9",
    # A parameter other than the quality is read past, as Python reads it.
    "with parameters": "text/csv;q=0.5;level=1, application/sparql-results+xml;q=0.4",
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(
    server, plain, records, name, logged, role
):
    query = READS[name]
    _query_log(server, logged)
    pythons = _ask(plain, query, role=role)
    if pythons.status != 200:
        # A role refused a column the query reads (a masked one in a filter) is refused alike.
        assert (role, pythons.status) == ("masked", 403), pythons
        assert _never_kept(server, query, role=role) == pythons
        return
    if name == "every kind of value":
        held = _bindings(pythons)
        assert len(held) > 10 and all(set(b) == {"t", "p", "v"} for b in held), held
    _kept(server, query, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, query, role=role) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(1)
        _ask(server, query, role=role, **_PYTHONS)  # a record names this server's tables
        assert kept == records.take(1)
    else:
        assert records.rest() == []


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("accept", ACCEPTS)
@pytest.mark.parametrize("name", ["rows", "every kind of value", "nothing bound"])
def test_each_form_of_answer_is_pythons_however_the_query_is_sent(
    server, plain, name, accept, method
):
    query, sent = READS[name], ACCEPTS[accept]
    pythons = _ask(plain, query, method=method, accept=sent)
    assert pythons.status == 200, pythons
    assert _kept(server, query, method=method, accept=sent) == pythons


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("accept", ["json", "xml", "none", "any"])
@pytest.mark.parametrize("name", ASKS)
def test_an_ask_is_answered_as_python_answers_it(server, plain, name, accept, method):
    query, sent = ASKS[name], ACCEPTS[accept]
    pythons = _ask(plain, query, method=method, accept=sent)
    assert pythons.status == 200, pythons
    assert _kept(server, query, method=method, accept=sent) == pythons


def test_ways_of_sending_one_query_are_each_kept_apart(server, plain):
    """The answer is the same; the read is named by how it was sent, each kept once."""
    query = READS["rows"]
    for method in METHODS:
        _kept(server, query, method=method)
    kept = _state(server)["kept"]
    for method in METHODS:
        served = _state(server)["served"]
        assert _ask(server, query, method=method) == _ask(plain, query, method=method)
        assert _state(server)["served"] == served + 1
    assert _state(server)["kept"] == kept


def test_a_masked_role_and_a_ruled_one_read_their_own(server):
    query = READS["rows"]
    whole = _bindings(_kept(server, query))
    assert len(whole) == 2 and {b["region"]["value"] for b in whole} == {"east", "west"}
    part = _bindings(_kept(server, query, role="masked"))
    assert [b["region"]["value"] for b in part] == ["***"]


def test_a_kept_reads_bytes_are_metered_as_pythons_are(server):
    query = READS["every kind of value"]
    size = len(_kept(server, query).body)

    def metered() -> int:
        time.sleep(1.5)  # the adapter's are given by the thread that tends it
        with _connect(server) as sock:
            return json.loads(_send(sock, "GET", "/test/egress", b"", {}).body)["default"]

    def of(headers: dict[str, str]) -> int:
        before = metered()
        for _ in range(7):
            _ask(server, query, **headers)
        return metered() - before

    served = _state(server)["served"]
    kept = of({})
    assert _state(server)["served"] == served + 7
    assert kept == of(_PYTHONS) == 7 * size


# -- answers written as their rows come (REQ-2194) -------------------------------------------------

_LONG = 'é, "<&> ' * 3000


@contextlib.contextmanager
def _long_orders(boot: WorkerBoot, count: int = 90) -> Iterator[list[dict[str, Any]]]:
    """``count`` more orders while it is open, of 27 kB each: the solutions of ``_LONG_READ``, past
    what is held before an answer is begun."""
    _write(
        boot,
        "INSERT INTO public.orders (id, region) "
        f"SELECT n, n || '{_LONG}' FROM generate_series(10000, {9999 + count}) AS n",
    )
    try:
        yield [
            {"o": {"iri": f"{_BASE}/id/sales/orders/{n}"}, "region": {"literal": f"{n}{_LONG}"}}
            for n in range(10000, 10000 + count)
        ]
    finally:
        _write(boot, "DELETE FROM public.orders WHERE id >= 10000")


#: Its own limit is under the role's (100 rows), so nothing its last row says is in the headers.
_LONG_READ = (
    "SELECT ?o ?region WHERE { ?o o:id ?id ; o:region ?region FILTER(?id >= 10000) } "
    "ORDER BY ?id LIMIT 95"
)


@pytest.mark.parametrize("accept", ["json", "xml", "csv", "tsv"])
def test_a_long_answer_is_streamed_as_rdflib_writes_it(plain, accept):
    with _long_orders(plain) as solutions:
        answer = _ask(plain, _LONG_READ, accept=ACCEPTS[accept])
    assert answer.status == 200, answer.body[:500]
    assert ("transfer-encoding", "chunked") in answer.headers
    string = {"datatype": "http://www.w3.org/2001/XMLSchema#string"}
    typed = [{**s, "region": {**s["region"], **string}} for s in solutions]
    assert answer.body == rdflib_select(["o", "region"], typed, _BASE, accept)


@pytest.mark.parametrize("fmt", ["turtle", "ntriples"])
def test_a_long_export_a_row_limit_cuts_says_so(plain, fmt):
    """REQ-1949: a file past what is held before one is begun, of queries the role's 100 rows
    bound, is answered whole, since its headers say that one was cut. One query reads the class's
    membership and two columns, a row each."""
    asked = json.dumps({"scope": "class", "value": f"{_V}/orders", "format": fmt}).encode()

    def export() -> Answer:
        with _connect(plain) as sock:
            path = "/data/sparql/export"
            return _send(sock, "POST", path, asked, {"X-Provisa-Role": "analyst"})

    with _long_orders(plain, 30) as solutions:
        whole = export()
    with _long_orders(plain, 40):
        cut = export()
    for answer in (whole, cut):
        assert answer.status == 200, answer.body[:500]
        assert len(answer.body) > 384 * 1024
    said = "The answer was cut at 100 rows"
    assert not any(said in value for _, value in whole.headers)
    assert any(said in value for _, value in cut.headers)
    graph = Graph().parse(data=whole.body, format={"ntriples": "nt"}.get(fmt, fmt))
    regions = {str(s): str(o) for s, o in graph.subject_objects(URIRef(f"{_V}/orders#region"))}
    assert len(regions) == len(solutions) + 2
    assert all(regions[s["o"]["iri"]] == s["region"]["literal"] for s in solutions)


def test_a_graph_is_the_same_in_each_form(plain):
    made = f"CONSTRUCT {{ ?t ?p ?v }} WHERE {{ ?t a {_TRIPS} ; ?p ?v }}"
    answers = {
        fmt: _ask(plain, made, accept=media)
        for fmt, media in (
            ("turtle", "text/turtle"),
            ("nt", "application/n-triples"),
            ("json-ld", "application/ld+json"),
        )
    }
    assert {a.status for a in answers.values()} == {200}, answers
    turtle, nt, json_ld = (Graph().parse(data=a.body, format=f) for f, a in answers.items())
    assert len(nt) > 10
    assert set(turtle) == set(nt) == set(json_ld)


def test_an_answer_streamed_is_kept_as_one_answered_whole_is(server):
    """The read is kept at its stream's end, and the next like it is the adapter's: the same."""
    with _long_orders(server):
        streamed = _ask(server, _LONG_READ, accept="text/csv", **_PYTHONS)
        assert ("transfer-encoding", "chunked") in streamed.headers
        kept = _kept(server, _LONG_READ, accept="text/csv")
    assert kept.body == streamed.body


# -- what stays Python's --------------------------------------------------------------------------

_ONE = READS["rows"]


@pytest.mark.parametrize(
    ("query", "how"),
    [
        (_ONE, {"path": "/data/sparql?domains=sales"}),
        (_ONE, {"path": "/data/sparql?default-graph-uri=x"}),
        (_ONE, {"X-Provisa-Stats": "true"}),
        ("\n# @provisa cache=true\n" + _ONE, {}),
        (_ONE, {"accept": "text/turtle"}),
        (_ONE, {"accept": "text/csv;q=1e0"}),
        (_ONE, {"method": "post", "Content-Type": "application/json"}),
        ("CONSTRUCT { ?o o:region ?r } WHERE { ?o o:region ?r }", {}),
        (f"DESCRIBE ?o WHERE {{ ?o a {_ORDERS} }}", {}),
        (f"ASK {{ ?o a {_ORDERS} }}", {"accept": "text/csv, application/sparql-results+xml"}),
        ("SELECT ?x WHERE { ?x <http://nowhere.example/p> ?y }", {}),
        ("SELECT", {}),
    ],
)
def test_what_only_python_answers_is_never_kept(server, plain, query, how):
    pythons = _ask(plain, query, **how)
    answer = _never_kept(server, query, **how)
    # The time split and the cache's age are each answer's own.
    if "X-Provisa-Stats" not in how and "cache=true" not in query:
        assert answer == pythons


def test_an_update_is_never_kept(server):
    _never_kept(
        server,
        "INSERT DATA { <https://data.example/x> <https://data.example/p> 'a' }",
        method="post",
        **{"Content-Type": "application/sparql-update"},
    )


def test_a_form_python_reads_no_query_of_is_answered_as_python_answers_it(server, plain):
    """Starlette reads a form's fields only where python_multipart names its type exactly: past a
    parameter it keeps the type's case, so Python finds no query in this form and refuses it."""
    _stays_kept(server, _ONE, method="form")
    how = {"method": "form", "Content-Type": "Application/X-WWW-Form-Urlencoded; charset=utf-8"}
    pythons = _ask(plain, _ONE, **how)
    assert pythons.status == 400, pythons
    assert _never_kept(server, _ONE, **how) == pythons


def _write_source(boot: WorkerBoot, statement: str) -> None:
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text(statement))
    engine.dispose()


def test_a_write_is_read_by_the_next_request(server):
    query = READS["rows"]
    before = _kept(server, query)
    _write_source(server, "UPDATE public.orders SET region = region || '!' WHERE id = 1")
    try:
        assert _bindings(_ask(server, query)) != _bindings(before)
        assert _ask(server, query) == _ask(server, query, **_PYTHONS)
    finally:
        _write_source(server, "UPDATE public.orders SET region = rtrim(region, '!') WHERE id = 1")


def test_a_change_to_the_glossary_ends_the_kept_reads(server):
    """The vocabulary a read was planned over is built from the glossary, to which no write moves
    the model's epoch (REQ-2403): the adapter reads its version as Python does, and a read it kept
    before the change is Python's until it is kept again."""
    query = READS["rows"]
    _stays_kept(server, query)
    _write(server, "INSERT INTO glossary_terms (name) VALUES ('Kept read probe')")
    try:
        _until(lambda: _never_moved(server, query))
        assert _kept(server, query) == _ask(server, query, **_PYTHONS)
    finally:
        _write(server, "DELETE FROM glossary_terms WHERE name = 'Kept read probe'")


def test_a_read_planned_under_a_changed_glossary_ends_those_kept_before(server):
    """Another query planned under the glossary's new version, before the adapter reads it, ends
    the reads kept under the old one as the adapter's own read of it would."""
    query, other = READS["rows"], READS["a limit"]
    _stays_kept(server, query)
    _write(server, "INSERT INTO glossary_terms (name) VALUES ('Kept read probe 2')")
    try:
        _ask(server, other)
        time.sleep(1.2)  # past the adapter's next read of the version
        assert _never_moved(server, query)
    finally:
        _write(server, "DELETE FROM glossary_terms WHERE name = 'Kept read probe 2'")


def _never_moved(boot: WorkerBoot, query: str) -> bool:
    """The next request of ``query`` is Python's."""
    served = _state(boot)["served"]
    _ask(boot, query)
    return _state(boot)["served"] == served


# -- limits, failures and the deadline ------------------------------------------------------------


def test_an_answer_over_the_role_s_row_limit_is_pythons(server):
    query = f"SELECT ?t WHERE {{ ?t a {_TRIPS} }} ORDER BY ?t"
    _set(server, limits__default_row_limit=2)
    try:
        served = _state(server)["served"]
        for _ in range(4):
            cut = _ask(server, query)
        assert _state(server)["served"] == served
        assert cut == _ask(server, query, **_PYTHONS)
        assert "x-provisa-warnings" in dict(cut.headers)
    finally:
        _set(server, limits__default_row_limit=None)


def test_a_kept_read_that_reaches_the_role_s_row_limit_is_pythons(server):
    """Kept under the limit, the read is handed to Python once its rows reach it: what the limit
    cut is said in the answer, once Python has looked for another row."""
    query = f"SELECT ?t WHERE {{ ?t a {_TRIPS} }} ORDER BY ?t"
    _set(server, limits__default_row_limit=4)
    try:
        assert _kept(server, query) == _ask(server, query, **_PYTHONS)
        _write_source(server, "INSERT INTO public.trips (id) VALUES (40), (41)")
        try:
            served = _state(server)["served"]
            cut = _ask(server, query)
            assert _state(server)["served"] == served
            assert cut == _ask(server, query, **_PYTHONS)
            assert "x-provisa-warnings" in dict(cut.headers)
        finally:
            _write_source(server, "DELETE FROM public.trips WHERE id IN (40, 41)")
    finally:
        _set(server, limits__default_row_limit=None)


def test_the_sources_failure_is_answered_as_python_answers_it(server):
    query = READS["rows"]
    _kept(server, query)
    _write_source(server, "ALTER TABLE public.orders RENAME TO orders_away")
    try:
        failed = _ask(server, query)
        pythons = _ask(server, query, **_PYTHONS)
    finally:
        _write_source(server, "ALTER TABLE public.orders_away RENAME TO orders")
    assert failed.status == 500
    assert failed == pythons
    assert _ask(server, query).status == 200


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    query = READS["rows"]
    _query_log(server, True)
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, query)
        records.settled()
        with _locked(server, "orders") as waiting:
            start = time.monotonic()
            late = _ask(server, query)
            assert 1.5 < time.monotonic() - start < 10
            kept = records.take(1)
            pythons = _ask(server, query, **_PYTHONS)
            _until(lambda: waiting() == 0)
        assert late.status == 504
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(1)]
        assert _ask(server, query).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    query = READS["rows"]
    _kept(server, query)
    target = "/data/sparql?" + urllib.parse.urlencode({"query": _PREFIXES + query})
    with _locked(server, "orders") as waiting:
        with _connect(server) as sock:
            sock.sendall(
                f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n\r\n".encode()
            )
            _until(lambda: waiting() == 1)
        _until(lambda: waiting() == 0)
    assert _ask(server, query).status == 200


# -- callers who sign in --------------------------------------------------------------------------


def test_one_callers_rows_are_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are: each reads their own rows."""
    query = f"SELECT ?k WHERE {{ ?k a {_KINDS} }} ORDER BY ?k"
    callers = {name: _signed_in(secured, name, "owner") for name in ("alice", "bob")}
    seen = {}
    for name in ("alice", "bob", "alice"):
        who = callers[name]
        pythons = _ask(secured, query, role="owner", **who, **_PYTHONS)
        seen.setdefault(name, _bindings(pythons))
        assert _bindings(pythons) == seen[name]
        _stays_kept(secured, query, role="owner", **who)
        assert _ask(secured, query, role="owner", **who) == pythons
    assert seen["alice"] != seen["bob"]


def test_a_caller_whose_graph_session_holds_something_is_python_s(secured):
    """REQ-2176: what a caller made is in what that caller reads; another caller's reads are the
    adapter's all the while; and so are the caller's own again once the session is cleared."""
    query = READS["rows"]
    maker = _signed_in(secured, "sparql-maker", "analyst")
    other = _signed_in(secured, "sparql-bystander", "analyst")
    for who in (maker, other):
        _stays_kept(secured, query, **who)
    before = _bindings(_ask(secured, query, **maker))
    made = cypher._ask(secured, "CREATE (:Mine {id: 1000})", **maker)
    assert made.status == 200, made
    try:
        served = _state(secured)["served"]
        mine = _ask(secured, query, **maker)
        assert mine == _ask(secured, query, **maker, **_PYTHONS)
        assert _state(secured)["served"] == served, "a caller's own session was not read"
        assert _bindings(_ask(secured, query, **other)) == before
        assert _state(secured)["served"] == served + 1
    finally:
        cypher._forget_session(secured, **maker)
    _stays_kept(secured, query, **maker)
    assert _bindings(_ask(secured, query, **maker)) == before


def test_a_caller_without_the_role_or_the_token_is_refused_as_python_refuses(secured):
    query = READS["rows"]
    _stays_kept(secured, query, **_signed_in(secured, "holds", "analyst"))
    lacks = _signed_in(secured, "lacks", "masked")
    refused = _ask(secured, query, **lacks)
    assert refused.status == 403
    assert refused == _ask(secured, query, **lacks, **_PYTHONS)
    nobody = _ask(secured, query)
    assert nobody.status == 401
    assert nobody == _ask(secured, query, **_PYTHONS)


def test_a_revocation_holds_within_five_seconds(secured):
    query = READS["rows"]
    who = _signed_in(secured, "sparql-revoked", "analyst")
    _stays_kept(secured, query, **who)
    _write(secured, "DELETE FROM user_role_assignments WHERE user_id = 'sparql-revoked'")
    saved = time.monotonic()
    while (refused := _ask(secured, query, **who)).status not in (401, 403):
        assert time.monotonic() - saved < 6
    assert refused == _ask(secured, query, **who, **_PYTHONS)


def test_a_roles_rate_limit_counts_both_paths_requests(secured):
    query = f"SELECT ?k WHERE {{ ?k a {_KINDS} }} ORDER BY ?k"
    who = _signed_in(secured, "sparql-counted", "limited")
    _stays_kept(secured, query, role="limited", pause_s=1.0 / _LIMIT + 0.05, **who)
    time.sleep(1.2)  # out of the role's window
    served = _state(secured)["served"]
    for _ in range(_LIMIT):
        assert _ask(secured, query, role="limited", **who).status == 200
    assert _state(secured)["served"] == served + _LIMIT
    refused = _ask(secured, query, role="limited", **who)
    assert refused.status == 429
    assert refused == _ask(secured, query, role="limited", **who, **_PYTHONS)


def test_a_roles_own_time_limit_ends_a_kept_read_as_python_ends_it(secured):
    query = f"SELECT ?k WHERE {{ ?k a {_KINDS} }} ORDER BY ?k"
    who = _signed_in(secured, "sparql-hurried", "brief")
    _stays_kept(secured, query, role="brief", **who)
    with _locked(secured, "kinds") as waiting:
        start = time.monotonic()
        late = _ask(secured, query, role="brief", **who)
        assert 1.0 < time.monotonic() - start < 8
        pythons = _ask(secured, query, role="brief", **who, **_PYTHONS)
        _until(lambda: waiting() == 0)
    assert late.status == 504
    assert late == pythons


# -- spans, metrics and the processor's time ------------------------------------------------------


@pytest.fixture(scope="module")
def traced(postgres):  # noqa: F811
    with _launched(
        postgres, "provisa_kept_sparql_traced", **_MODEL, env={"OTEL_SDK_DISABLED": "false"}
    ) as boot:
        _public(boot)
        yield boot


@pytest.mark.parametrize("method", METHODS)
def test_a_kept_reads_span_and_metrics_are_pythons(traced, method):
    query = READS["rows"]
    agent = {"User-Agent": "kept/1"}
    verb = "GET" if method == "get" else "POST"

    def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        time.sleep(1.5)  # the adapter's are written by the thread that tends it
        with _connect(traced) as sock:
            seen = json.loads(
                _send(sock, "GET", f"/test/signals?path=/data/sparql&method={verb}", b"", {}).body
            )
        span = seen["spans"][0]
        assert span.pop("duration_ms") > 0
        for own in ("ts", "trace_id", "span_id"):
            del span[own]
        assert span["attrs"].pop("net.peer.port") > 0
        return span, seen["counted"][-1:]

    _ask(traced, query, method=method, **agent, **_PYTHONS)
    pythons_span, pythons_counted = signals()
    _kept(traced, query, method=method, **agent)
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


@pytest.mark.parametrize("accept", ["json", "xml", "csv", "tsv"])
def test_the_processors_time_a_kept_read_takes(server, accept, capsys):
    """Requests a second and CPU a request, on one connection, by each path."""
    query, sent = READS["rows"], ACCEPTS[accept]
    _query_log(server, False)
    _stays_kept(server, query, accept=sent)
    target = "/data/sparql?" + urllib.parse.urlencode({"query": _PREFIXES + query})
    worker = psutil.Process(server.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    def measured(sock: Any, count: int, headers: dict[str, str]) -> tuple[float, float]:
        asked = {"X-Provisa-Role": "analyst", "Accept": str(sent), **headers}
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
                f"\n/data/sparql SELECT as {accept}, {path}: "
                f"{cpu:.3f} ms of CPU a request, {rate:.0f} requests a second"
            )
    assert after[0] < before[0] / 5


def _answered_sparql() -> Any:
    """A SPARQL SELECT the Python pipeline answered by one statement."""
    from types import SimpleNamespace

    from provisa.api import http_graphql, http_sparql
    from provisa.core import model_epochs

    asked = http_graphql._Asked("http", "/data/sparql", [], b"")
    observed = http_sparql.ObservedSparql(
        model_epochs.current(),
        model_epochs.sources_current(),
        model_epochs.tables_current(),
        asked,
        secured=False,
        records=[],
    )
    model = object()
    observed.compiled = SimpleNamespace(form="SELECT", empty=False, empty_row=None, admitted=())
    observed.read_over = SimpleNamespace(graph=model, model=model)
    observed.answered(SimpleNamespace(role_id="analyst"), SimpleNamespace(cache_entry=None))
    return observed


@pytest.mark.parametrize("env", ["dev", "staging"])
def test_a_read_of_another_environment_leaves_the_version_production_reads_are_planned_under(
    monkeypatch, env
):
    """Another environment's glossary is its own schema's: a SPARQL read served by it is never
    kept (kept_reads.check_org), and neither names the version the org's kept reads are planned
    under nor ends them (REQ-2404)."""
    import asyncio
    from types import SimpleNamespace

    from provisa.api import http_graphql, http_sparql, kept_reads
    from provisa.api.rest import sparql_router
    from provisa.core import model_epochs
    from provisa.core.request_context import serving

    adapter = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    assert adapter.glossary_holds("acme", "production's")
    monkeypatch.setattr(http_sparql, "serving_for", lambda _begun: adapter)
    # Only the environment refuses it: the deployment is one a read may be kept under.
    monkeypatch.setattr(kept_reads, "check_deployment", lambda _state: None)
    monkeypatch.setattr(sparql_router, "glossary_read", lambda: f"{env}'s")
    kept: list[object] = []

    async def keep_answered(*args: Any, **kwargs: Any) -> None:
        kept.append(args)

    observed = _answered_sparql()
    monkeypatch.setattr(observed, "keep_answered", keep_answered)
    state = SimpleNamespace(roles={"analyst": {}}, admin_db=None)
    before = model_epochs.current()
    with serving("acme", env):
        asyncio.run(observed.keep(SimpleNamespace(headers={}), state, "SELECT * {}", None))
    assert kept == []
    assert model_epochs.current() == before
    assert adapter._glossaries == {"acme": "production's"}
