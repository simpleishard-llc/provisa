# Copyright (c) 2026 Kenneth Stott
# Canary: d6338fa6-75bc-4e5f-bbd6-95a346001e05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a GraphQL read the response cache answers is answered by the compiled HTTP adapter as
Python answers it: the bytes, the headers, the rights and the audit records, for as long as the
cache holds it. The server and the way a request is sent both ways are
``test_http_graphql_adapter``'s; the cache is in a Redis reached over TCP."""

# Requirements: REQ-2404, REQ-2399, REQ-544, REQ-2171

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import json
import ssl
import statistics
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
import redis
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from provisa.api import kept_reads
from provisa.cache.store import RedisCacheStore
from provisa.cache.write_marks import MARK_PREFIX
from provisa.executor.serialize import to_one_truncated
from provisa.federation.query_residency import old_copy_warning
from tests.frozen_heap import least_cost
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    _STATS,
    _TRIPS_COLUMNS,
    _TRIPS_TABLE,
    READS,
    UNTIMED,
    Answer,
    Records,
    _ask,
    _connect,
    _launched,
    _query_log,
    _send,
    _set,
    _signed_in,
    _kept,
    _state,
    _with_stats,
    _write,
    made_hot,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_large_reads import _TABLES, _role, _table

#: More than the rows a cursor gives at a time, so their part has several elements.
_RIDES = 150_000
_RIDES_TABLE = f"""
CREATE TABLE public.rides (id integer PRIMARY KEY, zone_id integer, fare numeric(10, 2), note text);
INSERT INTO public.rides SELECT i, 1, i / 100.0, 'n' || i FROM generate_series(1, {_RIDES}) i;
"""
_LARGE = "query @cached { rides(order_by: {id: asc}) { id fare note } }"


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


def _env(url: str) -> dict[str, str]:
    return {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": url}


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    with _launched(postgres, "provisa_cached_reads", env=_env(store.url())) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _emptied(url: str) -> None:
    """The store at ``url`` holding no answer. Its write marks stay: rows held hot whose mark is
    gone are read again before they answer (REQ-231). Its server answers one command at a time,
    as long as the runner makes each take: no limit of redis-py's own (5 s) is put on the answer,
    and a server that never answers is dumped by faulthandler_timeout."""
    held = redis.Redis.from_url(url, socket_timeout=None)
    for key in held.scan_iter("*"):
        if not key.startswith(MARK_PREFIX.encode()):
            held.delete(key)


@pytest.fixture(autouse=True)
def _nothing_cached(store):
    for database in range(8):  # one for each server these tests and the SQL ones start
        _emptied(store.url(database))


def test_the_store_is_emptied_however_long_its_server_takes_to_answer(store):
    """Unit run 52239112523: the store's server, one command at a time, answered a SCAN of
    ``_emptied`` after more than the 5 s redis-py 8 waits unless told otherwise, and a test's setup
    failed on a limit no one chose."""
    url = store.url(7)
    redis.Redis.from_url(url).set("answer", "1")
    taken = threading.Event()

    def busy() -> None:
        with store._turn:  # another client's command, as long as the runner makes it
            taken.set()
            time.sleep(6.0)

    holder = threading.Thread(target=busy)
    holder.start()
    taken.wait()
    _emptied(url)
    holder.join()
    assert redis.Redis.from_url(url).keys() == []


def _cached(query: str) -> str:
    """``query`` asking for the response cache."""
    if query.startswith("query("):
        head, _, rest = query.partition(") {")
        return f"{head}) @cached {{{rest}"
    return f"query @cached {query}"


def _aged(answer: Answer) -> tuple[Answer, int]:
    """``answer`` without how old it says it is, and that."""
    (age,) = [int(v) for k, v in answer.headers if k == "x-provisa-cache-age"]
    assert ("x-provisa-cache", "HIT") in answer.headers
    headers = [(k, "" if k == "x-provisa-cache-age" else v) for k, v in answer.headers]
    return answer._replace(headers=headers), age


def _hit(boot: WorkerBoot, *asked: Any, **how: Any) -> Answer:
    """The adapter's answer to a request, once the cache has given Python one like it."""
    before = _state(boot)["served"]
    for _ in range(4):
        answer = _ask(boot, *asked, **how)
        assert answer.status == 200, answer
        if _state(boot)["served"] > before:
            return answer
    raise AssertionError(f"no read was kept: {_state(boot)}, {answer.headers}")


def _is_pythons(boot: WorkerBoot, *asked: Any, **how: Any) -> Answer:
    served = _state(boot)["served"]
    answer = _ask(boot, *asked, **how)
    assert _state(boot)["served"] == served, answer.headers
    return answer


def _answered_as_python_does(
    boot: WorkerBoot,
    records: Records,
    query: str,
    variables: Any,
    fields: int,
    role: str,
    replicas: list[str] | None = None,
    held: list[str] | None = None,
    views: list[str] | None = None,
) -> None:
    """The adapter's answer from the cache, its headers and its records are Python's. ``replicas``:
    the tables each field's rows were read from a replica of, ``held`` those read from their rows
    held in memory, and ``views`` the views read from their stored rows, which its record names
    (REQ-1920)."""
    missed = _ask(boot, query, variables, role=role)
    assert ("x-provisa-cache", "MISS") in missed.headers, missed
    pythons, _ = _aged(_ask(boot, query, variables, role=role, **_PYTHONS))
    _hit(boot, query, variables, role=role)
    records.settled()

    served = _state(boot)["served"]
    ours, age = _aged(_ask(boot, query, variables, role=role))
    assert _state(boot)["served"] == served + 1
    assert ours == pythons
    assert ours.body == missed.body
    kept = records.take(fields + 1)
    _, pythons_age = _aged(_ask(boot, query, variables, role=role, **_PYTHONS))
    assert 0 <= pythons_age - age <= 5
    expected = records.take(fields + 1)
    for rows, said in ((kept, age), (expected, pythons_age)):
        assert {r["route"] for r in rows} == {"cache"}
        for age in [r["data_age"] for r in rows]:  # the request's own too, its last
            assert age.pop("cache_age_seconds") == said
            assert age.pop("cached_region") == rows[0]["region"]
            named = {"replicas": replicas, "views": views, "in_memory": held}
            assert list(age) == [kind for kind, read in named.items() if read]
            assert [r["table"] for r in age.get("replicas", [])] == (replicas or [])
            assert [r["table"] for r in age.get("in_memory", [])] == (held or [])
            assert [r["view"].split(".")[-1] for r in age.get("views", [])] == (views or [])
    assert kept == expected


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_is_given_and_recorded_as_python_does(server, records, name, role):
    query, variables, fields = READS[name]
    _answered_as_python_does(server, records, _cached(query), variables, fields, role)


@pytest.mark.parametrize("name", ["rows", "two roots", "an aggregate"])
def test_a_cached_answer_is_the_adapters_with_query_stats_on(server, name):
    """REQ-2441 (amended 2026-12-22): as an uncached read's is. No statement ran, so the stats
    name none, as Python's do."""
    query, variables, _ = READS[name]
    query = _cached(query)
    _hit(server, query, variables)
    (_, pythons), stats = _with_stats(server, query, variables, **_PYTHONS)
    assert stats == {"total_elapsed_ms": None, "sources": []}
    served = _state(server)["served"]
    (headers, ours), said = _with_stats(server, query, variables)
    assert ("x-provisa-cache", "HIT") in headers
    assert (ours, said) == (pythons, stats)
    assert _state(server)["served"] == served + 1


def test_a_cached_answers_stats_are_refused_a_role_that_may_not_be_shown_them(server):
    query = _cached("{ s__orders(order_by: {id: asc}) { id } }")
    _hit(server, query, role="reader")
    served = _state(server)["served"]
    assert _ask(server, query, role="reader", **_STATS).status == 403
    assert _state(server)["served"] == served


def test_a_cached_answer_names_the_replicas_its_entry_was_built_from(server, records, store):
    """REQ-1920: each field's record names the region, replicas and stored views that field was
    read from, as the entry keeps them, and the request's own those of them all, whichever
    answers."""
    name = next(n for n, (_, _, fields) in READS.items() if fields > 1)
    query, variables, fields = READS[name]
    query = _cached(query)
    _ask(server, query, variables, role="masked")
    held = redis.Redis.from_url(store.url())
    built = {"source": "s", "schema": "a", "table": "t", "built_at": "2026-01-02T03:04:05+00:00"}
    view = {"view": "views.v", "built_at": "2026-01-03T03:04:05+00:00"}
    live = {"region": "eu", "replicas": [], "views": [], "in_memory": []}
    reads = [{**live, "views": [view]}, {**live, "replicas": [built]}] + [live] * (fields - 2)
    for key in held.scan_iter("*:meta"):
        meta = json.loads(held.get(key))
        if len(meta["reads"]) == fields:
            held.set(key, json.dumps({**meta, "reads": reads}), keepttl=True)
    _hit(server, query, variables, role="masked")
    records.settled()

    each = [{"views": [view]}, {"replicas": [built]}] + [{}] * (fields - 2)
    said = [{"cached_region": "eu", **f} for f in (*each, {"replicas": [built], "views": [view]})]
    for how in ({}, _PYTHONS):
        _ask(server, query, variables, role="masked", **how)
        ages = [r["data_age"] for r in records.take(fields + 1)]
        assert [{k: v for k, v in a.items() if k != "cache_age_seconds"} for a in ages] == said


def test_a_page_of_another_origin_reads_the_cached_answer(server):
    query = _cached(READS["rows"][0])
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    _ask(server, query, **origin)
    pythons, _ = _aged(_ask(server, query, **origin, **_PYTHONS))
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _aged(_hit(server, query, **origin))[0] == pythons


def test_only_a_request_that_asks_for_the_cache_is_answered_by_it(server):
    query = READS["rows"][0]
    _hit(server, _cached(query))
    for _ in range(4):
        assert ("x-provisa-cache", "MISS") in _ask(server, query).headers


def test_a_cached_answer_is_the_roles_own(server):
    query = _cached("{ s__orders(order_by: {id: asc}) { id region } }")
    _hit(server, query, role="analyst")
    masked = _is_pythons(server, query, role="masked")
    assert ("x-provisa-cache", "MISS") in masked.headers
    expected = {"data": {"s__orders": [{"id": 1, "region": "***"}]}, "extensions": UNTIMED}
    assert json.loads(masked.body) == expected
    assert json.loads(_hit(server, query, role="masked").body) == expected


def test_each_value_of_a_variable_is_an_answer_of_its_own(server):
    query = (
        "query($id: Int) @cached { s__orders(where: {id: {gte: $id}}, order_by: {id: asc}) { id } }"
    )
    for value, ids in ((1, [1, 2]), (2, [2]), (7, [])):
        for _ in range(4):
            answer = json.loads(_ask(server, query, {"id": value}).body)
            assert [r["id"] for r in answer["data"]["s__orders"]] == ids


def test_a_cached_answer_is_in_the_decimal_form_in_force(server):
    """REQ-2171: an answer kept under one value of ``responses.exact_decimals`` is never given under
    the other, by Python or by the adapter, and is found again when the setting is turned back."""
    query = "query @cached { trips(order_by: {id: asc}, limit: 1) { id fare } }"
    asked = set()
    try:
        for exact in (False, True, False, True):
            _set(server, responses__exact_decimals=exact)
            expected = b'"fare":"17.70"' if exact else b'"fare":17.70'
            first = _is_pythons(server, query)
            assert expected in first.body, (exact, first)
            assert ("x-provisa-cache", "HIT" if exact in asked else "MISS") in first.headers
            asked.add(exact)
            assert _hit(server, query).body == first.body
    finally:
        _set(server, responses__exact_decimals=None)


def test_another_name_of_a_root_field_reads_the_same_answer(server):
    _ask(server, "query @cached { s__orders(order_by: {id: asc}) { id } }")
    renamed = _is_pythons(server, "query @cached { mine: s__orders(order_by: {id: asc}) { id } }")
    assert ("x-provisa-cache", "HIT") in renamed.headers
    renamed = _hit(server, "query @cached { mine: s__orders(order_by: {id: asc}) { id } }")
    expected = {"data": {"mine": [{"id": 1}, {"id": 2}]}, "extensions": UNTIMED}
    assert json.loads(renamed.body) == expected


def test_an_answer_past_its_time_is_read_again(server):
    query = "query @cached(ttl: 3) { s__orders(order_by: {id: asc}) { id } }"
    _hit(server, query)
    time.sleep(3.2)
    assert ("x-provisa-cache", "MISS") in _is_pythons(server, query).headers
    served = _state(server)["served"]
    _, age = _aged(_ask(server, query))
    assert age <= 2
    assert _state(server)["served"] == served + 1  # the read is still kept: only its answer went


def _invalidate(url: str) -> None:
    """Drop every entry by each table it reads, as a write to the table does."""
    prefix = RedisCacheStore.TABLE_PREFIX
    for key in redis.Redis.from_url(url).scan_iter(f"{prefix}*"):
        place, _, table = key.decode().removeprefix(prefix).rpartition(":")
        asyncio.run(RedisCacheStore(url).invalidate_by_table(int(table), tenant_id=place))


def test_an_answer_whose_table_changed_is_read_again(server, store):
    query = _cached(READS["rows"][0])
    _hit(server, query)
    _invalidate(store.url())
    assert ("x-provisa-cache", "MISS") in _is_pythons(server, query).headers


def test_an_answer_whose_rows_were_evicted_is_read_again(server, store):
    query = _cached(READS["rows"][0])
    whole = _hit(server, query)
    client = redis.Redis.from_url(store.url())
    for part in client.scan_iter("*answer-part*"):
        client.delete(part)
    again = _is_pythons(server, query)
    assert ("x-provisa-cache", "MISS") in again.headers
    assert again.body == whole.body


def test_a_large_answer_is_whole_however_often_its_entry_is_replaced(postgres, store):  # noqa: F811
    """Sixteen clients while the entry goes and is kept again: what the timing run of 2026-12-13
    had, where one answer ended before its last byte."""
    url = store.url(3)
    held = redis.Redis.from_url(url)
    with _launched(
        postgres,
        "provisa_cached_reads_large",
        env=_env(url),
        setup=_RIDES_TABLE,
        tables=[_table("rides", _TABLES["rides"])],
        roles=[_role("reader")],
        rls_rules=[],
    ) as boot:
        whole = _ask(boot, _LARGE, role="reader")
        assert len(json.loads(whole.body)["data"]["rides"]) == _RIDES
        (part,) = held.scan_iter("*answer-part*")
        assert held.llen(part) > 1
        pythons, _ = _aged(_ask(boot, _LARGE, role="reader", **_PYTHONS))
        assert _aged(_hit(boot, _LARGE, role="reader"))[0] == pythons
        records = Records(boot)
        _ask(boot, _LARGE, role="reader")
        request = records.take(2)[-1]
        assert (request["route"], request["row_count"]) == ("cache", _RIDES)

        stop = threading.Event()

        def replace() -> None:
            while not stop.wait(0.3):
                _invalidate(url)

        replacing = threading.Thread(target=replace)
        replacing.start()
        try:
            with ThreadPoolExecutor(16) as clients:
                answers = list(clients.map(lambda _: _ask(boot, _LARGE, role="reader"), range(160)))
        finally:
            stop.set()
            replacing.join()
    assert {a.status for a in answers} == {200}
    assert all(a.body == whole.body for a in answers)
    found = {v for a in answers for k, v in a.headers if k == "x-provisa-cache"}
    assert found == {"HIT", "MISS"}


_TRIP = (
    f"query($n: Int!) @cached {{ trips(order_by: {{id: asc}}, limit: $n) {{ {' '.join(_TRIPS_COLUMNS)} }} }}",
    {"n": 1},
)


def test_a_cached_answer_is_given_while_python_holds_the_gil(server, tmp_path):
    query, variables = _TRIP
    expected, _ = _aged(_hit(server, query, variables))
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    answers = [_aged(_ask(server, query, variables))[0] for _ in range(20)]
    assert not ended, "the GIL was let go before the requests were answered"
    assert answers == [expected] * 20
    holder.join()


def _timed(boot: WorkerBoot, what: str, query: str, variables: Any, by: str, capsys: Any) -> float:
    """The milliseconds of CPU a cached answer takes ``by`` Python or the adapter, printed."""
    _query_log(boot, True)
    _hit(boot, query, variables)
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(boot.worker_pids()[0])
    count = 500 if by == "python" else 3000
    sent = {"X-Provisa-Role": "analyst", **(_PYTHONS if by == "python" else {})}
    took = []

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    with _connect(boot) as sock:
        _send(sock, "POST", "/data/graphql", body, sent)
        served, before = _state(boot)["served"], spent()
        for _ in range(count):
            start = time.monotonic()
            _send(sock, "POST", "/data/graphql", body, sent)
            took.append(time.monotonic() - start)
        time.sleep(1.0)  # what is left to settle is the requests' too
        cpu = spent() - before
    assert _state(boot)["served"] == served + (0 if by == "python" else count)
    each = cpu / count * 1000
    with capsys.disabled():
        print(
            f"\ncached {what} by {by}: {each:.3f} ms of CPU a request, "
            f"p50 {statistics.median(took) * 1000:.3f} ms"
        )
    return each


def _takes_the_adapter_under_a_millisecond(
    boot: WorkerBoot, what: str, query: str, variables: Any, by: str, capsys: Any
) -> None:
    """REQ-2404. Python's time is printed beside it."""
    if by == "python":
        _timed(boot, what, query, variables, by, capsys)
        return
    each = least_cost(lambda: _timed(boot, what, query, variables, by, capsys), 1.0)
    assert each < 1.0


@pytest.mark.parametrize("by", ["python", "adapter"])
def test_the_processors_time_a_cached_answer_takes(server, by, capsys):
    _takes_the_adapter_under_a_millisecond(server, "trips_1", *_TRIP, by, capsys)


def test_a_core_shared_during_one_measurement_is_no_cost_of_the_answer():
    """Unit run 51768231321 measured 1.247 ms for 3,000 answers the adapter gave, every one of
    them; the same runner takes 0.49 ms with its other cores idle and 0.73 ms with them busy (run
    51844380255)."""
    measured = iter([1.247, 0.49])
    assert least_cost(lambda: next(measured), 1.0) == 0.49


def test_an_answer_that_costs_too_much_each_time_is_over_the_bound():
    measured = iter([1.4, 1.2, 1.3])
    assert least_cost(lambda: next(measured), 1.0) == 1.2


def test_a_signed_in_callers_cached_answer_ends_with_their_grant(postgres, store):  # noqa: F811
    env = _env(store.url(1))
    with _launched(postgres, "provisa_cached_reads_secured", env=env, auth=_AUTH) as boot:
        query = _cached(READS["rows"][0])
        who = _signed_in(boot, "cached-reader", "analyst")
        answer = _hit(boot, query, **who)
        assert _aged(answer)[0] == _aged(_ask(boot, query, **who, **_PYTHONS))[0]
        records = Records(boot)
        _ask(boot, query, **who)
        assert {row["user_id"] for row in records.take(2)} == {"cached-reader"}
        _write(boot, "DELETE FROM user_role_assignments WHERE user_id = 'cached-reader'")
        saved = time.monotonic()
        while (began := time.monotonic()) and _ask(boot, query, **who).status == 200:
            assert began - saved < 5  # REQ-2404
        assert _ask(boot, query, **who).status in (401, 403)


def test_a_cached_answers_span_and_metrics_are_pythons(postgres, store):  # noqa: F811
    env = {**_env(store.url(2)), "OTEL_SDK_DISABLED": "false"}
    with _launched(postgres, "provisa_cached_reads_traced", env=env) as boot:
        name, _, fields = READS["two roots"]
        query = _cached(name)

        def signals() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            time.sleep(1.5)  # the adapter's are written by the thread that tends it
            with _connect(boot) as sock:
                seen = json.loads(_send(sock, "GET", "/test/signals", b"", {}).body)
            return seen["spans"][0]["attrs"], seen["counted"][-fields:]

        _ask(boot, query)
        _ask(boot, query, **_PYTHONS)
        pythons, pythons_counted = signals()
        _hit(boot, query)
        facts, counted = signals()
        assert counted == pythons_counted
        assert {c["route"] for c in counted} == {"cache"}
        differ = {k for k in facts.keys() | pythons.keys() if facts.get(k) != pythons.get(k)}
        differ.discard("net.peer.port")
        assert all(k.startswith("stage.") or k == "graphql.field" for k in differ), differ
        for attrs in (facts, pythons):
            assert attrs["db.row_count"] > 0, attrs
            assert attrs["stage.cache.ms"] >= 0 and attrs["stage.encode.ms"] >= 0, attrs


def _certified(where: Path) -> ssl.SSLContext:
    """A server's context for 127.0.0.1, and in ``where`` the authority that signed for it."""
    key, authority_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    now = datetime.datetime.now(datetime.UTC)

    def signed(named: str, of: Any, more: x509.ExtensionType) -> bytes:
        names = [
            x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)])
            for n in (named, "authority")
        ]
        builder = x509.CertificateBuilder().subject_name(names[0]).issuer_name(names[1])
        builder = builder.public_key(of.public_key()).serial_number(x509.random_serial_number())
        builder = builder.not_valid_before(now - datetime.timedelta(days=1))
        builder = builder.not_valid_after(now + datetime.timedelta(days=1))
        builder = builder.add_extension(more, critical=False)
        return builder.sign(authority_key, hashes.SHA256()).public_bytes(Encoding.PEM)

    (where / "authority.pem").write_bytes(
        signed("authority", authority_key, x509.BasicConstraints(ca=True, path_length=None))
    )
    address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
    (where / "redis.pem").write_bytes(
        signed("redis", key, x509.SubjectAlternativeName([address]))
        + key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(where / "redis.pem")
    return context


def test_a_cache_reached_over_tls_answers_alike(postgres, tmp_path):  # noqa: F811
    """Its certificate is checked against the authorities redis-py trusts."""
    held = ServedRedis(_certified(tmp_path))
    env = {**_env(held.url()), "SSL_CERT_FILE": str(tmp_path / "authority.pem")}
    try:
        with _launched(postgres, "provisa_cached_reads_tls", env=env) as boot:
            query = _cached(READS["rows"][0])
            answer = _hit(boot, query)
            assert _aged(answer)[0] == _aged(_ask(boot, query, **_PYTHONS))[0]
    finally:
        held.stop()


# -- what the federation engine reads -------------------------------------------------------------


class _Shipping(BaseHTTPRequestHandler):
    """An API on this machine: its specification, every shipment and parcel, a carrier's quotes, a
    dock."""

    #: The reads it was asked for, and what it does now in place of answering as it did.
    asked: list[str] = []
    down = False
    quotes = [{"id": 7, "price": 12}]
    parcels = [{"id": 1, "weight": 4}]

    SHIPMENTS = [{"id": 1, "carrier": "Ace"}, {"id": 2, "carrier": "Bolt"}]

    def do_GET(self) -> None:
        asked = urllib.parse.urlsplit(self.path)
        given = urllib.parse.parse_qs(asked.query)
        docks = [{"id": 1, "berth": "North"}, {"id": 2, "berth": "South"}]
        answers: dict[str, Any] = {
            "/openapi.json": _SPEC,
            "/shipments": self.SHIPMENTS,
            "/docks": [d for d in docks if "ids" not in given or str(d["id"]) in given["ids"]],
            "/quotes": self.quotes,
            "/parcels": self.parcels,
        }
        body = json.dumps(answers[asked.path]).encode()
        if asked.path != "/openapi.json":
            self.asked.append(self.path)
        self.send_response(503 if self.down else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        """Nothing: the test says what was asked."""


def _operation(name: str, columns: dict[str, str], *parameters: dict[str, Any]) -> dict[str, Any]:
    properties = {c: {"type": kind} for c, kind in columns.items()}
    rows = {"type": "array", "items": {"type": "object", "properties": properties}}
    return {
        "get": {
            "operationId": name,
            "parameters": [{"in": "query", **given} for given in parameters],
            "responses": {
                "200": {"description": "Rows.", "content": {"application/json": {"schema": rows}}}
            },
        }
    }


_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Shipping", "version": "1"},
    "paths": {
        "/shipments": _operation("shipments", {"id": "integer", "carrier": "string"}),
        "/docks": _operation(
            "docks",
            {"id": "integer", "berth": "string"},
            {"name": "ids", "schema": {"type": "array", "items": {"type": "integer"}}},
        ),
        "/parcels": _operation("parcels", {"id": "integer", "weight": "integer"}),
        "/quotes": _operation(
            "quotes",
            {"id": "integer", "price": "integer"},
            {"name": "carrier", "required": True, "schema": {"type": "string"}},
        ),
    },
}
_READERS = ["org_admin", "analyst", "masked"]


def _docks_by_key() -> dict[str, Any]:
    """How the docks' rows are fetched by key, as their source's registration keeps it."""
    from provisa.api_source.openapi_endpoint import table_key_fetches
    from provisa.openapi.mapper import parse_spec

    (docks,) = [q for q in parse_spec(_SPEC)[0] if q.operation_id == "docks"]
    columns = [{"name": "id", "type": "integer"}, {"name": "berth", "type": "string"}]
    return table_key_fetches(_SPEC, docks, columns)


def _read_by(source: str, name: str, columns: dict[str, str], **more: Any) -> dict[str, Any]:
    """A table whose text columns the ``masked`` role reads masked."""
    hidden = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": "***"}},
    ]
    described = [
        {
            "name": column,
            "data_type": kind,
            "visible_to": _READERS,
            "is_primary_key": column == "id",
            **({"masks": hidden} if kind == "varchar" else {}),
        }
        for column, kind in columns.items()
    ]
    schema = "default" if source == "shipping" else "public"
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": schema,
        "table": name,
        "columns": described,
        **more,
    }


_ZONES_TABLE = """;
CREATE TABLE public.zones (id integer PRIMARY KEY, borough text);
INSERT INTO public.zones VALUES (1, 'Bronx'), (2, 'Queens');
CREATE TABLE public.hubs (id integer PRIMARY KEY, city text);
INSERT INTO public.hubs VALUES (1, 'Albany'), (2, 'Buffalo');
CREATE TABLE public.yards (id integer PRIMARY KEY, name text);
INSERT INTO public.yards VALUES (1, 'Upper'), (2, 'Lower')
"""


def _stored_view_built(boot: WorkerBoot) -> None:
    """REQ-1922: a materialized view is read from its stored rows alone, so it is read once its
    first build, which the first read asks for, has finished."""
    deadline = time.monotonic() + 60
    while (answer := _ask(boot, FEDERATED["a stored view"], **_PYTHONS)).status != 200:
        assert b"data.view_not_built" in answer.body, answer
        assert time.monotonic() < deadline, answer
        time.sleep(0.2)


@pytest.fixture(scope="module")
def federated(postgres, store):  # noqa: F811
    """A server whose reads the engine answers, of three PostgreSQL sources and an API."""
    shipping = ThreadingHTTPServer(("127.0.0.1", 0), _Shipping)
    threading.Thread(target=shipping.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{shipping.server_port}"
    database = "provisa_cached_federated"
    (sales,) = _config("127.0.0.1", postgres.port, database)["sources"]
    quotes = _read_by(
        "shipping",
        "quotes",
        {"id": "integer", "price": "integer"},
        pagination={"type": "page_number", "page_size": 3, "max_pages": 1},
    )
    quotes["columns"].append(
        {
            "name": "_nf_carrier",
            "data_type": "varchar",
            "visible_to": _READERS,
            "native_filter_type": "query_param",
            "native_filter_required": True,
        }
    )
    tables = [
        _read_by(
            "fares-pg", "zones", {"id": "integer", "borough": "varchar"}, replicate=0, cache_ttl=300
        ),
        _read_by("fares-pg", "hubs", {"id": "integer", "city": "varchar"}, hot=True),
        _read_by("limited-pg", "yards", {"id": "integer", "name": "varchar"}),
        _read_by("shipping", "shipments", {"id": "integer", "carrier": "varchar"}),
        _read_by(
            "shipping",
            "docks",
            {"id": "integer", "berth": "varchar"},
            row_materialize=True,
            cache_ttl=300,
        ),
        _read_by("shipping", "parcels", {"id": "integer", "weight": "integer"}, cache_ttl=1),
        quotes,
    ]
    try:
        with _launched(
            postgres,
            database,
            env=_env(store.url(4)),
            setup=_TRIPS_TABLE + _ZONES_TABLE,
            tables=tuple(tables),
            sources=[
                sales,
                {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"},
                {
                    **sales,
                    "id": "limited-pg",
                    "max_live_concurrency": 4,
                    "federation_hints": {"join": "broadcast"},
                },
                {
                    "id": "shipping",
                    "type": "openapi",
                    "path": f"{base}/openapi.json",
                    "base_url": base,
                    "cache_ttl": 300,
                    "mapping": {"tables": {"docks": {"by_keys": _docks_by_key()}}},
                },
            ],
            relationships=[
                {
                    "id": f"orders-{target}",
                    "source_table_id": "orders",
                    "target_table_id": target,
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": name,
                }
                for target, name in (
                    ("trips", "trip"),
                    ("zones", "zone"),
                    ("hubs", "hub"),
                    ("shipments", "shipment"),
                    ("docks", "dock"),
                    ("yards", "yard"),
                )
            ],
            views=[
                {
                    "id": "carried",
                    "domain_id": "sales",
                    "materialize": True,
                    "sql": "SELECT o.id, o.region, t.fare FROM sales.orders AS o "
                    "JOIN sales.trips AS t ON t.id = o.id",
                    "columns": [
                        {"name": "id", "data_type": "integer", "visible_to": _READERS},
                        {"name": "region", "data_type": "varchar", "visible_to": _READERS},
                        {"name": "fare", "data_type": "decimal(10,2)", "visible_to": _READERS},
                    ],
                }
            ],
            rls_rules=[
                {
                    "description": "Test rule.",
                    "table_id": table,
                    "role_id": "masked",
                    "filter": "id < 2",
                }
                # REQ-1922: the stored view's own too, as its sources' row rules are not its readers'.
                for table in (
                    "orders",
                    "trips",
                    "zones",
                    "hubs",
                    "shipments",
                    "docks",
                    "yards",
                    "view_carried",
                )
            ],
        ) as boot:
            _stored_view_built(boot)
            yield boot
    finally:
        shipping.shutdown()
        shipping.server_close()


ORDERED = "order_by: {id: asc}"
#: A read of each kind the engine answers.
FEDERATED = {
    "two sources joined": "{ s__orders(%s) { id region trip { id fare zone } } }" % ORDERED,
    "a replica": "{ zones(%s) { id borough } }" % ORDERED,
    "a replica joined to a source": "{ s__orders(%s) { id zone { borough } } }" % ORDERED,
    "a hot table joined to a source": "{ s__orders(%s) { id hub { city } } }" % ORDERED,
    "a landed table": "{ s__shipments(%s) { id carrier } }" % ORDERED,
    "a landed table joined to a source": "{ s__orders(%s) { id shipment { carrier } } }" % ORDERED,
    "rows replicated by key": "{ s__docks(where: {id: {eq: 1}}) { id berth } }",
    "rows replicated by key joined to a source": (
        "{ s__orders(where: {id: {eq: 1}}) { id dock { berth } } }"
    ),
    "a source of few connections and an operator's hints": (
        "{ s__orders(%s) { id yard { name } } }" % ORDERED
    ),
    "a stored view": "{ s__viewCarried(%s) { id region fare } }" % ORDERED,
    "an API asked with a parameter": '{ s__quotes(carrier: "Ace") { id price } }',
}


@pytest.fixture(scope="module")
def federated_records(federated):
    return Records(federated)


@pytest.fixture
def _no_federated_answer(store):
    _emptied(store.url(4))


def test_a_direct_read_of_a_table_a_join_made_hot_stays_the_adapters(federated, federated_records):
    """REQ-236, REQ-2404: ``orders`` is held for the engine's joins, and a statement that reads it
    alone goes straight to its source: the adapter answers it, before a join and after it, and its
    record names no table held in memory."""
    query = "{ s__orders(%s) { id region } }" % ORDERED
    join = (
        "SELECT o.id, s.carrier FROM sales.orders o JOIN sales.shipments s ON s.id = o.id "
        "ORDER BY o.id"
    )
    _kept(federated, query)
    made_hot(federated, federated_records, join, {"orders"})
    _kept(federated, query)
    federated_records.settled()
    served = _state(federated)["served"]
    for _ in range(3):
        assert _ask(federated, query).status == 200
    assert _state(federated)["served"] == served + 3
    direct = federated_records.take(6)
    made_hot(federated, federated_records, join, {"orders"})  # held still
    assert _ask(federated, query).status == 200
    assert _state(federated)["served"] == served + 4
    direct += federated_records.take(2)
    assert {r["route"] for r in direct} == {"direct"}
    assert not [r for r in direct if "in_memory" in (r["data_age"] or {})]


@pytest.mark.usefixtures("_no_federated_answer")
@pytest.mark.parametrize("name", FEDERATED)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_of_the_engines_is_given_and_recorded_as_python_does(
    federated, federated_records, name, role
):
    query = _cached(FEDERATED[name])
    replicas = ["zones"] if name in ("a replica", "a replica joined to a source") else []
    held = ["hubs"] if name == "a hot table joined to a source" else []
    views = ["view_carried"] if name == "a stored view" else []
    _answered_as_python_does(
        federated, federated_records, query, None, 1, role, replicas, held, views
    )
    if role == "masked" and name != "an API asked with a parameter":
        (rows,) = json.loads(_ask(federated, query, role=role).body)["data"].values()
        assert [r["id"] for r in rows] == [1]  # its row filter
        assert "***" in json.dumps(rows)


@pytest.mark.usefixtures("_no_federated_answer")
@pytest.mark.parametrize("name", FEDERATED)
def test_a_cached_answer_of_the_engines_ends_with_its_time_and_its_tables(federated, store, name):
    """The entry keeps the time the request asked for, and once that time is over the adapter
    gives the request to Python. Its time is ended in the store, as Redis ends it, rather than
    waited for: an entry of a few seconds could end before ``_hit`` reached the adapter on a
    loaded runner."""
    query = FEDERATED[name].replace("{", "query @cached(ttl: 60) {", 1)
    whole = _hit(federated, query)
    held = redis.Redis.from_url(store.url(4))
    # The rows a landed table was read into are entries too, of their own time.
    metas = {key: json.loads(held.get(key)) for key in held.scan_iter("*:meta")}
    asked = [key for key, kept in metas.items() if kept["ttl"] == 60]
    assert len(asked) == 1, metas
    (meta,) = asked
    entry = meta.removesuffix(b":meta")
    assert 0 < held.pttl(entry) <= 60_000
    held.delete(entry, meta)
    again = _is_pythons(federated, query)
    assert ("x-provisa-cache", "MISS") in again.headers
    assert again.body == whole.body

    query = _cached(FEDERATED[name])
    _hit(federated, query)
    _invalidate(store.url(4))
    assert ("x-provisa-cache", "MISS") in _is_pythons(federated, query).headers


#: What an API does once its answer is cached.
_SINCE = {
    "is down": {"down": True},
    "has changed": {
        "quotes": [{"id": 8, "price": 99}],
        "parcels": [{"id": 2, "weight": 9}],
    },
    "has grown past its page limit": {
        "quotes": [{"id": i, "price": i} for i in range(5)],
        "parcels": [{"id": i, "weight": i} for i in range(5)],
    },
}


@pytest.mark.usefixtures("_no_federated_answer")
@pytest.mark.parametrize("by", ["python", "adapter"])
@pytest.mark.parametrize("since", _SINCE)
@pytest.mark.parametrize(
    "read",
    [FEDERATED["an API asked with a parameter"], "{ s__parcels(%s) { id weight } }" % ORDERED],
    ids=["asked with a parameter", "landed for a second"],
)
def test_a_cached_answer_asks_its_api_nothing(
    federated, federated_records, monkeypatch, read, since, by
):
    """REQ-1897: the kept answer is given before anything is routed or landed, by Python as by the
    adapter: whatever its API does since, the answer is the one kept and the API is not asked. Its
    record names the source it was read from."""
    query = read.replace("{", "query @cached(ttl: 120) {", 1)
    kept = _ask(federated, query, **_PYTHONS)
    assert ("x-provisa-cache", "MISS") in kept.headers, kept
    if by == "adapter":
        _hit(federated, query)
    time.sleep(1.2)  # what was landed for a second is due
    federated_records.settled()
    for name, value in _SINCE[since].items():
        monkeypatch.setattr(_Shipping, name, value)
    _Shipping.asked.clear()

    served = _state(federated)["served"]
    for _ in range(2):
        again = _ask(federated, query, **(_PYTHONS if by == "python" else {}))
        assert again.status == 200, again
        assert _aged(again)[0].body == kept.body
    assert _state(federated)["served"] == served + (2 if by == "adapter" else 0)
    assert _Shipping.asked == []
    for record in federated_records.take(4):
        assert record["route"] == "cache"
    federated_records.settled()


@pytest.mark.usefixtures("_no_federated_answer")
@pytest.mark.parametrize("name", FEDERATED)
def test_a_cached_answers_record_names_every_source_it_was_read_from(
    federated, federated_records, name
):
    """REQ-074: one read inline (a hot table, a few rows of an API) too."""
    query = _cached(FEDERATED[name])
    _ask(federated, query, **_PYTHONS)
    federated_records.settled()
    assert ("x-provisa-cache", "HIT") in _ask(federated, query, **_PYTHONS).headers
    (field, _request) = federated_records.take(2)
    of_orders = {"sales-pg"} if "s__orders" in query else set()
    of_fares = {"fares-pg"} if any(t in query for t in ("zone", "hub")) else set()
    of_yards = {"limited-pg"} if "yard" in query else set()
    of_shipping = {"shipping"} if any(t in query for t in ("shipment", "dock", "quotes")) else set()
    expected = of_orders | of_fares | of_yards | of_shipping
    assert expected <= set(field["sources"]), field


@pytest.mark.parametrize("by", ["python", "adapter"])
@pytest.mark.parametrize("name", ["a replica joined to a source", "a hot table joined to a source"])
def test_the_processors_time_a_cached_answer_of_the_engines_takes(federated, name, by, capsys):
    query = _cached(FEDERATED[name])
    _takes_the_adapter_under_a_millisecond(federated, name, query, None, by, capsys)


def _scratch(boot: WorkerBoot) -> list[str]:
    with _connect(boot) as sock:
        answer = _send(sock, "GET", "/test/scratch", b"", {})
    assert answer.status == 200, answer
    return json.loads(answer.body)


@pytest.mark.usefixtures("_no_federated_answer")
def test_no_answer_leaves_the_table_its_rows_were_landed_in(federated):
    """REQ-1986: more rows than the large-result threshold, of a table kept for no time, are
    landed for the one statement. A read the cache answers runs none, and lands none (REQ-1897)."""
    query = _cached(FEDERATED["an API asked with a parameter"].replace("Ace", "Landed"))
    _set(federated, redirect__threshold=0)
    try:
        said = [
            dict(_ask(federated, query, **_PYTHONS).headers)["x-provisa-cache"] for _ in range(4)
        ]
        assert said == ["MISS", "HIT", "HIT", "HIT"]
        assert federated.log_text().count("rows → scratch") == 1
        until = time.monotonic() + 20
        while (left := _scratch(federated)) and time.monotonic() < until:
            time.sleep(0.1)
        assert left == []
    finally:
        _set(federated, redirect__threshold=100_000)


def _plan(**held: Any) -> SimpleNamespace:
    names = kept_reads.MORE_THAN_A_READ
    # As the pipeline's plan (_pipeline._Plan): the replica facts alone judge it until its
    # residency says otherwise (REQ-2404).
    return SimpleNamespace(**{**dict.fromkeys(names, ()), "replicas_by_facts": (), **held})


@pytest.mark.parametrize("name", kept_reads.MORE_THAN_A_READ)
def test_what_says_only_how_the_rows_are_read_says_nothing_of_a_cached_answer(name):
    said = to_one_truncated("a") if name == "warnings" else "hot-table inline: hubs"
    plan = _plan(**{name: (said,)})
    if name == "replicas_read":
        # REQ-2404: replicas the facts alone judge are one statement's read, judged on each
        # request.
        plan.replicas_by_facts = tuple(SimpleNamespace(key=key) for key in plan.replicas_read)
        kept_reads.check_answer(plan, cached=False)
    else:
        with pytest.raises(kept_reads.Pythons):
            kept_reads.check_answer(plan, cached=False)
    of_the_run = {"pk_bounds", "live_caps", "session_hints", "scratch", "stored_views"}
    if name in of_the_run | {"optimizations"}:
        kept_reads.check_answer(plan, cached=True)
    else:
        with pytest.raises(kept_reads.Pythons):
            kept_reads.check_answer(plan, cached=True)


def test_replicas_more_than_the_facts_judge_keep_an_uncached_read_pythons():
    """REQ-2404: a replica kept elsewhere, gated on freshness or a probe, or landed row by row is
    not judged by the facts alone, so no kept read of it is made."""
    plan = _plan(replicas_read=("s.sch.orders",), replicas_by_facts=None)
    with pytest.raises(kept_reads.Pythons, match="more than the replica facts"):
        kept_reads.check_answer(plan, cached=False)


def test_a_replica_read_with_no_facts_to_judge_it_by_stays_pythons():
    """REQ-2404: it would be served at any age."""
    one, two = ("s", "sch", "orders"), ("s", "sch", "pets")
    for judged in ((), (one,), (one, two, ("s", "sch", "third"))):
        plan = _plan(
            replicas_read={one: None, two: None},
            replicas_by_facts=tuple(SimpleNamespace(key=key) for key in judged),
        )
        with pytest.raises(kept_reads.Pythons, match="were not asked of"):
            kept_reads.check_answer(plan, cached=False)


def test_only_the_warning_the_adapter_says_itself_leaves_a_read_kept():
    """REQ-860, REQ-2404: the old copy's warning is said on each request it is so for; any other
    is of the one answer. A cached answer has neither."""
    old = old_copy_warning(
        ("s", "sch", "orders"), datetime.datetime(2026, 12, 14, tzinfo=datetime.UTC)
    )
    kept_reads.check_answer(_plan(warnings=[old]), cached=False)
    for warnings, cached in (([old, to_one_truncated("a")], False), ([old], True)):
        with pytest.raises(kept_reads.Pythons, match="its plan has warnings"):
            kept_reads.check_answer(_plan(warnings=warnings), cached=cached)


def test_an_answer_a_materialized_view_gave_stays_pythons():
    plan = _plan(optimizations=("hot-table inline: hubs", "materialized view: carried (whole)"))
    with pytest.raises(kept_reads.Pythons, match="materialized view"):
        kept_reads.check_answer(plan, cached=True)
