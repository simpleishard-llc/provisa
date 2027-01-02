# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1c8d1e-6e0b-4a57-9a39-0f1c4b7a2e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/cypher`` read kept for the compiled HTTP adapter is answered as Python
answers it.

Each answer is compared with that of a pipeline that keeps nothing (tests/kept_reads_main.py), for
keeping a read is part of answering it: a server of its own (``plain``), or, where the test changes
the server or its data, a request to the same one that carries a ``baggage`` header."""

from __future__ import annotations

import asyncio
import functools
import json
import threading
import time
import urllib.parse
from typing import Any

import psutil
import pytest
import sqlalchemy as sa

from provisa_client import ProvisaClient

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit import test_http_sql_adapter as sql_adapter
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
from tests.unit.test_http_sql_adapter import _LIMIT, _SETUP, _TABLES, _role, _rule, _table

_LINKS_TABLE = """
CREATE TABLE public.links (
    id integer PRIMARY KEY, trip_id integer, order_id integer, note text, toll numeric(10, 2),
    since date);
INSERT INTO public.links VALUES
    (1, 1, 1, 'first', 1.50, '2024-01-01'), (2, 1, 2, NULL, NULL, NULL),
    (3, 3, 2, 'third', 0.00, '2024-02-03')
"""
_LINKS = _table(
    "links",
    {
        "id": "integer",
        "trip_id": "integer",
        "order_id": "integer",
        "note": "varchar",
        "toll": "numeric(10,2)",
        "since": "date",
    },
)
#: One relationship by a key, and one through a table whose columns are its properties.
_RELATIONSHIPS = [
    {
        "id": "of-order",
        "source_table_id": "trips",
        "target_table_id": "orders",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "OF_ORDER",
        "graphql_alias": "of_order",
    },
    {
        "id": "linked",
        "source_table_id": "trips",
        "target_table_id": "orders",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "one-to-many",
        "alias": "LINKED",
        "graphql_alias": "linked",
        "via_table": "links",
        "via_source_column": "trip_id",
        "via_target_column": "order_id",
        "via_label_source": "fixed",
    },
]
_MODEL: dict[str, Any] = {
    "setup": f"{_SETUP};{_LINKS_TABLE}",
    "tables": (*_TABLES, _LINKS),
    "relationships": _RELATIONSHIPS,
}


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_cypher", **_MODEL) as boot:
        _number(boot)
        yield boot


@pytest.fixture(scope="module")
def plain(postgres):  # noqa: F811
    """The same model and rows, where no Cypher read is kept."""
    with _launched(
        postgres, "provisa_kept_cypher_plain", **_MODEL, env={"KEPT_READS_NO_CYPHER": "1"}
    ) as boot:
        _number(boot)
        yield boot
        assert _state(boot)["served"] == 0


def _number(boot: WorkerBoot) -> None:
    """Have every node and relationship numbered in one order (REQ-394), whatever is asked next."""
    for query in (
        "MATCH (o:Orders) RETURN o ORDER BY o.id",
        "MATCH (t:Trips) RETURN t ORDER BY t.id",
        "MATCH (p:Parcels) RETURN p ORDER BY p.id",
        # One by one: JSON carries not every value of theirs, and ids alone are numbered in no order.
        *(f"MATCH (k:Kinds) WHERE k.id = {key} RETURN id(k)" for key in (1, 2, 3)),
        "MATCH (t:Trips)-[r:OF_ORDER]->(o:Orders) RETURN r ORDER BY t.id",
        "MATCH (t:Trips)-[r:LINKED]->(o:Orders) RETURN r ORDER BY r.id",
    ):
        answer = _ask(boot, query, **_PYTHONS)
        assert answer.status == 200, answer


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


@pytest.fixture(scope="module")
def secured(postgres):  # noqa: F811
    """Callers sign in, and a role's rows are the caller's own."""
    with _launched(
        postgres,
        "provisa_kept_cypher_secured",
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


def _sent(query: str, params: dict[str, Any] | None, more: dict[str, Any]) -> bytes:
    body: dict[str, Any] = {"query": query, **more}
    if params is not None:
        body["variables"] = params
    return json.dumps(body).encode()


def _ask(
    boot: WorkerBoot,
    query: str,
    params: dict[str, Any] | None = None,
    *,
    role: str = "analyst",
    body: dict[str, Any] | None = None,
    path: str = "/data/cypher",
    **headers: str,
) -> Answer:
    sent = {"X-Provisa-Role": role, **headers}
    with _connect(boot) as sock:
        return _send(sock, "POST", path, _sent(query, params, body or {}), sent)


_kept = functools.partial(sql_adapter._kept, ask=_ask)
_stays_kept = functools.partial(sql_adapter._stays_kept, ask=_ask)
_never_kept = functools.partial(sql_adapter._never_kept, ask=_ask)


def _rows(answer: Answer) -> list[dict[str, Any]]:
    assert answer.status == 200, answer
    return json.loads(answer.body)["rows"]


def _ended(boot: WorkerBoot) -> str:
    """The server's state, and what last ended the kept reads."""
    with _connect(boot) as sock:
        moves = json.loads(_send(sock, "GET", "/test/moves", b"", {}).body)
    at, by = moves[-1]
    return f"{json.dumps(_state(boot))}, moved {time.time() - at:.2f} s ago:\n{by}"


READS: dict[str, tuple[str, dict[str, Any] | None]] = {
    "rows": ("MATCH (o:Orders) RETURN o.id AS id, o.region AS region ORDER BY o.id", None),
    "names of its own": ("MATCH (o:Orders) RETURN o.id, o.region ORDER BY o.id", None),
    "every kind of value": (
        "MATCH (t:Trips) RETURN t.id, t.meter, t.pickedUp, t.droppedOff, t.day, t.fare, "
        "t.distance, t.shared, t.zone ORDER BY t.id",
        None,
    ),
    "other kinds of value": (
        "MATCH (p:Parcels) RETURN p.id, p.code, p.due, p.weight, p.worth ORDER BY p.id",
        None,
    ),
    "small numbers and lists": (
        "MATCH (k:Kinds) WHERE k.id <> 3 RETURN k.id, k.small, k.ratio, k.whole, k.tags, "
        "k.counts, k.code ORDER BY k.id",
        None,
    ),
    "no row": ("MATCH (o:Orders) WHERE o.id = 99 RETURN o.id AS id, o", None),
    "a bound number": ("MATCH (o:Orders) WHERE o.id = $id RETURN o.region AS region", {"id": 1}),
    "bound text": (
        "MATCH (t:Trips) WHERE t.zone <> $zone RETURN t.id, t.zone ORDER BY t.id",
        {"zone": ""},
    ),
    "a bound limit": ("MATCH (o:Orders) RETURN o.id ORDER BY o.id LIMIT $n", {"n": 1}),
    "a value written in it": ("MATCH (o:Orders) WHERE o.id = 1 RETURN o.region", None),
    "no parameters in a map": ("MATCH (o:Orders) RETURN o.id ORDER BY o.id", {}),
    "an aggregate": ("MATCH (t:Trips) RETURN count(*) AS n, sum(t.meter) AS total", None),
    "a node": ("MATCH (o:Orders) RETURN o ORDER BY o.id", None),
    "a node of every kind of value": ("MATCH (t:Trips) RETURN t ORDER BY t.id", None),
    "a node of other kinds of value": ("MATCH (p:Parcels) RETURN p ORDER BY p.id", None),
    "a node and its values": (
        "MATCH (t:Trips) WHERE t.id = $id RETURN t, t.fare AS fare",
        {"id": 1},
    ),
    "a relationship and its ends": (
        "MATCH (t:Trips)-[r:OF_ORDER]->(o:Orders) RETURN t, r, o ORDER BY t.id",
        None,
    ),
    "a relationship with properties": (
        "MATCH (t:Trips)-[r:LINKED]->(o:Orders) RETURN r ORDER BY r.note, r.id",
        None,
    ),
    "a relationship of any type": (
        "MATCH (t:Trips)-[r]->(o) RETURN r",
        None,
    ),
    # REQ-2168: one column a node in one branch and a relationship in another.
    "a node or a relationship": (
        "MATCH (n:Orders) RETURN n ORDER BY n.id UNION ALL "
        "MATCH (t:Trips)-[n:LINKED]->(o:Orders) RETURN n ORDER BY n.id",
        None,
    ),
    "a path": ("MATCH p = (t:Trips)-[:OF_ORDER]->(o:Orders) RETURN p ORDER BY t.id", None),
    "a path with properties": (
        "MATCH p = (t:Trips)-[r:LINKED]->(o:Orders) RETURN p ORDER BY r.id",
        None,
    ),
    "a list of nodes": ("MATCH (t:Trips) RETURN collect(t) AS held, count(*) AS n", None),
    "a list of values": ("MATCH (o:Orders) RETURN collect(o.id) AS ids, count(*) AS n", None),
    "names in capitals": (
        "MATCH (t:Trips)-[r:OF_ORDER]->(o:Orders) RETURN o AS Held, r AS REL, id(o) AS Number "
        "ORDER BY o.id",
        None,
    ),
    "a list of moments": ("MATCH (t:Trips) RETURN collect(t.pickedUp) AS at, count(*) AS n", None),
    "a list of days": ("MATCH (t:Trips) RETURN collect(t.day) AS days, count(*) AS n", None),
    "a list of fractions": (
        "MATCH (t:Trips) RETURN collect(t.meter / 2.0) AS h, count(*) AS n",
        None,
    ),
    "properties": ("MATCH (t:Trips) RETURN properties(t) AS held ORDER BY t.id", None),
    "properties of a relationship": (
        "MATCH (t:Trips)-[r:LINKED]->(o:Orders) RETURN properties(r) AS held, type(r) AS of "
        "ORDER BY r.id",
        None,
    ),
    "labels and keys": ("MATCH (o:Orders) RETURN labels(o) AS l, keys(o) AS k ORDER BY o.id", None),
    "a property it has none of": ("MATCH (o:Orders) RETURN o.nothing", None),
    "nothing matched": (
        "MATCH (t:Trips) OPTIONAL MATCH (t)-[r:OF_ORDER]->(o:Orders) "
        "RETURN t.id, r, o ORDER BY t.id",
        None,
    ),
    "the numbers of nodes": ("MATCH (t:Trips) RETURN id(t) AS number ORDER BY t.id", None),
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(
    server, plain, records, name, logged, role
):
    query, params = READS[name]
    _query_log(server, logged)
    pythons = _ask(plain, query, params, role=role)
    assert pythons.status == 200, pythons
    _kept(server, query, params, role=role)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, query, params, role=role) == pythons
    assert _state(server)["served"] == served + 1, _ended(server)
    if logged:
        kept = records.take(1)
        _ask(server, query, params, role=role, **_PYTHONS)  # a record names this server's tables
        assert kept == records.take(1)
    else:
        assert records.rest() == []


#: Texts that differ in one value alone, which is lifted out of them (REQ-1877), each with the trips
#: it is answered with.
WRITTEN: dict[str, tuple[str, list[tuple[str, list[int]]]]] = {
    "a decimal": (
        "MATCH (t:Trips) WHERE t.fare < {} RETURN t.id AS id ORDER BY t.id",
        [("18.5", [1, 3]), ("3.25", [3]), ("17.7", [3])],
    ),
    "a whole number of a decimal column": (
        "MATCH (t:Trips) WHERE t.fare < {} RETURN t.id AS id ORDER BY t.id",
        [("18", [1, 3]), ("3", [3]), ("17", [3])],
    ),
    "a decimal it equals": (
        "MATCH (t:Trips) WHERE t.fare = {} RETURN t.id AS id",
        [("17.7", [1]), ("17.8", []), ("17.70", [1])],
    ),
    "a date": (
        "MATCH (t:Trips) WHERE t.day > '{}' RETURN t.id AS id ORDER BY t.id",
        [("2000-01-01", [1]), ("1999-01-01", [1, 3]), ("2024-01-01", [])],
    ),
    "a date it equals": (
        "MATCH (t:Trips) WHERE t.day = '{}' RETURN t.id AS id",
        [("2024-01-01", [1]), ("1999-12-31", [3]), ("2024-01-02", [])],
    ),
}


@pytest.mark.parametrize("name", WRITTEN)
def test_texts_that_differ_in_one_value_are_each_answered_with_their_own_rows(
    server, plain, records, name
):
    query, written = WRITTEN[name]
    texts = [(query.format(value), ids) for value, ids in written]
    _query_log(server, True)
    for text, ids in texts * 3:
        answer = _ask(server, text)
        assert [row["id"] for row in _rows(answer)] == ids, text
        assert answer == _ask(plain, text), text
    # The adapter binds no date: a text whose date is lifted stays Python's, and one planned on its
    # own text, as a shape's first is, has none to bind.
    every_one_kept = "date" not in name
    if every_one_kept:
        for text, _ids in texts:
            _kept(server, text)
    records.settled()
    served = _state(server)["served"]
    for text, _ids in texts:
        assert _ask(server, text) == _ask(plain, text), text
    if every_one_kept:
        assert _state(server)["served"] == served + len(texts), _ended(server)
    kept = records.take(len(texts))
    for text, _ids in texts:
        _ask(server, text, **_PYTHONS)
    assert kept == records.take(len(texts))


def test_a_parameter_beside_a_value_the_text_writes_is_bound_anew(server, plain):
    """The value the text writes is in the read's key; the client's is each request's own."""
    query = "MATCH (t:Trips) WHERE t.fare < {} AND t.id >= $id RETURN t.id AS id ORDER BY t.id"
    for value in ("18.5", "19.5", "20.5"):
        text = query.format(value)
        _kept(server, text, {"id": 1})
        for id_, ids in ((1, [1, 3]), (2, [3]), (4, [])):
            served = _state(server)["served"]
            answer = _ask(server, text, {"id": id_})
            assert _state(server)["served"] == served + 1, (text, id_)
            assert [row["id"] for row in _rows(answer)] == ids
            assert answer == _ask(plain, text, {"id": id_})


def test_a_page_of_another_origin_reads_the_answer(server, plain):
    query, _ = READS["a node"]
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    pythons = _ask(plain, query, **origin)
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _kept(server, query, **origin) == pythons


def test_a_masked_role_and_a_ruled_one_read_their_own(server):
    query = "MATCH (o:Orders) RETURN o ORDER BY o.id"
    whole = [row["o"]["properties"] for row in _rows(_kept(server, query))]
    assert len(whole) > 1 and "***" not in {held["region"] for held in whole}
    part = [row["o"]["properties"] for row in _rows(_kept(server, query, role="masked"))]
    assert part == [{"id": 1, "region": "***", "_id": 1}]
    trips = _rows(_kept(server, "MATCH (t:Trips) RETURN t ORDER BY t.id", role="masked"))
    assert [row["t"]["properties"]["id"] for row in trips] == [1, 2]
    assert not any("distance" in row["t"]["properties"] for row in trips)


@pytest.mark.parametrize(
    ("query", "values"),
    [
        (
            "MATCH (o:Orders) WHERE o.id = $v RETURN o.id, o.region",
            [1, 2, 99, -2147483648],
        ),
        ("MATCH (t:Trips) WHERE t.zone = $v RETURN t.id", ["", "it's", "é\U0001f600"]),
        ("MATCH (t:Trips) WHERE t.fare > $v RETURN t.id ORDER BY t.id", [0, 18]),
        ("MATCH (t:Trips {id: $v}) RETURN t.id, t.zone", [1, 3]),
        ("MATCH (t:Trips {id: $v}) RETURN t", [1, 3]),
        ("MATCH (t:Trips {id: $v})-[r:OF_ORDER]->(o:Orders) RETURN t, r, o", [1, 2]),
    ],
)
def test_a_parameters_other_values_are_answered_from_the_same_read(server, plain, query, values):
    # Every node of it has its number: an answer that gives a node its first is Python's.
    for value in values:
        _kept(server, query, {"v": value})
    kept = _state(server)["kept"]
    for value in values:
        served = _state(server)["served"]
        answer = _ask(server, query, {"v": value})
        assert _state(server)["served"] == served + 1, value
        assert answer.status == 200
        assert answer == _ask(plain, query, {"v": value})
    assert _state(server)["kept"] == kept


_BY_ID = "MATCH (o:Orders) WHERE o.id = $id RETURN o.id AS id"


@pytest.mark.parametrize("path", ["/data/cypher", "/data/query"])
def test_a_querys_parameters_are_its_variables_on_every_route(server, path):  # REQ-352
    for value in (1, 2):
        answer = _ask(server, _BY_ID, {"id": value}, path=path)
        assert (answer.status, json.loads(answer.body)["rows"]) == (200, [{"id": value}]), answer
    # None sent is none given, as with GraphQL's and a Flight ticket's.
    answer = _ask(server, _ONE, path=path, body={"variables": None})
    assert answer.status == 200, answer


@pytest.mark.parametrize("path", ["/data/cypher", "/data/query"])
@pytest.mark.parametrize(
    "sent", [{"params": {}}, {"params": {"id": 1}}, {"params": {"id": 2}, "variables": {"id": 1}}]
)
def test_a_request_that_sends_params_is_refused_by_name(server, path, sent):  # REQ-352
    """Of a read already kept too: the compiled adapter hands it to Python, which refuses it."""
    _kept(server, _BY_ID, {"id": 1})
    answer = _ask(server, _BY_ID, path=path, body=sent)
    said = json.loads(answer.body)
    assert (answer.status, said["code"]) == (400, "cypher.refused"), answer
    assert "'params'" in said["detail"] and "'variables'" in said["detail"], said


def test_the_python_client_passes_a_querys_parameters_over_http(server):  # issue 464
    client = ProvisaClient(f"http://127.0.0.1:{server.ports['http']}", role="analyst")
    assert client.query(_BY_ID, {"id": 2})["rows"] == [{"id": 2}]
    assert client.query_df(_BY_ID, {"id": 2}).to_dict("records") == [{"id": 2}]
    assert asyncio.run(client.aquery(_BY_ID, {"id": 2}))["rows"] == [{"id": 2}]


@pytest.mark.parametrize(
    ("query", "first", "other"),
    [
        ("MATCH (o:Orders) RETURN o.id ORDER BY o.id LIMIT $v", 1, 2),
        ("MATCH (t:Trips) WHERE t.zone = $v RETURN t.id", "a", None),
        ("MATCH (t:Trips) WHERE t.fare > $v RETURN t.id ORDER BY t.id", 1, 1.5),
        ("MATCH (t:Trips) WHERE t.id = $v + 1 RETURN t.id", 1, 2),
        ("MATCH (t:Trips) RETURN t.id, $v AS given ORDER BY t.id", "a", "b"),
        ("MATCH (t:Trips) WHERE t.id IN $v RETURN t.id ORDER BY t.id", [1], [1, 2]),
    ],
)
def test_a_value_that_decides_or_is_of_another_type_is_another_read(
    server, plain, query, first, other
):
    _ask(server, query, {"v": first})
    _ask(server, query, {"v": first})
    served = _state(server)["served"]
    answer = _ask(server, query, {"v": other})
    assert _state(server)["served"] == served
    assert answer == _ask(plain, query, {"v": other})
    if " IN $v " in query:
        # REQ-2168: the list the client gives is answered, not refused by both alike.
        assert [row["t.id"] for row in _rows(answer)] == other


def test_a_node_met_for_the_first_time_is_numbered_by_python(server):
    """A kept read answers a node by the number it has; one that has none is given it by Python,
    and the read is answered by the adapter from then on (REQ-394)."""
    query = "MATCH (o:Orders) WHERE o.id >= $id RETURN o ORDER BY o.id"
    _kept(server, query, {"id": 1})
    _write_source(server, "INSERT INTO public.orders VALUES (70, 'new')")
    try:
        served = _state(server)["served"]
        first = _ask(server, query, {"id": 70})
        assert _state(server)["served"] == served
        number = _rows(first)[0]["o"]["id"]
        assert type(number) is int
        assert first == _ask(server, query, {"id": 70}, **_PYTHONS)
        assert _kept(server, query, {"id": 70}) == first
    finally:
        _write_source(server, "DELETE FROM public.orders WHERE id = 70")


def _write_source(boot: WorkerBoot, statement: str) -> None:
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text(statement))
    engine.dispose()


def test_the_record_holds_the_statement_as_it_was_sent(server, records):
    """The text of a request answered by the adapter is the client's, its values not in it."""
    query = "MATCH (o:Orders) WHERE o.id = $id RETURN o.id"
    _query_log(server, True)
    _kept(server, query, {"id": 1})
    records.settled()
    _ask(server, query, {"id": 2})
    _ask(server, query, {"id": 2}, **_PYTHONS)
    kept, pythons = records.take(2)
    assert kept == pythons


def test_a_kept_reads_bytes_are_metered_as_pythons_are(server):
    query, _ = READS["a path with properties"]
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


# -- what stays Python's --------------------------------------------------------------------------

_ONE = "MATCH (o:Orders) RETURN o.id ORDER BY o.id"


@pytest.mark.parametrize(
    ("query", "params", "how"),
    [
        (_ONE, None, {"body": {"results": "each"}}),
        (_ONE, None, {"path": "/data/cypher?domains=sales"}),
        (_ONE, None, {"path": "/data/cypher?query_id=a"}),
        (_ONE, None, {"X-Provisa-Stats": "true"}),
        ("MATCH (o:Orders) WHERE o.id = $id RETURN o.id", None, {}),
        ("MATCH (o:Nowhere) RETURN o", None, {}),
        ("MATCH", None, {}),
        ("CALL db.labels()", None, {}),
        ("MATCH (o:Orders) RETURN o.id / 0.0 AS x", None, {}),
        ("MATCH (k:Kinds) RETURN k", None, {}),
        ("MATCH (t:Trips) RETURN duration({days: t.id}) AS d", None, {}),
        ("MATCH (t:Trips) RETURN {id: t.id, zone: t.zone} AS m ORDER BY t.id", None, {}),
        ("MATCH (t:Trips) RETURN [t.id, t.zone] AS l ORDER BY t.id", None, {}),
        ("MATCH (t:Trips) RETURN collect(t.fare) AS fares", None, {}),
        ("MATCH (k:Kinds) WHERE k.id = 1 RETURN k.held", None, {}),
    ],
)
def test_what_only_python_answers_is_never_kept(server, plain, query, params, how):
    pythons = _ask(plain, query, params, **how)
    answer = _never_kept(server, query, params, **how)
    if "X-Provisa-Stats" not in how:
        assert answer == pythons


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (k:Kinds) WHERE k.id = $id RETURN k",
        "MATCH (k:Kinds) WHERE k.id = $id RETURN k.fare AS fare",
        "MATCH (k:Kinds) WHERE k.id = $id RETURN k.ratio AS ratio",
        "MATCH (k:Kinds) WHERE k.id = $id RETURN k.seen AS seen",
    ],
)
def test_a_value_only_python_writes_is_python_s_whatever_was_kept(server, plain, query):
    """A number JSON has none of, an infinite time and one before Christ, in a read whose other
    rows the adapter writes."""
    for id_ in (1, 2, 3):
        _ask(server, query, {"id": id_})
    for id_ in (1, 2, 3):
        assert _ask(server, query, {"id": id_}) == _ask(plain, query, {"id": id_})


def _forget_session(boot: WorkerBoot, **headers: str) -> None:
    with _connect(boot) as sock:
        sent = {"X-Provisa-Role": "analyst", **headers}
        assert _send(sock, "DELETE", "/data/cypher/session", b"", sent).status == 200


def test_a_statement_that_writes_is_never_kept(server):
    try:
        _never_kept(server, "CREATE (:Note {text: 'a'}) RETURN 1 AS made")
    finally:
        _forget_session(server)  # what it made is in every later read of this caller


def test_a_write_is_pythons_and_the_next_read_sees_it(server):
    query = "MATCH (o:Orders) WHERE o.id = 1 RETURN o"
    before = _kept(server, query)
    _write_source(server, "UPDATE public.orders SET region = region || '!' WHERE id = 1")
    try:
        assert _rows(_ask(server, query)) != _rows(before)
        assert _ask(server, query) == _ask(server, query, **_PYTHONS)
    finally:
        _write_source(server, "UPDATE public.orders SET region = rtrim(region, '!') WHERE id = 1")


# -- limits, failures, the deadline and the client that leaves ------------------------------------


def test_an_answer_over_the_role_s_row_limit_is_pythons(server):
    """What the limit cut is said in the answer, once Python has looked for another row."""
    query = "MATCH (t:Trips) WHERE t.id > $id RETURN t.id ORDER BY t.id"
    _set(server, limits__default_row_limit=2)
    try:
        assert _kept(server, query, {"id": 2}) == _ask(server, query, {"id": 2}, **_PYTHONS)
        served = _state(server)["served"]
        cut = _ask(server, query, {"id": 0})
        assert _state(server)["served"] == served
        assert cut == _ask(server, query, {"id": 0}, **_PYTHONS)
        assert "x-provisa-warnings" in dict(cut.headers)
    finally:
        _set(server, limits__default_row_limit=None)


def test_an_answer_with_a_list_of_the_role_s_limit_is_pythons(server):
    """A list of exactly as many entries may have been cut, which the answer says (REQ-005)."""
    query = "MATCH (t:Trips) WHERE t.id > $id RETURN collect(t.id) AS ids, count(*) AS n"
    _set(server, limits__default_row_limit=2)
    try:
        assert _kept(server, query, {"id": 2}) == _ask(server, query, {"id": 2}, **_PYTHONS)
        served = _state(server)["served"]
        cut = _ask(server, query, {"id": 1})
        assert _state(server)["served"] == served
        assert cut == _ask(server, query, {"id": 1}, **_PYTHONS)
        assert "x-provisa-warnings" in dict(cut.headers)
    finally:
        _set(server, limits__default_row_limit=None)


def test_the_sources_failure_is_answered_as_python_answers_it(server):
    query = "MATCH (o:Orders) WHERE o.id < $id RETURN o.id"
    _kept(server, query, {"id": 2})
    _write_source(server, "ALTER TABLE public.orders RENAME TO orders_away")
    try:
        failed = _ask(server, query, {"id": 3})
        pythons = _ask(server, query, {"id": 3}, **_PYTHONS)
    finally:
        _write_source(server, "ALTER TABLE public.orders_away RENAME TO orders")
    assert failed.status == 500
    assert failed == pythons
    assert _ask(server, query, {"id": 3}).status == 200


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    query, _ = READS["a node"]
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
        assert json.loads(late.body)["params"]["transport"] == "cypher_http"
        assert late == pythons
        assert [r["status_code"] for r in kept] == [r["status_code"] for r in records.take(1)]
        assert _ask(server, query).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    query, _ = READS["a node"]
    _kept(server, query)
    with _locked(server, "orders") as waiting:
        body = _sent(query, None, {})
        with _connect(server) as sock:
            sock.sendall(
                b"POST /data/cypher HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            _until(lambda: waiting() == 1)
        _until(lambda: waiting() == 0)
    assert _ask(server, query).status == 200


# -- callers who sign in, and their graph sessions ------------------------------------------------


def test_one_callers_rows_are_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are: each reads their own rows."""
    query = "MATCH (k:Kinds) RETURN k.id AS id ORDER BY k.id"
    callers = {name: _signed_in(secured, name, "owner") for name in ("alice", "bob")}
    for name, ids in (("alice", [1, 3]), ("bob", [2]), ("alice", [1, 3])):
        who = callers[name]
        pythons = _ask(secured, query, role="owner", **who, **_PYTHONS)
        assert [row["id"] for row in _rows(pythons)] == ids
        _stays_kept(secured, query, role="owner", **who)
        assert _ask(secured, query, role="owner", **who) == pythons


def test_a_caller_whose_graph_session_holds_something_is_python_s(secured):
    """REQ-2176: what a caller made is in what that caller reads, from the statement after it on;
    another caller's reads are the adapter's all the while; and so are the caller's own again
    once the session is cleared."""
    query = "MATCH (n:Orders) RETURN n.id AS id ORDER BY n.id"
    maker = _signed_in(secured, "maker", "analyst")
    other = _signed_in(secured, "bystander", "analyst")
    for who in (maker, other):
        _stays_kept(secured, query, **who)
    before = _rows(_ask(secured, query, **maker))

    made = _ask(secured, "MATCH (o:Orders {id: 1}) SET o:Mine RETURN o.id", **maker)
    if made.status != 200:
        made = _ask(secured, "CREATE (:Mine {id: 1000})", **maker)
    assert made.status == 200, made
    served = _state(secured)["served"]
    for asked in (query, "MATCH (n:Mine) RETURN n.id AS id"):
        mine = _ask(secured, asked, **maker)
        assert _rows(mine)
        assert mine == _ask(secured, asked, **maker, **_PYTHONS)
    assert _state(secured)["served"] == served, "a caller's own session was not read"
    assert _rows(_ask(secured, query, **other)) == before
    assert _state(secured)["served"] == served + 1, (
        f"another caller's read was not the adapter's: {_ended(secured)}"
    )

    _forget_session(secured, **maker)
    _stays_kept(secured, query, **maker)
    assert _rows(_ask(secured, query, **maker)) == before


def test_a_session_written_by_another_worker_is_read_by_the_next_statement(secured):
    """Every write of a session is told to each worker (graph_session_cache): a row written
    elsewhere ends what this worker held of it."""
    query = "MATCH (n:Orders) RETURN n.id AS id ORDER BY n.id"
    who = _signed_in(secured, "elsewhere", "analyst")
    _stays_kept(secured, query, **who)
    engine = sa.create_engine(secured.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        schema = conn.execute(
            sa.text(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = 'graph_sessions' AND table_schema LIKE 'org%' LIMIT 1"
            )
        ).scalar_one()
        told = json.dumps({"s": schema, "u": "elsewhere", "g": None})
        conn.execute(sa.text("SELECT pg_notify('provisa_graph_session', :told)"), {"told": told})
    engine.dispose()
    time.sleep(0.5)
    served = _state(secured)["served"]
    pythons = _ask(secured, query, **who)
    assert _state(secured)["served"] == served
    assert _kept(secured, query, **who) == pythons


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
def test_a_signed_in_callers_kept_read_is_answered_and_recorded_as_python_does(secured, logged):
    query, _ = READS["a relationship and its ends"]
    _query_log(secured, logged)
    who = _signed_in(secured, f"cypher-reader-{logged}", "analyst")
    pythons = _ask(secured, query, **who, **_PYTHONS)
    assert pythons.status == 200, pythons
    _stays_kept(secured, query, **who)
    records = Records(secured)
    served = _state(secured)["served"]
    assert _ask(secured, query, **who) == pythons
    assert _state(secured)["served"] == served + 1
    if logged:
        kept = records.take(1)
        assert {row["user_id"] for row in kept} == {f"cypher-reader-{logged}"}
        _ask(secured, query, **who, **_PYTHONS)
        assert kept == records.take(1)
    else:
        assert records.rest() == []


def test_a_caller_without_the_role_or_the_token_is_refused_as_python_refuses(secured):
    query, _ = READS["rows"]
    _stays_kept(secured, query, **_signed_in(secured, "holds", "analyst"))
    lacks = _signed_in(secured, "lacks", "masked")
    refused = _ask(secured, query, **lacks)
    assert refused.status == 403
    assert refused == _ask(secured, query, **lacks, **_PYTHONS)
    nobody = _ask(secured, query)
    assert nobody.status == 401
    assert nobody == _ask(secured, query, **_PYTHONS)


def test_a_revocation_holds_within_five_seconds(secured):
    query, _ = READS["a node"]
    who = _signed_in(secured, "cypher-revoked", "analyst")
    _stays_kept(secured, query, **who)
    _write(secured, "DELETE FROM user_role_assignments WHERE user_id = 'cypher-revoked'")
    saved = time.monotonic()
    while (refused := _ask(secured, query, **who)).status not in (401, 403):
        assert time.monotonic() - saved < 6
    assert refused == _ask(secured, query, **who, **_PYTHONS)


def test_a_roles_rate_limit_counts_both_paths_requests(secured):
    query = "MATCH (k:Kinds) RETURN k.id ORDER BY k.id"
    who = _signed_in(secured, "counted", "limited")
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
    query = "MATCH (k:Kinds) RETURN k.id ORDER BY k.id"
    who = _signed_in(secured, "hurried", "brief")
    _stays_kept(secured, query, role="brief", **who)
    with _locked(secured, "kinds") as waiting:
        start = time.monotonic()
        late = _ask(secured, query, role="brief", **who)
        assert 1.0 < time.monotonic() - start < 8
        pythons = _ask(secured, query, role="brief", **who, **_PYTHONS)
        _until(lambda: waiting() == 0)
    assert late.status == 504
    assert late == pythons


# -- spans, metrics, the processor's time and the GIL ---------------------------------------------


@pytest.fixture(scope="module")
def traced(postgres):  # noqa: F811
    with _launched(
        postgres, "provisa_kept_cypher_traced", env={"OTEL_SDK_DISABLED": "false"}
    ) as boot:
        yield boot


def test_a_kept_reads_span_and_metrics_are_pythons(traced):
    query, _ = READS["a node"]
    agent = {"User-Agent": "kept/1"}

    def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        time.sleep(1.5)  # the adapter's are written by the thread that tends it
        with _connect(traced) as sock:
            path = "/test/signals?path=/data/cypher"
            seen = json.loads(_send(sock, "GET", path, b"", {}).body)
        span = seen["spans"][0]
        assert span.pop("duration_ms") > 0
        for own in ("ts", "trace_id", "span_id"):
            del span[own]
        assert span["attrs"].pop("net.peer.port") > 0
        return span, seen["counted"][-1:]

    _ask(traced, query, **agent, **_PYTHONS)
    pythons_span, pythons_counted = signals()
    _kept(traced, query, **agent)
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


def test_a_kept_read_is_answered_while_python_holds_the_gil(server, tmp_path):
    query, _ = READS["a path with properties"]
    _stays_kept(server, query)
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    expected = _ask(server, query)
    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    answers = [_ask(server, query) for _ in range(20)]
    assert not ended, "the GIL was let go before the requests were answered"
    assert answers == [expected] * 20
    holder.join()


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("returned", ["o.id, o.region", "o"], ids=["a row", "a node"])
def test_the_processors_time_a_kept_read_takes(server, returned, logged, capsys):
    """Requests a second and CPU a request, on one connection, by each path."""
    query, params = f"MATCH (o:Orders) WHERE o.id = $id RETURN {returned}", {"id": 1}
    _query_log(server, logged)
    _stays_kept(server, query, params)
    body = _sent(query, params, {})
    worker = psutil.Process(server.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    def measured(sock: Any, count: int, headers: dict[str, str]) -> tuple[float, float]:
        sent = {"X-Provisa-Role": "analyst", **headers}
        _send(sock, "POST", "/data/cypher", body, sent)
        before, start = spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/cypher", body, sent)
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
                f"\n/data/cypher {returned}, query log {'on' if logged else 'off'}, {path}: "
                f"{cpu:.3f} ms of CPU a request, {rate:.0f} requests a second"
            )
    assert after[0] < 1.0
