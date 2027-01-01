# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9d6c3e-2f71-4a58-8e4d-7c1a5f93b2e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-203, REQ-204, REQ-2404: in a deployment with an approval hook, the compiled HTTP adapter keeps
every read the hook does not cover, and the hook is never asked for one; a read it covers -- of a
flagged table or of a table of a flagged source, directly, through a view or through a relationship,
the response cache's answers included -- is Python's, and the hook is asked for it on every
request. A change of a flag, of the hook's scope or of the hook itself, made while requests run,
holds for every request that begins after it. The server and the way a request is sent both ways
are ``test_http_graphql_adapter``'s; the hook is a webhook this test serves."""

# Requirements: REQ-203, REQ-204, REQ-1574, REQ-2404

from __future__ import annotations

import itertools
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import psutil
import pytest
import redis

from provisa.core import source_indexes
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _PARCELS_COLUMNS,
    _PARCELS_TABLE,
    _PYTHONS,
    _TRIPS_TABLE,
    _ask,
    _connect,
    _kept,
    _launched,
    _send,
    _state,
    _stays_kept,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_windowed_views import _cached, _field
from tests.unit.table_version import VERSIONS_QUERY, version_in

_SEEN = ["org_admin", "analyst", "masked"]
_FARES = "fares-pg"
#: Read by the hook's filter: parcel 1 alone.
_FIRST = "id < 2"

#: A table the hook is asked for, on the source ``trips`` is read from.
_PARCELS = {
    "source_id": _FARES,
    "domain_id": "sales",
    "schema": "public",
    "table": "parcels",
    "approval_hook": True,
    "columns": [
        {"name": n, "data_type": t, "visible_to": _SEEN, "is_primary_key": n == "id"}
        for n, t in _PARCELS_COLUMNS.items()
    ],
}
#: A view of it.
_VIEWS = [
    {
        "id": "parcel_ids",
        "domain_id": "sales",
        "sql": 'SELECT id FROM "sales"."parcels"',
        "columns": [{"name": "id", "data_type": "integer", "visible_to": _SEEN}],
    }
]
#: A trip's parcel, read in the trip's statement.
_RELATIONSHIPS = [
    {
        "id": "trip-parcel",
        "source_table_id": "trips",
        "target_table_id": "parcels",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "graphql_alias": "parcel",
    }
]

_TRIPS = "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) { id zone } }"
_TWO = {"n": 2}


class _Policy:
    """What the webhook answers, and what it was asked."""

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.delay_s = 0.0
        self.approve()

    def approve(self) -> None:
        self.answer: dict[str, Any] = {"approved": True, "reason": "ok"}
        self.delay_s = 0.0

    def deny(self) -> None:
        self.answer = {"approved": False, "reason": "not under this policy"}

    def narrow(self, predicate: str) -> None:
        self.answer = {"approved": True, "reason": "ok", "additional_filter": predicate}

    def slow(self, delay_s: float) -> None:
        self.delay_s = delay_s


@pytest.fixture(scope="module")
def served_policy():
    policy = _Policy()

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # a connection stays open for the next question

        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            policy.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            time.sleep(policy.delay_s)
            answer = json.dumps(policy.answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Provisa-Question-Id", self.headers["X-Provisa-Question-Id"])
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    policy.url = f"http://127.0.0.1:{httpd.server_address[1]}/evaluate"
    yield policy
    httpd.shutdown()


def _hook(url: str, **more: Any) -> dict[str, Any]:
    """The ``auth.approval_hook`` block of a webhook at ``url``."""
    return {"type": "webhook", "url": url, "timeout_ms": 1000, "fallback": "deny", **more}


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store, served_policy):  # noqa: F811
    # No scheduled read of the sources' indexes while these tests run: ``sales-pg``, which none of
    # them asks, would be dropped by it, and every kept read with it (REQ-2404).
    env = {
        "PROVISA_REDIS_EMBEDDED": "0",
        "REDIS_URL": store.url(),
        source_indexes.MINUTES_ENV: "1440",
    }
    with _launched(
        postgres,
        "provisa_hook_asks_flagged",
        env=env,
        setup=_TRIPS_TABLE + ";" + _PARCELS_TABLE,
        tables=(_PARCELS,),
        views=_VIEWS,
        relationships=_RELATIONSHIPS,
        auth={"provider": "none", "approval_hook": _hook(served_policy.url)},
    ) as boot:
        # A server of its own, its source at the stored default zone: its first save is of the
        # other name. A worker that leaves this module and comes back launches a new one.
        global _ZONES
        _ZONES = itertools.cycle(["Etc/UTC", "UTC"])
        yield boot


_RENEWED = iter(range(1, 1_000_000))


def _configure(boot: Any, block: dict[str, Any] | None) -> None:
    """The deployment's hook configured as ``block`` (None: none), in force once this returns:
    the model is built again by an editor's save."""
    with _connect(boot) as sock:
        sent = json.dumps(block).encode()
        assert _send(sock, "PUT", "/test/approval-hook", sent, {}).status == 200
    _save_a_change(boot)


@pytest.fixture
def policy(served_policy, server, store):
    """The webhook approving, nothing cached, and what it is asked for counted from here. A hook
    the test configured otherwise is replaced by a new one of the deployment's own: its breaker is
    not the last test's."""
    served_policy.approve()
    redis.Redis.from_url(store.url()).flushall()
    served_policy.asked.clear()
    yield served_policy
    served_policy.approve()
    _configure(server, _hook(served_policy.url, circuit_breaker_cooldown_s=30.0 + next(_RENEWED)))


def _save_source(boot: Any, flagged: bool) -> None:
    """Save ``trips``' source as an editor saves it: whether the hook is asked for every table of
    it. In force once this returns."""
    _admin(
        boot,
        "updateSourceAllowedDomains",
        f'sourceId: "{_FARES}", allowedDomains: [], approvalHook: {json.dumps(flagged)}',
    )


#: Two names of one time zone, in turn from the launched server's first save: its source is
#: stored at ``UTC``, so a save of ``UTC`` there builds nothing (REQ-1914).
_ZONES: Iterator[str]


def _save_a_change(boot: Any) -> None:
    """Save a change of ``trips``' source that changes no answer: the time zone of an off-peak
    window it does not have. A save of what is already stored builds nothing (REQ-1914); this one
    builds the model, which is in force once this returns."""
    _admin(
        boot,
        "updateSourceLoadProtection",
        f'sourceId: "{_FARES}", loadProtected: false, offPeakTz: "{next(_ZONES)}"',
    )


def _admin(boot: Any, mutation: str, arguments: str) -> None:
    """Make ``mutation`` as an editor does."""
    query = f"mutation {{ {mutation}({arguments}) {{ success message }} }}"
    with _connect(boot) as sock:
        answer = _send(
            sock,
            "POST",
            "/admin/graphql",
            json.dumps({"query": query}).encode(),
            {"X-Provisa-Role": "org_admin"},
        )
    assert answer.status == 200, answer
    assert json.loads(answer.body)["data"][mutation]["success"], answer


def _denied(answer: Any) -> bool:
    """Whether the hook's denial is the answer."""
    return answer.status == 403 and json.loads(answer.body)["code"] == "data.approval_denied"


def _ids(answer: Any, root: str) -> list[int]:
    assert answer.status == 200, answer
    return [row["id"] for row in json.loads(answer.body)["data"][root]]


def _covered(boot: Any) -> dict[str, tuple[str, str]]:
    """Each read the hook covers, and its root field."""
    view = _field(boot, "parcel_ids")
    return {
        "itself": ("{ parcels(order_by: {id: asc}) { id } }", "parcels"),
        "through a view": (f"{{ {view}(order_by: {{id: asc}}) {{ id }} }}", view),
        "through a relationship": ("{ trips(order_by: {id: asc}) { id parcel { id } } }", "trips"),
    }


def test_a_read_the_hook_does_not_cover_is_kept_and_it_is_never_asked(server, policy):
    pythons = _ask(server, _TRIPS, _TWO, **_PYTHONS)
    assert pythons.status == 200, pythons
    _stays_kept(server, _TRIPS, _TWO)
    served = _state(server)["served"]
    for _ in range(5):
        assert _ask(server, _TRIPS, _TWO) == pythons
    assert _state(server)["served"] == served + 5
    assert policy.asked == []


@pytest.mark.parametrize("cached", [False, True], ids=["read", "cached"])
@pytest.mark.parametrize("read", ["itself", "through a view", "through a relationship"])
def test_a_read_the_hook_covers_is_asked_for_on_every_request(server, policy, read, cached):
    query, root = _covered(server)[read]
    query = _cached(query) if cached else query
    served = _state(server)["served"]
    first = _ask(server, query)
    assert first.status == 200, first
    for _ in range(4):
        assert json.loads(_ask(server, query).body) == json.loads(first.body)
    assert _state(server)["served"] == served
    assert len(policy.asked) == 5
    policy.deny()
    assert _denied(_ask(server, query))


def _moves(boot: Any) -> list[tuple[float, str]]:
    """When each of the latest ends of the kept reads was, and what ended them, oldest first."""
    with _connect(boot) as sock:
        return json.loads(_send(sock, "GET", "/test/moves", b"", {}).body)


def _last_move(boot: Any) -> str:
    """What last ended the kept reads, and how long ago."""
    at, by = _moves(boot)[-1]
    return f"{time.time() - at:.2f} s ago:\n{by}"


def _passes_end(boot: Any) -> None:
    """Wait until the work a build leaves to run after its answer has run."""
    deadline = time.monotonic() + 300
    while (now := _state(boot))["passes"]:
        assert time.monotonic() < deadline, now
        time.sleep(0.05)


def test_what_a_save_leaves_to_run_after_its_answer_ends_no_kept_read(server, policy):
    """REQ-2404: a save ends the kept reads while it builds the model, and
    not once more when the work left after its answer runs, however late that is."""
    _save_a_change(server)
    _passes_end(server)
    assert "_rebuild_schemas" in _last_move(server)


def test_a_reload_that_finds_a_saves_model_built_ends_no_kept_read(postgres):  # noqa: F811
    """REQ-1574, REQ-1914, REQ-2404: the watcher looks while a save's model is being built, and its
    reload runs once it is. It builds nothing and reads the org's redaction rules again, which asks
    for the org's encryption: resolved at the start, it is no change and ends nothing. A server of
    its own, as the first reload alone resolved it; every end since its start is looked at, as that
    reload may have been its start's."""
    with _launched(postgres, "provisa_reload_after_save") as boot:
        _admin(
            boot,
            "updateSourceLoadProtection",
            f'sourceId: "{_FARES}", loadProtected: false, offPeakTz: "Etc/UTC"',
        )
        with _connect(boot) as sock:
            assert _send(sock, "PUT", "/test/reload", b"", {}).status == 200
        _passes_end(boot)
        assert [by for _, by in _moves(boot) if "refresh_org" in by] == []
        assert "_rebuild_schemas" in _last_move(boot)


def test_the_deployment_orgs_encryption_is_resolved_before_the_model_is_ever_reloaded(server):
    """REQ-1574, REQ-2404: resolving an org's encryption ends the kept reads. Left to the first
    reload of the model, it ended those kept since a save, at whatever time the reload ran."""
    assert _state(server)["ring_at_start"]


def _closed_port() -> int:
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        return held.getsockname()[1]


@pytest.mark.parametrize("hook", ["denies", "filters", "is slow", "is down"])
def test_a_covered_read_is_answered_as_the_hook_says_and_the_rest_stay_kept(server, policy, hook):
    query, root = _covered(server)["itself"]
    # Kept past what the last build's after-answer pass changes.
    _stays_kept(server, _TRIPS, _TWO)
    if hook == "denies":
        policy.deny()
    elif hook == "filters":
        policy.narrow(_FIRST)
    elif hook == "is slow":
        policy.slow(2.0)  # past its timeout: the fallback, deny, is its answer
    else:
        _configure(server, _hook(f"http://127.0.0.1:{_closed_port()}/evaluate"))
        _stays_kept(server, _TRIPS, _TWO)  # a hook configured again ends every kept read
    policy.asked.clear()
    for _ in range(3):
        answer = _ask(server, query)
        if hook == "filters":
            assert _ids(answer, root) == [1]
        else:
            assert _denied(answer), answer
        served = _state(server)["served"]
        assert _ids(_ask(server, _TRIPS, _TWO), "trips") == [1, 2]
        assert _state(server)["served"] == served + 1, _last_move(server)
    assert len(policy.asked) == (0 if hook == "is down" else 3)


#: The answers waited for on each side of a change: of a read that is kept, and of one the hook is
#: asked for. Counted, not timed: while a save's model is built, one answer can take over a second.
_KEPT_ANSWERS, _ASKED_ANSWERS = 1000, 20


def _while_asking(
    boot: Any, query: str, variables: Any, change: Any, *, before: int, after: int
) -> tuple[list, list]:
    """Whether each answer to ``query`` was the hook's denial, asked for without a pause by a
    client while ``change`` is made: those of the requests begun before it, at least ``before`` of
    them, and of those begun once it returned, at least ``after``."""
    answers: list[tuple[float, bool]] = []
    stop = threading.Event()

    def asking() -> None:
        with _connect(boot) as sock:
            body = json.dumps({"query": query, "variables": variables}).encode()
            while not stop.is_set():
                began = time.monotonic()
                answer = _send(sock, "POST", "/data/graphql", body, {"X-Provisa-Role": "analyst"})
                answers.append((began, _denied(answer)))

    def answered(count: int, since: float) -> None:
        """Wait for ``count`` answers to requests begun after ``since``. A request that is not
        answered ends the client (its socket's timeout), and the wait with the client's error."""
        while sum(began > since for began, _ in answers) < count:
            if client.done():
                client.result()
            time.sleep(0.01)

    with ThreadPoolExecutor(1) as pool:
        client = pool.submit(asking)
        try:
            answered(before, 0.0)
            changing = time.monotonic()
            change()
            done = time.monotonic()
            answered(after, done)
        finally:
            stop.set()
        client.result()
    return (
        [denied for began, denied in answers if began < changing],
        [denied for began, denied in answers if began > done],
    )


def test_a_source_flag_set_while_requests_run_holds_for_every_request_after_it(server, policy):
    """The flag of ``trips``' source is set while a client asks for trips: every request that
    begins once the save is answered is asked for, and the hook denies it. Cleared, the read is
    kept again, and the hook is not asked for it."""
    _kept(server, _TRIPS, _TWO)
    policy.deny()
    before, after = _while_asking(
        server,
        _TRIPS,
        _TWO,
        lambda: _save_source(server, True),
        before=_KEPT_ANSWERS,
        after=_ASKED_ANSWERS,
    )
    assert before and not any(before)
    assert after and all(after)
    assert len(policy.asked) >= len(after)
    _save_source(server, False)
    policy.approve()
    _kept(server, _TRIPS, _TWO)
    policy.asked.clear()
    _ask(server, _TRIPS, _TWO)
    assert policy.asked == []


def _save_parcels(boot: Any, flagged: bool) -> None:
    """Save ``parcels`` as an editor saves it, at the version it reads, its flag set or cleared;
    in force once this returns."""
    with _connect(boot) as sock:
        read = json.dumps({"query": VERSIONS_QUERY}).encode()
        held = _send(sock, "POST", "/admin/graphql", read, {"X-Provisa-Role": "org_admin"})
        version = version_in(json.loads(held.body), _FARES, "parcels")
        columns = ", ".join(
            f'{{name: "{name}", visibleTo: {json.dumps(_SEEN)}}}' for name in _PARCELS_COLUMNS
        )
        mutation = (
            f'mutation {{ updateTable(input: {{sourceId: "{_FARES}", domainId: "sales", '
            f'version: {version}, schemaName: "public", tableName: "parcels", '
            f"approvalHook: {json.dumps(flagged)}, columns: [{columns}]}}) "
            "{ success message } }"
        )
        answer = _send(
            sock,
            "POST",
            "/admin/graphql",
            json.dumps({"query": mutation}).encode(),
            {"X-Provisa-Role": "org_admin"},
        )
    assert answer.status == 200, answer
    assert json.loads(answer.body)["data"]["updateTable"]["success"], answer


def test_a_tables_flag_cleared_and_set_while_requests_run(server, policy):
    """Cleared while a client asks for parcels, every request after the save is answered without
    the hook, and the read is kept; set again, every request after it is asked for and denied."""
    query, _root = _covered(server)["itself"]
    policy.deny()
    try:
        before, after = _while_asking(
            server,
            query,
            None,
            lambda: _save_parcels(server, False),
            before=_ASKED_ANSWERS,
            after=_KEPT_ANSWERS,
        )
        assert before and all(before)
        assert after and not any(after)
        _kept(server, query)
        policy.asked.clear()
        _ask(server, query)
        assert policy.asked == []
        before, after = _while_asking(
            server,
            query,
            None,
            lambda: _save_parcels(server, True),
            before=_KEPT_ANSWERS,
            after=_ASKED_ANSWERS,
        )
        assert before and not any(before)
        assert after and all(after)
    finally:
        _save_parcels(server, True)


def test_the_scope_all_set_while_reads_are_kept_asks_for_each(server, policy):
    _kept(server, _TRIPS, _TWO)
    policy.deny()
    _configure(server, _hook(policy.url, scope="all"))
    for _ in range(3):
        assert _denied(_ask(server, _TRIPS, _TWO))
    assert len(policy.asked) == 3


def test_a_hook_removed_and_set_again_ends_the_reads_kept_without_it(server, policy):
    query, root = _covered(server)["itself"]
    _configure(server, None)
    _kept(server, query)  # with no hook, nothing is asked for
    policy.deny()
    _configure(server, _hook(policy.url))
    policy.asked.clear()
    served = _state(server)["served"]
    for _ in range(3):
        assert _denied(_ask(server, query))
    assert _state(server)["served"] == served
    assert len(policy.asked) == 3


@pytest.mark.parametrize("path", ["kept", "Python's"])
def test_the_requests_a_second_of_a_read_the_hook_does_not_cover(server, policy, path, capsys):
    """Requests a second and CPU a request of one small read in a deployment with an approval
    hook, before (every request Python's, as a deployment with a hook was) and after (kept)."""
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
    assert policy.asked == []
    with capsys.disabled():
        print(
            f"\n{path} trips_1 in a deployment with an approval hook: {count / took:.0f} requests "
            f"a second, {cpu / count * 1000:.3f} ms of CPU a request"
        )
