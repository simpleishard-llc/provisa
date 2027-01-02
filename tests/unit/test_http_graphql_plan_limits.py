# Copyright (c) 2026 Kenneth Stott
# Canary: 8e4ecb2d-9648-477d-b9c0-6647c3beb312
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1044: on a hosted deployment, whose commercial plugin gives each org a plan, the
compiled HTTP adapter keeps no read: Python asks the org's plan on every request, as pgwire's kept
plans do (``served_plan._serves``), so a change of plan applies on the next read, in every worker,
with no signal of the change. Each read is answered and metered as Python answers and meters it,
whatever the plan. Without the plugin (self-hosted) a read is kept. The plan is a commercial plugin
of the test's own (tests/plan_limits_plugin.py); the server and the way a request is sent both ways
are ``test_http_graphql_adapter``'s."""

# Requirements: REQ-2404, REQ-1044

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
import redis

from provisa.api import kept_reads
from tests.plan_limits_plugin import PLANS, Plugin
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_TABLE,
    _ask,
    _connect,
    _launched,
    _send,
    _set,
    _state,
    _stays_kept,
    postgres,  # noqa: F401 -- a fixture
)

# -- what is checked of a plan --------------------------------------------------------------------


@pytest.fixture
def plugin(monkeypatch):
    held = Plugin("trial")
    monkeypatch.setattr("provisa.core.commerce.load", lambda: held)
    return held


@pytest.mark.parametrize("plan", sorted(PLANS))
def test_no_read_is_kept_while_the_commercial_plugin_is_loaded(plugin, plan):
    """Whatever the plan, and before the org's plan is asked for: the plan is Python's to ask on
    every request."""
    plugin.plan = plan
    with pytest.raises(kept_reads.Pythons, match="plan is asked for on every request"):
        kept_reads.check_org(SimpleNamespace(), "an-org", {}, "analyst", began=0.0)


def test_a_read_planned_under_an_orgs_plan_limits_stays_pythons():
    """The plan's limits travel with it (``_pipeline._attach_tier_caps``): such a plan is not one
    statement and nothing more, its cached answer included."""
    plan = SimpleNamespace(
        **{
            **dict.fromkeys(kept_reads.MORE_THAN_A_READ, ()),
            "replicas_by_facts": (),
            "tier_caps": PLANS["pro"],
        }
    )
    for cached in (False, True):
        with pytest.raises(kept_reads.Pythons, match="its plan has tier_caps"):
            kept_reads.check_answer(plan, cached=cached)


# -- the same requests sent to both paths ---------------------------------------------------------

_TRIPS = "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) { id zone } }"
_EVERY_TRIP = "{ trips(order_by: {id: asc}) { id zone } }"
_BY_KEY = ("query($id: Int!) { trips_by_pk(id: $id) { id zone } }", {"id": 1})
_COUNTED = ("{ trips_aggregate { aggregate { count } } }", None)
#: A trip's three stops: a row by its key with its stops is three rows of its statement.
_STOPS_TABLE = """
CREATE TABLE public.stops (id integer PRIMARY KEY, trip_id integer);
INSERT INTO public.stops VALUES (1, 1), (2, 1), (3, 1)
"""
_SEEN = ["org_admin", "analyst", "masked"]
_WITH_STOPS = ("query($id: Int!) { trips_by_pk(id: $id) { id stops { id } } }", {"id": 1})
#: The row cap the role's reads are governed by unless a test sets another
#: (``limits.default_row_limit``): it is the bound the statement states at its end.
_ROW_CAP = 100


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    env = {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()}
    stops = {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "stops",
        "columns": [
            {"name": n, "data_type": "integer", "visible_to": _SEEN, "is_primary_key": n == "id"}
            for n in ("id", "trip_id")
        ],
    }
    trip_stops = {
        "id": "trip-stops",
        "source_table_id": "trips",
        "target_table_id": "stops",
        "source_column": "id",
        "target_column": "trip_id",
        "cardinality": "one-to-many",
        "graphql_alias": "stops",
    }
    with _launched(
        postgres,
        "provisa_plan_limits",
        env=env,
        setup=_TRIPS_TABLE + ";" + _STOPS_TABLE,
        tables=(stops,),
        relationships=[trip_stops],
    ) as boot:
        yield boot


def _put_plan(boot: Any, plan: str | None) -> None:
    with _connect(boot) as sock:
        sent = json.dumps({"plan": plan}).encode()
        assert _send(sock, "PUT", "/test/plan", sent, {}).status == 200


def _ops(boot: Any) -> int:
    with _connect(boot) as sock:
        return json.loads(_send(sock, "GET", "/test/plan", b"", {}).body)["ops"]


@pytest.fixture
def on_plan(server, store):
    """Puts the server's orgs on a plan for the test; none after it."""
    redis.Redis.from_url(store.url()).flushall()
    yield lambda plan: _put_plan(server, plan)
    _put_plan(server, None)


def _cached(query: str) -> str:
    head, _, rest = query.partition(" {")
    return f"{head} @cached {{{rest}" if head.startswith("query") else f"query @cached {query}"


def _row_cap(boot: Any, rows: int) -> None:
    _set(boot, limits__default_row_limit=rows)


def _never_kept(boot: Any, query: str, variables: Any = None, **how: Any) -> Any:
    """Asked again and again, the read is answered by Python each time, as with the header that
    makes a request Python's: what Python answers."""
    pythons = _ask(boot, query, variables, **how, **_PYTHONS)
    served = _state(boot)["served"]
    for _ in range(4):
        answer = _ask(boot, query, variables, **how)
        assert answer.status == pythons.status, answer
        assert json.loads(answer.body) == json.loads(pythons.body)
    assert _state(boot)["served"] == served
    return pythons


def _settled_ops(boot: Any) -> int:
    """The ops metered, once the audit writer has written what it held."""
    seen, until = _ops(boot), time.monotonic() + 30
    while True:
        time.sleep(1.5)
        now = _ops(boot)
        if now == seen:
            return now
        assert time.monotonic() < until, (seen, now)
        seen = now


def _pythons_and_metered(boot: Any, query: str, variables: Any) -> None:
    """The read is never kept, answered as Python answers it, and each request of it is metered as
    each of Python's is."""
    pythons = _never_kept(boot, query, variables)
    assert pythons.status == 200, pythons
    ops = _settled_ops(boot)
    for _ in range(5):
        _ask(boot, query, variables, **_PYTHONS)
    by_python = _settled_ops(boot) - ops
    ops, served = _settled_ops(boot), _state(boot)["served"]
    for _ in range(5):
        _ask(boot, query, variables)
    assert _state(boot)["served"] == served
    assert by_python > 0
    assert _settled_ops(boot) - ops == by_python


#: The reads the trial's output-row limit (2 rows) never refuses: one row by its key, an aggregate,
#: and a list whose row cap is within the limit. Python's, and metered as Python's.
@pytest.mark.parametrize(
    ("query", "variables", "row_cap"),
    [(*_BY_KEY, _ROW_CAP), (*_COUNTED, _ROW_CAP), (_TRIPS, {"n": 1}, 2)],
    ids=["by-its-key", "an-aggregate", "a-row-cap-within-it"],
)
def test_a_read_the_trials_limit_never_refuses_stays_pythons(
    server, on_plan, query, variables, row_cap
):
    on_plan("trial")
    _row_cap(server, row_cap)
    try:
        _pythons_and_metered(server, query, variables)
    finally:
        _row_cap(server, _ROW_CAP)


@pytest.mark.parametrize("cached", [False, True], ids=["read", "cached"])
def test_a_read_on_a_plan_of_no_output_row_limit_stays_pythons(server, on_plan, cached):
    on_plan("pro")
    _pythons_and_metered(server, _cached(_EVERY_TRIP) if cached else _EVERY_TRIP, None)


@pytest.mark.parametrize(
    ("query", "variables", "status"),
    [
        (_EVERY_TRIP, None, 402),
        (_TRIPS, {"n": 3}, 402),
        (_TRIPS, {"n": 2}, 200),
        (_cached(_TRIPS), {"n": 2}, 200),
        (_cached(_BY_KEY[0]), _BY_KEY[1], 200),
    ],
    ids=["past-the-limit", "asked-past-it", "a-row-cap-past-it", "cached", "cached-by-its-key"],
)
def test_a_read_the_trials_limit_may_refuse_stays_pythons(
    server, on_plan, query, variables, status
):
    on_plan("trial")
    pythons = _never_kept(server, query, variables)
    assert pythons.status == status, pythons
    if status == 402:
        assert json.loads(pythons.body)["code"] == "billing.tier_cap_exceeded", pythons


def test_a_row_by_its_key_read_with_a_list_is_answered_as_python_answers_it(server, on_plan):
    """The output-row limit counts its statement's rows: its list's, more than the limit, are
    nested in its one row, and Python answers it whole."""
    on_plan("trial")
    _pythons_and_metered(server, *_WITH_STOPS)
    answer = json.loads(_ask(server, *_WITH_STOPS).body)
    assert len(answer["data"]["trips_by_pk"]["stops"]) == 3, answer


def test_a_larger_limit_than_one_within_the_trials_is_refused_as_python_refuses_it(server, on_plan):
    """A role of no row cap states the limit it asks for at its statement's end: within the trial's
    output-row limit, answered; past it, refused by Python, each time."""
    on_plan("trial")
    _never_kept(server, _TRIPS, {"n": 2}, role="org_admin")
    refused = _ask(server, _TRIPS, {"n": 3}, role="org_admin", **_PYTHONS)
    assert refused.status == 402, refused
    served = _state(server)["served"]
    for _ in range(4):
        answer = _ask(server, _TRIPS, {"n": 3}, role="org_admin")
        assert (answer.status, json.loads(answer.body)) == (402, json.loads(refused.body))
    assert _state(server)["served"] == served


def test_a_change_of_plan_applies_on_the_next_read(server, on_plan):
    on_plan("pro")
    assert _never_kept(server, _EVERY_TRIP).status == 200
    served = _state(server)["served"]
    on_plan("trial")
    refused = _ask(server, _EVERY_TRIP)
    assert refused.status == 402, refused
    assert _state(server)["served"] == served
    assert json.loads(refused.body) == json.loads(_ask(server, _EVERY_TRIP, **_PYTHONS).body)


def test_a_read_kept_with_no_plugin_is_pythons_once_one_is_loaded(server, on_plan):
    """Self-hosted, with no plan, the read is kept; a deployment with the plugin keeps none."""
    _stays_kept(server, *_BY_KEY)
    on_plan("pro")
    _never_kept(server, *_BY_KEY)


def test_a_change_of_row_cap_ends_what_was_kept_under_the_old_one(server, on_plan):
    """With no plan, a read kept under one row cap is Python's on the next request after it
    changes."""
    _row_cap(server, 2)
    try:
        _stays_kept(server, _TRIPS, {"n": 1})
        served = _state(server)["served"]
        _row_cap(server, 3)
        answer = _ask(server, _TRIPS, {"n": 1})
        assert _state(server)["served"] == served
        pythons = _ask(server, _TRIPS, {"n": 1}, **_PYTHONS)
        assert (answer.status, json.loads(answer.body)) == (200, json.loads(pythons.body))
    finally:
        _row_cap(server, _ROW_CAP)


@pytest.mark.parametrize("by", ["header", "plan"])
def test_the_processors_time_a_read_within_the_trials_limit_takes(server, on_plan, by, capsys):
    """Requests a second and CPU a request of a trial org's read within its output-row limit, made
    Python's by the header or by the plan alone: Python answers each."""
    on_plan("trial")
    query, variables = _BY_KEY
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 400
    sent = {"X-Provisa-Role": "analyst", **(_PYTHONS if by == "header" else {})}

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(server) as sock:
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(server)["served"], spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "POST", "/data/graphql", body, sent)
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    assert _state(server)["served"] == served
    each = cpu / count * 1000
    with capsys.disabled():
        print(
            f"\ntrial trips_by_pk by the {by}: {count / took:.0f} requests a second, "
            f"{each:.3f} ms of CPU and {took / count * 1000:.3f} ms a request"
        )
