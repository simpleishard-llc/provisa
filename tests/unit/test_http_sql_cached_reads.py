# Copyright (c) 2026 Kenneth Stott
# Canary: 0c5e8f7a-5d0b-4b43-9d5e-2f3a7f1f6c1d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/sql`` read the response cache answers is answered by the compiled HTTP
adapter as Python answers it: the bytes, the headers, the rights and the audit record, for as long
as the cache holds it. As tests/unit/test_http_graphql_cached_reads.py does for GraphQL."""

# Requirements: REQ-2404, REQ-1867, REQ-544, REQ-2171, REQ-1682, REQ-1159, REQ-1679, REQ-2002

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from weakref import WeakKeyDictionary

import pytest
import redis

from provisa.cache import encoded
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    Answer,
    Records,
    _connect,
    _launched,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_cached_reads import (
    _aged,
    _env,
    _invalidate,
    _nothing_cached,  # noqa: F401 -- a fixture
    store,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_sql_adapter import (
    _SETUP,
    _TABLES,
    READS,
    _ask,
    _ids,
    _role,
    _rule,
    _sent,
)


class _Embeds(BaseHTTPRequestHandler):
    """An embedding server: a text's vector is its length, 1.5 and 0."""

    def _say(self, answer: dict[str, Any]) -> None:
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 -- the base class's name
        self._say({"models": [{"name": "mini", "digest": "d1"}]})

    def do_POST(self) -> None:  # noqa: N802 -- the base class's name
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._say({"embeddings": [[float(len(t)), 1.5, 0.0] for t in asked["input"]]})

    def log_message(self, *_args: Any) -> None:
        pass


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    embeds = ThreadingHTTPServer(("127.0.0.1", 0), _Embeds)
    threading.Thread(target=embeds.serve_forever, daemon=True).start()
    mini = {
        "id": "mini",
        "provider": "ollama",
        "dimensions": 3,
        "base_url": f"http://127.0.0.1:{embeds.server_port}",
    }
    with _launched(
        postgres,
        "provisa_cached_sql",
        setup=_SETUP,
        tables=_TABLES,
        env=_env(store.url(4)),
        vector_models=[mini],
    ) as boot:
        yield boot
    embeds.shutdown()


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _cached(sql: str, ttl: int | None = None) -> str:
    """``sql`` asking for the response cache."""
    asked = "cache=true" if ttl is None else f"cache=true cache_ttl={ttl}"
    return f"-- @provisa {asked}\n{sql}"


def _hit(boot: WorkerBoot, *asked: Any, ask: Any = _ask, **how: Any) -> Answer:
    """The adapter's answer to a request, once the cache has given Python one like it."""
    before = _state(boot)["served"]
    answer = None
    for _ in range(5):
        answer = ask(boot, *asked, **how)
        assert answer.status == 200, answer
        if _state(boot)["served"] > before:
            return answer
    raise AssertionError(f"no read was kept: {_state(boot)}, {answer}")


def _is_pythons(boot: WorkerBoot, *asked: Any, ask: Any = _ask, **how: Any) -> Answer:
    served = _state(boot)["served"]
    answer = ask(boot, *asked, **how)
    assert _state(boot)["served"] == served, answer.headers
    return answer


def _said(answer: Answer) -> str:
    return dict(answer.headers)["x-provisa-cache"]


@pytest.mark.parametrize("name", [n for n in READS if n != "a join"])
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_is_given_and_recorded_as_python_does(server, records, name, role):
    sql, params = READS[name]
    sql = _cached(sql)
    _query_log(server, True)
    missed = _ask(server, sql, params, role=role)
    assert _said(missed) == "MISS", missed
    pythons, _ = _aged(_ask(server, sql, params, role=role, **_PYTHONS))
    _hit(server, sql, params, role=role)
    records.settled()

    served = _state(server)["served"]
    ours, age = _aged(_ask(server, sql, params, role=role))
    assert _state(server)["served"] == served + 1
    assert ours == pythons
    assert ours.body == missed.body
    kept = records.take(1)
    _, pythons_age = _aged(_ask(server, sql, params, role=role, **_PYTHONS))
    assert 0 <= pythons_age - age <= 5
    expected = records.take(1)
    for (row,), said in ((kept, age), (expected, pythons_age)):
        assert row["route"] == "cache"
        assert row["row_count"] == len(json.loads(ours.body)["data"]["sql"])
        assert row["data_age"].pop("cache_age_seconds") == said
    assert kept == expected


def test_a_cached_answers_record_names_what_its_entry_was_read_from(server, records, store):  # noqa: F811
    sql = _cached(READS["rows"][0])
    _ask(server, sql)
    held = redis.Redis.from_url(store.url(4))
    built = {"source": "s", "schema": "a", "table": "t", "built_at": "2026-01-02T03:04:05+00:00"}
    (key,) = held.scan_iter("*:meta")
    reads = [{"region": "eu", "replicas": [built], "views": [], "in_memory": []}]
    held.set(key, json.dumps({**json.loads(held.get(key)), "reads": reads}), keepttl=True)
    _hit(server, sql)
    records.settled()
    for how in ({}, _PYTHONS):
        _ask(server, sql, **how)
        (row,) = records.take(1)
        row["data_age"].pop("cache_age_seconds")
        assert row["data_age"] == {"cached_region": "eu", "replicas": [built]}


def test_a_page_of_another_origin_reads_the_cached_answer(server):
    sql = _cached(READS["rows"][0])
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    _ask(server, sql, **origin)
    pythons, _ = _aged(_ask(server, sql, **origin, **_PYTHONS))
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _aged(_hit(server, sql, **origin))[0] == pythons


def test_only_a_request_that_asks_for_the_cache_is_answered_by_it(server):
    sql, _ = READS["rows"]
    _hit(server, _cached(sql))
    for _ in range(4):
        assert _said(_ask(server, sql)) == "MISS"


def test_a_cached_answer_is_the_roles_own(server):
    sql = _cached("SELECT id, region FROM sales.orders ORDER BY id")
    _hit(server, sql)
    masked = _is_pythons(server, sql, role="masked")
    assert _said(masked) == "MISS"
    for answer in (masked, _hit(server, sql, role="masked")):
        assert json.loads(answer.body)["data"]["sql"] == [{"id": 1, "region": "***"}]


def test_each_value_is_an_answer_of_its_own(server):
    sql = _cached("SELECT id FROM sales.orders WHERE id >= $1 ORDER BY id")
    for value, ids in ((1, [1, 2]), (2, [2]), (7, [])):
        for _ in range(4):
            assert _ids(_ask(server, sql, [value])) == ids


def test_a_cached_answer_is_in_the_decimal_form_in_force(server):
    """REQ-2171: an answer kept under one form is never given under the other."""
    sql = _cached("SELECT fare FROM sales.trips WHERE id = 1")
    try:
        for exact in (False, True, False, True):
            _set(server, responses__exact_decimals=exact)
            expected = b'"fare":"17.70"' if exact else b'"fare":17.70'
            assert expected in _is_pythons(server, sql).body, exact
            assert expected in _hit(server, sql).body, exact
    finally:
        _set(server, responses__exact_decimals=None)


def test_an_answer_past_its_time_is_read_again(server):
    sql = _cached("SELECT id FROM sales.orders ORDER BY id", ttl=3)
    _hit(server, sql)
    time.sleep(3.2)
    assert _said(_is_pythons(server, sql)) == "MISS"
    assert _aged(_hit(server, sql))[1] <= 2


def test_an_answer_whose_table_changed_is_read_again(server, store):  # noqa: F811
    sql = _cached(READS["rows"][0])
    _hit(server, sql)
    _invalidate(store.url(4))
    assert _said(_is_pythons(server, sql)) == "MISS"


@pytest.mark.parametrize("gone", ["", ":meta", ":enc"], ids=["entry", "meta", "encoded"])
def test_an_answer_the_store_keeps_in_part_is_pythons(server, store, gone):  # noqa: F811
    """As Python finds it: without its entry or its meta it is a miss; without its encoded form
    it is encoded from the entry, and kept again."""
    sql = _cached(READS["rows"][0])
    whole = _hit(server, sql)
    client = redis.Redis.from_url(store.url(4))
    (meta,) = client.scan_iter("*:meta")
    client.delete(meta.decode().removesuffix(":meta") + gone)
    again = _is_pythons(server, sql)
    assert _said(again) == ("HIT" if gone == ":enc" else "MISS")
    assert again.body == whole.body
    assert _hit(server, sql).body == whole.body


def test_an_answer_too_large_to_be_kept_encoded_is_never_kept(server):
    sql = _cached(f"SELECT repeat('x', {encoded.MAX_ENCODED_BYTES}) AS wide")
    first = _ask(server, sql)
    assert (first.status, _said(first)) == (200, "MISS"), first.headers
    kept = _state(server)["kept"]
    for _ in range(3):
        again = _is_pythons(server, sql)
        assert (_said(again), again.body) == ("HIT", first.body)
    assert _state(server)["kept"] == kept


def test_a_repeat_of_embedded_rows_answers_what_the_first_did(server):
    """REQ-2002: what is kept is the answer, its texts embedded; another statement that reads the
    texts themselves under the same name is another answer. Every repeat is Python's."""
    vectors = _cached("SELECT id, embed('mini', region) AS vec FROM sales.orders ORDER BY id")
    texts = _cached("SELECT id, region AS vec FROM sales.orders ORDER BY id")
    expected = {
        vectors: [{"id": 1, "vec": [4, 1.5, 0]}, {"id": 2, "vec": [4, 1.5, 0]}],
        texts: [{"id": 1, "vec": "east"}, {"id": 2, "vec": "west"}],
    }
    firsts = {sql: _ask(server, sql) for sql in expected}
    for sql, rows in expected.items():
        assert _said(firsts[sql]) == "MISS"
        assert json.loads(firsts[sql].body)["data"]["sql"] == rows
        for how in ({}, _PYTHONS, {}, {}):
            again = _is_pythons(server, sql, **how) if sql == vectors else _ask(server, sql, **how)
            assert (_said(again), again.body) == ("HIT", firsts[sql].body)


# -- callers whose answers are their own ----------------------------------------------------------

_COMMANDS = {
    "a command under a row rule": (
        "SELECT b.id FROM badges() b WHERE b.id > 0 ORDER BY b.id",
        {
            "name": "badges",
            "function_name": "badges",
            "arguments": [],
            "binding": {"callable": "tests.kept_reads_commands:badges"},
            "output_columns": [
                {"name": "id", "type": "integer"},
                {"name": "owner", "type": "text"},
            ],
        },
    ),
    "a relation argument": (
        "SELECT e.id FROM echoed('SELECT id FROM sales.kinds') e WHERE e.id > 0 ORDER BY e.id",
        {
            "name": "echoed",
            "function_name": "echoed",
            "arguments": [
                {
                    "name": "given",
                    "type": "text",
                    "arg_kind": "result_set",
                    "columns": [{"name": "id", "type": "integer"}],
                }
            ],
            "binding": {"callable": "tests.kept_reads_commands:echoed"},
            "output_columns": [{"name": "id", "type": "integer"}],
        },
    ),
}


@contextmanager
def _of_callers(postgres, url: str, database: str, workers: int) -> Iterator[WorkerBoot]:  # noqa: F811
    """A server whose callers sign in, and whose roles' rows are the caller's own."""
    given = {
        "description": "Test command.",
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "python",
        "source_id": "",
        "returns": "",
        "visible_to": ["owner"],
    }
    whose = "owner = current_setting('provisa.user_id')"
    with _launched(
        postgres,
        database,
        setup=_SETUP,
        tables=_TABLES,
        auth=_AUTH,
        env={
            **_env(url),
            "PROVISA_CONFIG_RELOAD_INTERVAL": "600",
            "PROVISA_COMMANDS_ALLOW_HOST_CODE": "true",  # REQ-2134: the commands are Python's
        },
        workers=workers,
        roles=[
            _role("owner", capabilities=["query_development", "command_execution"]),
            _role("member", session_vars={"team": "7"}),
        ],
        rls_rules=[
            _rule("owner", whose),
            _rule("member", "team = CAST(current_setting('provisa.team') AS INTEGER)"),
            {
                "description": "Test rule.",
                "action_name": "badges",
                "role_id": "owner",
                "filter": whose,
            },
        ],
        functions=[{**given, **command} for _sql, command in _COMMANDS.values()],
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def secured(postgres, store):  # noqa: F811
    with _of_callers(postgres, store.url(5), "provisa_cached_sql_secured", 1) as boot:
        yield boot


@pytest.fixture(scope="module")
def secured_pair(postgres, store):  # noqa: F811
    """The same, by two workers."""
    with _of_callers(postgres, store.url(7), "provisa_cached_sql_pair", 2) as boot:
        yield boot


#: By the server itself, not its database's name: a worker that comes back to this file starts another
#: server on the same name, and a sign-in to the first is none of the second's.
_callers: WeakKeyDictionary[WorkerBoot, dict[str, dict[str, str]]] = WeakKeyDictionary()


def _owners(boot: WorkerBoot) -> list[tuple[dict[str, str], list[int]]]:
    """Two callers of one role, each with the ids of its own rows of ``kinds``."""
    if boot not in _callers:
        _callers[boot] = {n: _signed_in(boot, n, "owner") for n in ("alice", "bob")}
    held = _callers[boot]
    return [(held["alice"], [1, 3]), (held["bob"], [2])]


@contextmanager
def _to_each_worker(boot: WorkerBoot) -> Iterator[list[socket.socket]]:
    """A connection to each of the server's workers."""
    held: dict[int, socket.socket] = {}
    deadline = time.monotonic() + 60
    try:
        while len(held) < boot.workers:
            assert time.monotonic() < deadline, f"{len(held)} workers answered"
            sock = _connect(boot)
            pid = json.loads(_send(sock, "GET", "/test/state", b"", {}).body)["pid"]
            if pid in held:
                sock.close()  # one worker may accept many in a row
            else:
                held[pid] = sock
        yield list(held.values())
    finally:
        for sock in held.values():
            sock.close()


_CALLS = {
    **{name: sql for name, (sql, _command) in _COMMANDS.items()},
    "a command beside its source's table": (
        "SELECT p.id FROM sales.parcels p WHERE p.id IN (SELECT b.id FROM badges() b) ORDER BY p.id"
    ),
}


@pytest.mark.parametrize("cached", [True, False], ids=["cached", "not cached"])
@pytest.mark.parametrize("name", _CALLS)
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_one_callers_command_rows_are_never_anothers(request, workers, name, cached):
    """REQ-1679, REQ-1159: a command's rows are filtered, and its relation argument read, as the
    caller, while the statement is prepared: no text of it says whose they are."""
    boot = request.getfixturevalue(workers)
    sql = _CALLS[name]
    body = _sent(_cached(sql) if cached else sql, None, {})
    owners = _owners(boot)
    with _to_each_worker(boot) as sockets:
        said = []
        for sock in sockets:
            for who, ids in owners:
                for _ in range(3):
                    sent = {"X-Provisa-Role": "owner", **who}
                    answer = _send(sock, "POST", "/data/sql", body, sent)
                    assert answer.status == 200, answer
                    assert _ids(answer) == ids
                    said.append(_said(answer))
        repeats = "HIT" if cached else "MISS"
        first, others = ["MISS", repeats, repeats], [repeats] * 6 * (boot.workers - 1)
        assert " ".join(said) == " ".join(first * len(owners) + others)
        for sock in sockets:
            assert _reads_kept(sock, body, owners) == 0


def test_a_plan_not_shared_between_callers_is_refused_by_name():
    """Whether its rows were the cache's or its source's, and however many records it owes."""
    from provisa.api import http_sql, kept_reads
    from provisa.transpiler.router import Route
    from tests.helpers import stand_in_plan

    own = "its answer is its caller's own"
    for shared, why in ((False, own), (True, None)):
        plan = stand_in_plan(route=Route.CACHE, cache_hit=(None, object()), shared=shared)
        if why is None:
            http_sql._check_hit(plan)
            continue
        with pytest.raises(kept_reads.Pythons, match=why):
            http_sql._check_hit(plan)
        with pytest.raises(kept_reads.Pythons, match=why):
            http_sql._check_plan(stand_in_plan(route=Route.DIRECT, shared=False), None, None)


def _reads_kept(sock: socket.socket, body: bytes, owners: list[Any]) -> int:
    """How many of the callers' next requests the adapter itself answers."""

    def served() -> int:
        return json.loads(_send(sock, "GET", "/test/state", b"", {}).body)["served"]

    before = served()
    for who, ids in owners:
        answer = _send(sock, "POST", "/data/sql", body, {"X-Provisa-Role": "owner", **who})
        assert _ids(answer) == ids
    return served() - before


def test_one_callers_cached_answer_is_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are. Each repeats the same request, so
    each is answered from the cache; no answer of either is ever the adapter's to give."""
    sql = _cached("SELECT id FROM sales.kinds ORDER BY id")
    owners = _owners(secured)
    served = _state(secured)["served"]
    said = []
    for _ in range(6):
        for who, ids in owners:
            answer = _ask(secured, sql, role="owner", **who)
            assert _ids(answer) == ids
            said.append(_said(answer))
    assert said[-2:] == ["HIT", "HIT"]
    assert _state(secured)["served"] == served


def test_one_callers_attribute_never_decides_anothers_cached_answer(secured):
    sql = _cached("SELECT id FROM sales.kinds ORDER BY id")
    plain = _signed_in(secured, "cached-plain", "member")
    _write(
        secured,
        "INSERT INTO user_attributes (user_id, name, value) VALUES ('cached-other', 'team', '8')",
    )
    other = _signed_in(secured, "cached-other", "member")
    _until(lambda: _ids(_ask(secured, sql, role="member", **other, **_PYTHONS)) == [2, 3])
    for _ in range(6):
        for who, ids in ((plain, [1]), (other, [2, 3])):
            assert _ids(_ask(secured, sql, role="member", **who)) == ids


def test_the_session_a_statement_itself_names_is_its_callers(secured):
    """The statement reads the caller's own value, and the role's rows are everyone's."""
    sql = _cached("SELECT id, current_setting('provisa.user_id') AS me FROM sales.kinds LIMIT 1")
    callers = [(name, _signed_in(secured, name, "analyst")) for name in ("reads-a", "reads-b")]
    for _ in range(5):
        for name, who in callers:
            answer = _ask(secured, sql, **who)
            assert answer.status == 200, answer
            assert json.loads(answer.body)["data"]["sql"][0]["me"] == name


def test_a_signed_in_callers_cached_answer_ends_with_their_grant(secured):
    sql = _cached(READS["rows"][0])
    who = _signed_in(secured, "cached-sql-reader", "analyst")
    deadline = time.monotonic() + 30
    served = _state(secured)["served"]
    while _state(secured)["served"] == served:
        answer = _ask(secured, sql, **who)
        assert time.monotonic() < deadline, answer
    assert _aged(answer)[0] == _aged(_ask(secured, sql, **who, **_PYTHONS))[0]
    _write(secured, "DELETE FROM user_role_assignments WHERE user_id = 'cached-sql-reader'")
    saved = time.monotonic()
    while (began := time.monotonic()) and _ask(secured, sql, **who).status == 200:
        assert began - saved < 5  # REQ-2404
    assert _ask(secured, sql, **who).status in (401, 403)


# -- spans and metrics ----------------------------------------------------------------------------


def test_a_cached_answers_span_and_metrics_are_pythons(postgres, store):  # noqa: F811
    env = {**_env(store.url(6)), "OTEL_SDK_DISABLED": "false"}
    with _launched(postgres, "provisa_cached_sql_traced", env=env) as boot:
        sql = _cached(READS["rows"][0])

        def signals() -> tuple[dict[str, Any], int, dict[str, Any]]:
            time.sleep(1.5)  # the adapter's are written by the thread that tends it
            with _connect(boot) as sock:
                path = "/test/signals?path=/data/sql"
                seen = json.loads(_send(sock, "GET", path, b"", {}).body)
            return seen["spans"][0], len(seen["counted"]), seen["counted"][-1]

        _ask(boot, sql)
        # The first finds the answer and encodes it; the next is given that, as the adapter is.
        for _ in range(2):
            _ask(boot, sql, **_PYTHONS)
        pythons, _, pythons_counted = signals()
        _hit(boot, sql)
        _, before, _ = signals()
        _ask(boot, sql)
        ours, after, counted = signals()
        assert after == before + 1
        assert counted == pythons_counted
        assert counted["route"] == "cache"
        assert ours["org"] == pythons["org"] == "default"
        facts, expected = ours["attrs"], pythons["attrs"]
        assert facts["cache.hit"] is expected["cache.hit"] is True
        differ = {k for k in facts.keys() | expected.keys() if facts.get(k) != expected.get(k)}
        differ.discard("net.peer.port")
        assert all(k.startswith("stage.") for k in differ), differ
        assert facts["db.row_count"] == expected["db.row_count"] > 0
        assert facts["stage.cache.ms"] >= 0
