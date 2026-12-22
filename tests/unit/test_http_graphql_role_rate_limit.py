# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0d6a41-6a52-4c1e-9b0e-2d7f3c8e1a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-369, REQ-2404: a kept read of a role that has a requests a second limit is answered by the
compiled HTTP adapter, counted in the one count Python's middleware counts that role's requests in.

The server and the way a request is sent both ways are ``test_http_graphql_adapter``'s: a request
that carries a ``baggage`` header is always Python's. A burst sent both ways at once passes no more
of the role's requests than its limit, and the requests refused are refused alike on both paths;
the cache is in a Redis reached over TCP, so a cached read is sent both ways too."""

# Requirements: REQ-369, REQ-2404

from __future__ import annotations

import json
import threading
import time
from typing import Any

import psutil
import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_TABLE,
    Answer,
    _ask,
    _connect,
    _launched,
    _send,
    _state,
    postgres,  # noqa: F401 -- a fixture
)

#: The limit of the role whose requests are counted, small enough for a burst to pass it.
_LIMIT = 5

_LANES_TABLE = """
CREATE TABLE public.lanes (id integer PRIMARY KEY, name text);
INSERT INTO public.lanes SELECT i, 'lane ' || i FROM generate_series(1, 3) i;
"""
_LANES = {
    "source_id": "fares-pg",
    "domain_id": "sales",
    "schema": "public",
    "table": "lanes",
    "columns": [
        {"name": n, "data_type": t, "visible_to": ["limited", "busy"], "is_primary_key": n == "id"}
        for n, t in {"id": "integer", "name": "varchar"}.items()
    ],
}
_READ = "{ lanes(order_by: {id: asc}) { id name } }"
_CACHED = "query @cached { lanes(order_by: {id: asc}) { id name } }"
_QUERIES = {"read": _READ, "cached read": _CACHED}


def _role(name: str, rps: int) -> dict[str, Any]:
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": ["query_development"],
        "domain_access": ["*"],
        "rate_limit": {"requests_per_second": rps},
    }


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    with _launched(
        postgres,
        "provisa_role_rate_limit",
        env={"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()},
        setup=_TRIPS_TABLE + ";" + _LANES_TABLE,
        tables=(_LANES,),
        # The limited role's limit is passed by a burst; the busy one's by nothing here.
        roles=[_role("limited", _LIMIT), _role("busy", 1_000_000)],
        rls_rules=[],
    ) as boot:
        yield boot


def _quiet() -> None:
    """Every request counted before now is out of the role's window."""
    time.sleep(1.2)


def _kept(boot: WorkerBoot, query: str, role: str) -> None:
    """Ask, within the role's limit, until the adapter answers the read."""
    before = _state(boot)["served"]
    for _ in range(8):
        answer = _ask(boot, query, role=role)
        assert answer.status == 200, answer
        if _state(boot)["served"] > before:
            return
        time.sleep(1.0 / _LIMIT + 0.05)
    raise AssertionError(f"no read was kept for {role}: {_state(boot)}")


@pytest.mark.parametrize("query", _QUERIES.values(), ids=list(_QUERIES))
def test_a_limited_roles_read_is_answered_by_the_adapter(server, query):
    _quiet()
    _kept(server, query, "limited")


def _burst(boot: WorkerBoot, query: str, count: int) -> tuple[list[tuple[bool, Answer]], float]:
    """``count`` requests of ``query`` as the limited role, all at once, every other one Python's:
    each answer with whether it was sent as Python's, and how long the burst took."""
    body = json.dumps({"query": query}).encode()
    answers: list[tuple[bool, Answer]] = []
    socks = [_connect(boot) for _ in range(count)]
    ready = threading.Barrier(count)
    lock = threading.Lock()

    def one(n: int) -> None:
        pythons = n % 2 == 1
        headers = {"X-Provisa-Role": "limited", **(_PYTHONS if pythons else {})}
        ready.wait()
        answer = _send(socks[n], "POST", "/data/graphql", body, headers)
        with lock:
            answers.append((pythons, answer))

    threads = [threading.Thread(target=one, args=(n,)) for n in range(count)]
    start = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    took = time.monotonic() - start
    for sock in socks:
        sock.close()
    return answers, took


@pytest.mark.parametrize("query", _QUERIES.values(), ids=list(_QUERIES))
def test_a_burst_on_both_paths_passes_no_more_than_the_roles_limit(server, query):
    _quiet()
    _kept(server, query, "limited")
    _quiet()
    served = _state(server)["served"]
    answers, took = _burst(server, query, 8 * _LIMIT)
    passed = [a for _, a in answers if a.status == 200]
    refused = [(pythons, a) for pythons, a in answers if a.status != 200]
    # One count for both paths: no more than the limit within each second the burst took.
    assert 1 <= len(passed) <= _LIMIT * (int(took) + 1), (len(passed), took)
    assert len(passed) + len(refused) == len(answers)
    # Some of what passed was the adapter's, counted in the same count.
    assert _state(server)["served"] > served
    # Refused alike whichever way it was sent: Python's middleware answers the adapter's too.
    assert {a.status for _, a in refused} == {429}
    alike = {
        way: {(a.status, tuple(sorted(a.headers)), a.body) for p, a in refused if p == way}
        for way in (False, True)
    }
    assert alike[False] == alike[True], alike
    ((status, headers, body),) = alike[True]
    assert json.loads(body) == {"error": "rate_limited", "detail": "request rate limit exceeded"}
    assert dict(headers)["retry-after"] == "1", headers


def test_what_the_burst_spent_holds_on_both_paths_until_its_window_ends(server):
    """Spent on the adapter's path, the limit refuses Python's path, and then frees up again."""
    _quiet()
    _kept(server, _READ, "limited")
    _quiet()
    served = _state(server)["served"]
    for _ in range(_LIMIT):
        assert _ask(server, _READ, role="limited").status == 200
    assert _state(server)["served"] == served + _LIMIT
    assert _ask(server, _READ, role="limited", **_PYTHONS).status == 429
    assert _ask(server, _READ, role="limited").status == 429
    _quiet()
    assert _ask(server, _READ, role="limited", **_PYTHONS).status == 200


def test_the_requests_of_both_paths_are_saved_to_the_shared_store(server, store):
    """The worker gives the store, in the background, every request either path admitted: the
    other workers count them from there."""
    import redis

    _quiet()
    _kept(server, _READ, "limited")
    _quiet()
    served = _state(server)["served"]
    assert _ask(server, _READ, role="limited").status == 200
    assert _ask(server, _READ, role="limited").status == 200
    assert _ask(server, _READ, role="limited", **_PYTHONS).status == 200
    assert _state(server)["served"] == served + 2
    time.sleep(0.5)  # past a save
    held = redis.Redis.from_url(store.url(), decode_responses=True)
    (key,) = [k for k in held.scan_iter(match="rl:*") if k.endswith(":limited")]
    members = held.zrange(key, 0, -1)
    assert len(members) == 3, members
    # Each named as the worker's own, apart from every other worker's.
    assert len({m.split(":")[1] for m in members}) == 1, members


@pytest.mark.parametrize("pythons", [False, True], ids=["adapter", "python"])
def test_the_processors_time_a_limited_roles_read_takes(server, pythons, capsys):
    """The time and the CPU a request of a role that has a limit takes on each path; Python's is
    what every such request took before the adapter counted them."""
    _quiet()
    if not pythons:
        _kept(server, _READ, "busy")
    body = json.dumps({"query": _READ}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 2000 if not pythons else 500

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    sent = {"X-Provisa-Role": "busy", **(_PYTHONS if pythons else {})}
    with _connect(server) as sock:
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before, start = _state(server)["served"], spent(), time.monotonic()
        for _ in range(count):
            assert _send(sock, "POST", "/data/graphql", body, sent).status == 200
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    assert _state(server)["served"] == served + (0 if pythons else count)
    with capsys.disabled():
        print(
            f"\nlimited role, {'Python' if pythons else 'adapter'}: {count / took:.0f} requests a "
            f"second, {cpu / count * 1000:.3f} ms of CPU a request"
        )
