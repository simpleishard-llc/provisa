# Copyright (c) 2026 Kenneth Stott
# Canary: aa730601-0e37-4af1-ae56-6106bf71d8eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A decimal in JSON is the form ``responses.exact_decimals`` gives it (REQ-2171, JSON FORM
SETTINGS): off, which is the default, the JSON number of PostgreSQL's digits; on, the string of
them.

A launch of its own over a PostgreSQL source read directly. Each test turns the setting through the
settings store and reads the bytes of the answer, so a number is seen as it was written. The same on
DuckDB, ClickHouse and Trino: tests/unit/test_nested_values_read_as_top_level.py and
tests/integration/test_nested_values_on_trino.py."""

# Requirements: REQ-2171

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _ask,
    _connect,
    _kept,
    _launched,
    _send,
    _set,
    _state,
    _TRIPS_TABLE,
    postgres,  # noqa: F401 -- a fixture
)

_KEY = "responses.exact_decimals"
#: An array of decimals beside the fares, each trip's its own fare twice.
_TOLLS = {
    "name": "tolls",
    "data_type": "json",
    "native_type": "numeric(10,2)[]",
    "array_depth": 1,
    "element_type": "numeric(10,2)",
}
_WITH_TOLLS = (
    _TRIPS_TABLE + "; ALTER TABLE public.trips ADD COLUMN tolls numeric(10,2)[];"
    "UPDATE public.trips SET tolls = ARRAY[fare, NULL, fare]"
)
#: The fares of trips 1 and 3 as PostgreSQL writes them (2 holds none).
_FARES = (b"17.70", b"-0.50")


#: The aggregates that are numbers whatever the setting: an average and the like (REQ-1961).
_COMPUTED = re.compile("avg|stddev|variance", re.IGNORECASE)


def _related(name: str, many: bool) -> dict[str, Any]:
    """A trip related to itself by its id: each row nests the one beside it at the top level."""
    return {
        "id": f"trips-{name}",
        "source_table_id": "trips",
        "source_column": "id",
        "target_table_id": "trips",
        "target_column": "id",
        "cardinality": "one-to-many" if many else "many-to-one",
        "graphql_alias": name,
    }


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(
        postgres,
        "provisa_exact_decimals",
        relationships=[_related("same", False), _related("legs", True)],
        env={"PROVISA_ENGINE": "duckdb"},
        setup=_WITH_TOLLS,
        columns=(_TOLLS,),
    ) as boot:
        yield boot


def _call(boot: WorkerBoot, method: str, path: str, body: Any = None, role: str = "org_admin"):
    with _connect(boot) as sock:
        sent = b"" if body is None else json.dumps(body).encode()
        return _send(sock, method, path, sent, {"X-Provisa-Role": role})


def _turn(boot: WorkerBoot, on: bool | None) -> None:
    """Store the setting as the settings page does (no one is signed in on this launch)."""
    _set(boot, responses__exact_decimals=on)


def _written(body: bytes) -> set[bytes]:
    """How ``body`` writes each fare: the JSON text of every one in it."""
    return {m for m in re.findall(rb'"?-?(?:17\.70?|0\.50?)"?(?=[,}\]\s])', body)}


def _forms(exact: bool) -> set[bytes]:
    return {b'"%s"' % f if exact else f for f in _FARES}


_GRAPHQL = {
    "top level": "{ trips(order_by: {id: asc}) { id fare } }",
    "nested": "{ trips(order_by: {id: asc}) { id same { fare } legs { fare } } }",
    "both": "{ trips(order_by: {id: asc}) { id fare same { fare } legs { fare same { fare } } } }",
    "nodes": "{ trips_aggregate { nodes { fare legs { fare } } } }",
    "extremes": "{ trips_aggregate { aggregate { min { fare } max { fare } } } }",
}


@pytest.mark.parametrize("exact", [False, True], ids=["numbers", "exact decimals"])
def test_every_json_surface_writes_the_form_the_setting_gives(server, exact):
    _turn(server, exact)
    read = {name: _ask(server, query) for name, query in _GRAPHQL.items()}
    sql = {"sql": "SELECT id, fare FROM sales.trips ORDER BY id", "role": "org_admin"}
    read["sql"] = _call(server, "POST", "/data/sql", sql)
    matched = "MATCH (t:Trips) RETURN t.id AS id, t.fare AS fare ORDER BY id"
    read["cypher"] = _call(server, "POST", "/data/cypher", {"query": matched})
    read["rest"] = _call(server, "GET", "/data/rest/sales/trips")
    read["jsonapi"] = _call(server, "GET", "/data/jsonapi/sales/trips")
    assert {n: a.status for n, a in read.items()} == dict.fromkeys(read, 200), read
    assert {n: _written(a.body) for n, a in read.items()} == dict.fromkeys(read, _forms(exact)), {
        n: a.body for n, a in read.items()
    }


@pytest.mark.parametrize("exact", [False, True], ids=["numbers", "exact decimals"])
def test_an_array_of_decimals_is_written_in_the_same_form(server, exact):
    _turn(server, exact)
    matched = "MATCH (t:Trips) RETURN t.id AS id, t.tolls AS tolls ORDER BY id"
    sql = {"sql": "SELECT id, tolls FROM sales.trips ORDER BY id", "role": "org_admin"}
    read = {
        "graphql": _ask(server, "{ trips(order_by: {id: asc}) { id tolls legs { tolls } } }"),
        "sql": _call(server, "POST", "/data/sql", sql),
        "cypher": _call(server, "POST", "/data/cypher", {"query": matched}),
        "rest": _call(server, "GET", "/data/rest/sales/trips?fields=id,tolls"),
        "jsonapi": _call(server, "GET", "/data/jsonapi/sales/trips"),
    }
    assert {n: a.status for n, a in read.items()} == dict.fromkeys(read, 200), read
    for name, answer in read.items():
        lists = re.findall(rb'"tolls":\s*(\[[^\]]*\])', answer.body)
        quoted = b'"%s"' if exact else b"%s"
        expected = {b"[%s,null,%s]" % (quoted % f, quoted % f) for f in _FARES}
        assert expected <= set(lists), (name, answer.body)
        assert set(lists) <= expected | {b"[null,null,null]"}, (name, answer.body)


def test_a_decimal_is_compared_by_its_digits_under_either_value(server):
    """The client states its digits as a string, or as a variable, whatever the answer writes."""
    inline = '{ trips(where: {fare: {_gt: "9.75"}}) { id fare } }'
    for exact in (True, False):
        _turn(server, exact)
        answer = _ask(server, inline)
        assert answer.status == 200, (answer, server.log_text()[-6000:])
        assert _written(answer.body) == {b'"17.70"' if exact else b"17.70"}, answer.body


def test_a_csv_file_is_the_same_under_either_value(server):
    """A file that is not JSON holds a decimal's exact digits, an array's elements included."""
    files = []
    for exact in (False, True):
        _turn(server, exact)
        with _connect(server) as sock:
            headers = {"X-Provisa-Role": "org_admin", "Accept": "text/csv"}
            path = "/data/rest/sales/trips?fields=id,fare,tolls"
            files.append(_send(sock, "GET", path, b"", headers))
    assert [f.status for f in files] == [200, 200], files
    assert files[0].body == files[1].body
    assert b"17.70" in files[0].body, files[0].body


def _fare_types(boot: WorkerBoot) -> dict[str, str]:
    """The type each GraphQL object type of the schema gives its ``fare``."""
    kinds = "{ __schema { types { name fields { name type { name ofType { name } } } } } }"
    types = json.loads(_ask(boot, kinds).body)["data"]["__schema"]["types"]
    return {
        t["name"]: f["type"]["name"] or f["type"]["ofType"]["name"]
        for t in types
        for f in t["fields"] or ()
        if f["name"] == "fare"
    }


def _described(boot: WorkerBoot, path: str) -> list[dict[str, Any]]:
    """Each schema an OpenAPI document gives a ``fare``, an average's and the like aside."""
    found = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict) and {"fare", "distance"} <= set(properties):
                found.append(properties["fare"])
            for name, value in node.items():
                if not _COMPUTED.fullmatch(name):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    answer = _call(boot, "GET", path)
    assert answer.status == 200, answer
    walk(json.loads(answer.body))
    return found


def test_the_schemas_declare_the_form_in_force(server):
    for exact in (True, False):
        _turn(server, exact)
        types = _fare_types(server)
        held = {n: t for n, t in types.items() if not _COMPUTED.search(n)}
        assert held and set(held.values()) == {"String" if exact else "Float"}, types
        assert {t for n, t in types.items() if _COMPUTED.search(n)} <= {"Float"}, types
        for path in ("/data/rest/openapi.json", "/data/jsonapi/openapi.json"):
            for schema in _described(server, path) or pytest.fail(path):
                number = any(s.get("type") == "number" for s in schema.get("anyOf", ()))
                assert number is not exact, (path, schema)


def test_a_sum_is_declared_and_written_as_the_column_is(server):
    query = "{ trips_aggregate { aggregate { sum { fare } avg { fare } } } }"
    for exact, written in ((True, b'"17.20"'), (False, b"17.20")):
        _turn(server, exact)
        body = _ask(server, query).body
        assert re.search(rb'"sum":\s*\{"fare":\s*' + re.escape(written) + rb"\}", body), body
        assert json.loads(body)["data"]["trips_aggregate"]["aggregate"]["avg"] == {"fare": 8.6}


def test_the_setting_is_off_as_shipped_and_asks_to_be_confirmed(server):
    _turn(server, None)
    cards = json.loads(_call(server, "GET", "/admin/settings/catalog").body)["cards"]
    (held,) = [s for c in cards for s in c["settings"] if s["key"] == _KEY]
    assert (held["value"], held["source"], held["guard"]) == (False, "default", "confirm")


def test_a_kept_read_and_a_kept_answer_end_with_the_value_they_were_written_under(server):
    """The Rust path's kept read and a response kept by ``@cached``: the request after the change
    is answered in the new form, and the change back in the old one."""
    query = _GRAPHQL["both"]
    cached = "query @cached(ttl: 600) " + _GRAPHQL["both"]
    for exact in (True, False, True, False):
        _turn(server, exact)
        assert _written(_ask(server, query).body) == _forms(exact)
        assert _written(_ask(server, cached).body) == _forms(exact)
        assert _written(_kept(server, query).body) == _forms(exact)
        assert _written(_ask(server, cached).body) == _forms(exact)


def test_turned_both_ways_under_load_no_answer_holds_the_other_form(server):
    """Readers of every kept form run while the setting is turned. An answer is in one form
    throughout, and one asked for after a change is in the form it set."""
    sql = {"sql": "SELECT id, fare FROM sales.trips ORDER BY id", "role": "org_admin"}
    asks = [
        lambda: _ask(server, _GRAPHQL["both"]),
        lambda: _ask(server, _GRAPHQL["nested"]),
        lambda: _ask(server, "query @cached(ttl: 600) " + _GRAPHQL["both"]),
        lambda: _call(server, "POST", "/data/sql", sql),
        lambda: _call(server, "GET", "/data/rest/sales/trips"),
    ]
    # The value in force, and how many changes have begun and have ended.
    turned = {"exact": False, "began": 0, "ended": 0}
    _turn(server, False)
    stop = threading.Event()
    wrong: list[Any] = []
    answered = {False: 0, True: 0}
    counting = threading.Lock()

    def read(ask) -> None:
        while not stop.is_set():
            began, ended, exact = turned["began"], turned["ended"], turned["exact"]
            answer = ask()
            seen = _written(answer.body)
            settled = began == ended == turned["began"]
            if answer.status != 200 or seen not in (_forms(False), _forms(True)):
                wrong.append(answer)
            elif settled and seen != _forms(exact):
                wrong.append((exact, answer))
            else:
                with counting:
                    answered[seen == _forms(True)] += 1

    with ThreadPoolExecutor(max_workers=10) as pool:
        readers = [pool.submit(read, ask) for ask in asks * 2]
        try:
            for exact in (True, False) * 6:
                turned["began"] += 1
                _turn(server, exact)
                turned["exact"] = exact
                turned["ended"] += 1
                # Each value is held until a read kept under it has been answered from the store.
                served, deadline = _state(server)["served"], time.monotonic() + 60
                while _state(server)["served"] == served:
                    assert time.monotonic() < deadline, "no kept read was answered"
                    time.sleep(0.05)
        finally:
            stop.set()
        for reader in readers:
            reader.result()
    assert not wrong, wrong[:3]
    assert min(answered.values()) >= len(asks), answered


def _bolt_fares(boot: WorkerBoot) -> list[Any]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=("org_admin", "")
    ) as driver:
        with driver.session() as session:
            read = session.run("MATCH (t:Trips) RETURN t.fare AS fare ORDER BY t.id")
            return [row["fare"] for row in read]


def _grpc_fares(boot: WorkerBoot) -> list[str]:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    pool, service = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", "org_admin")
    (method,) = [
        m for m in service.methods if re.fullmatch(r"Query\w*trips", m.name, re.IGNORECASE)
    ]
    row = pool.FindMessageTypeByName(method.output_type.full_name)
    assert row.fields_by_name["fare"].type == row.fields_by_name["fare"].TYPE_STRING
    with grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}") as channel:
        call = channel.unary_stream(
            f"/{service.full_name}/{method.name}",
            request_serializer=GetMessageClass(method.input_type).SerializeToString,
            response_deserializer=GetMessageClass(row).FromString,
        )
        replies = call(
            GetMessageClass(method.input_type)(),
            metadata=(("x-provisa-role", "org_admin"),),
            timeout=60,
        )
        return sorted(r.fare for r in replies if r.HasField("fare"))


def test_a_protocol_that_is_not_json_is_the_same_under_either_value(server):
    """Bolt and gRPC carry a sized numeric as the string of its exact digits (REQ-1961)."""
    for exact in (True, False):
        _turn(server, exact)
        assert _bolt_fares(server) == ["17.70", None, "-0.50"], exact
        assert _grpc_fares(server) == ["-0.50", "17.70"], exact
