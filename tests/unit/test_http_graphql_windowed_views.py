# Copyright (c) 2026 Kenneth Stott
# Canary: aefa85f1-de7f-47bd-93b8-ddf19322906d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2066: in an org with a view that declares a load management window, the compiled
HTTP adapter keeps every read that reads no such view, directly or through another view, and
leaves each one that does to Python, the response cache's answers included. The server and the way
a request is sent both ways are ``test_http_graphql_adapter``'s; the window is closed while the
test runs."""

# Requirements: REQ-2404, REQ-2066

from __future__ import annotations

import datetime
import json
import time
from typing import Any

import psutil
import pytest
import redis

from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_TABLE,
    Records,
    _ask,
    _connect,
    _kept,
    _launched,
    _query_log,
    _send,
    _state,
    _stays_kept,
    postgres,  # noqa: F401 -- a fixture
)


def _closed_window() -> str:
    """A minute twelve hours from now, UTC: closed for as long as the test runs."""
    start = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=12)
    end = start + datetime.timedelta(minutes=1)
    return f"{start:%H:%M}-{end:%H:%M}"


_SEEN = ["org_admin", "analyst", "masked"]
_COLUMNS = [
    {"name": "id", "data_type": "integer", "visible_to": _SEEN},
    {"name": "zone", "data_type": "varchar", "visible_to": _SEEN},
]
#: A stored view read only in its window, and a view that reads it.
_VIEWS = [
    {
        "id": "near_trips",
        "domain_id": "sales",
        "materialize": True,
        "off_peak_window": _closed_window(),
        "off_peak_tz": "UTC",
        "sql": 'SELECT id, zone FROM "sales"."trips" WHERE id < 3',
        "columns": _COLUMNS,
    },
    {
        "id": "nearer_trips",
        "domain_id": "sales",
        "sql": 'SELECT id, zone FROM "sales"."view_near_trips" WHERE id < 2',
        "columns": _COLUMNS,
    },
]

_TRIPS = "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) { id zone } }"


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    env = {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()}
    with _launched(
        postgres, "provisa_windowed_views", env=env, setup=_TRIPS_TABLE, views=_VIEWS
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


@pytest.fixture(autouse=True)
def _nothing_cached(store):
    with redis.Redis.from_url(store.url()) as client:
        client.flushall()


def _field(boot: Any, view: str) -> str:
    """The root field a list of ``view``'s rows is read by."""
    asked = _ask(boot, "{ __schema { queryType { fields { name } } } }")
    names = [f["name"] for f in json.loads(asked.body)["data"]["__schema"]["queryType"]["fields"]]
    wanted = f"view{view}".replace("_", "")
    found = [n for n in names if n.replace("_", "").lower().endswith(wanted)]
    assert len(found) == 1, names
    return found[0]


def _cached(query: str) -> str:
    head, _, rest = query.partition(" {")
    return f"{head} @cached {{{rest}" if head.startswith("query") else f"query @cached {query}"


def _never_kept(boot: Any, query: str, variables: Any = None) -> None:
    """Asked again and again, the read is answered by Python each time, as with the header that
    makes a request Python's."""
    pythons = _ask(boot, query, variables, **_PYTHONS)
    served = _state(boot)["served"]
    for _ in range(4):
        answer = _ask(boot, query, variables)
        assert answer.status == pythons.status, answer
        assert json.loads(answer.body) == json.loads(pythons.body)
    assert _state(boot)["served"] == served


@pytest.mark.parametrize("cached", [False, True], ids=["read", "cached"])
def test_a_read_of_no_windowed_view_is_kept_in_an_org_that_has_one(server, records, cached):
    query = _cached(_TRIPS) if cached else _TRIPS
    variables = {"n": 2}
    _query_log(server, True)
    pythons = _ask(server, query, variables, **_PYTHONS)
    assert pythons.status == 200, pythons
    _kept(server, query, variables)
    records.settled()
    served = _state(server)["served"]
    ours = _ask(server, query, variables)
    assert _state(server)["served"] == served + 1
    assert ours.body == pythons.body
    if not cached:  # an answer the cache gave says how old it is
        assert ours == pythons
    kept = records.take(2)
    _ask(server, query, variables, **_PYTHONS)
    assert kept == records.take(2)


@pytest.mark.parametrize("cached", [False, True], ids=["read", "cached"])
@pytest.mark.parametrize("view", ["near_trips", "nearer_trips"], ids=["itself", "through a view"])
def test_a_read_of_a_windowed_view_is_always_pythons(server, view, cached):
    query = f"{{ {_field(server, view)}(order_by: {{id: asc}}) {{ id zone }} }}"
    _never_kept(server, _cached(query) if cached else query)


def test_a_read_of_a_windowed_view_beside_a_kept_one_is_pythons(server):
    query = (
        f"{{ a: trips(order_by: {{id: asc}}) {{ id }} b: {_field(server, 'near_trips')} {{ id }} }}"
    )
    _never_kept(server, query)


@pytest.mark.parametrize("path", ["kept", "Python's"])
def test_the_processors_time_a_read_takes(server, path, capsys):
    """Requests a second and CPU a request of one small read, before (every request Python's, as
    an org with a windowed view was) and after (kept)."""
    variables = {"n": 1}
    if path == "kept":
        _stays_kept(server, _TRIPS, variables)
    body = json.dumps({"query": _TRIPS, "variables": variables}).encode()
    sent = {"X-Provisa-Role": "analyst", **(_PYTHONS if path == "Python's" else {})}
    worker = psutil.Process(server.worker_pids()[0])
    count = 4000 if path == "kept" else 1000

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(server) as sock:
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(server)["served"], spent(), time.monotonic()
        for _ in range(count):
            assert _send(sock, "POST", "/data/graphql", body, sent).status == 200
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    assert _state(server)["served"] == served + (count if path == "kept" else 0)
    with capsys.disabled():
        print(
            f"\n{path} trips_1 in an org with a windowed view: {count / took:.0f} requests a "
            f"second, {cpu / count * 1000:.3f} ms of CPU a request"
        )
