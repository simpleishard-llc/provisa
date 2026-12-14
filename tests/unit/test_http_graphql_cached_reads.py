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
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psutil
import pytest
import redis
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from provisa.cache.store import RedisCacheStore
from tests.integration.worker_boot_harness import WorkerBoot
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    _TRIPS_COLUMNS,
    READS,
    Answer,
    Records,
    _ask,
    _connect,
    _launched,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _write,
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


@pytest.fixture(autouse=True)
def _nothing_cached(store):
    redis.Redis.from_url(store.url()).flushall()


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


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_is_given_and_recorded_as_python_does(server, records, name, role):
    query, variables, fields = READS[name]
    query = _cached(query)
    missed = _ask(server, query, variables, role=role)
    assert ("x-provisa-cache", "MISS") in missed.headers, missed
    pythons, _ = _aged(_ask(server, query, variables, role=role, **_PYTHONS))
    _hit(server, query, variables, role=role)
    records.settled()

    served = _state(server)["served"]
    ours, age = _aged(_ask(server, query, variables, role=role))
    assert _state(server)["served"] == served + 1
    assert ours == pythons
    assert ours.body == missed.body
    kept = records.take(fields + 1)
    _, pythons_age = _aged(_ask(server, query, variables, role=role, **_PYTHONS))
    assert 0 <= pythons_age - age <= 5
    expected = records.take(fields + 1)
    for rows, said in ((kept, age), (expected, pythons_age)):
        assert [r.pop("data_age") for r in rows[:-1]] == [{"cache_age_seconds": said}] * fields
        assert {r["route"] for r in rows[:-1]} == {"cache"}
    assert kept == expected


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
    expected = {"data": {"s__orders": [{"id": 1, "region": "***"}]}}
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
    assert json.loads(renamed.body) == {"data": {"mine": [{"id": 1}, {"id": 2}]}}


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


@pytest.mark.parametrize("by", ["python", "adapter"])
def test_the_processors_time_a_cached_answer_takes(server, by, capsys):
    query, variables = _TRIP
    _query_log(server, True)
    _hit(server, query, variables)
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 500 if by == "python" else 3000
    sent = {"X-Provisa-Role": "analyst", **(_PYTHONS if by == "python" else {})}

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
    assert _state(server)["served"] == served + (0 if by == "python" else count)
    each = cpu / count * 1000
    with capsys.disabled():
        print(
            f"\ncached trips_1 by {by}: {each:.3f} ms of CPU and "
            f"{took / count * 1000:.3f} ms a request"
        )
    assert by == "python" or each < 1.0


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
