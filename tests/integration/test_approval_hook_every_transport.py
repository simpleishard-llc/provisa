# Copyright (c) 2026 Kenneth Stott
# Canary: 3d1c5e92-7b46-4f08-a1d7-90c2e6b4f358
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval hook is asked for every statement that reads or writes a table it covers (REQ-203,
REQ-204), on every protocol.

One real deployment of two workers (one for MCP, whose sessions each worker holds for itself) over
a PostgreSQL source, whose ``auth.approval_hook`` is a
webhook this test serves and whose flagged tables are ``orders`` and ``pushed_events``, an ingest
table. The policy approves, denies or adds a filter as the test says. Every protocol reads the table
while the policy approves -- so its plan is kept, and an opted-in answer is cached -- and is then
denied or narrowed on the very next call. A write is judged on the rows at the source."""

# Requirements: REQ-203, REQ-204, REQ-335, REQ-544

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.test_row_filter_every_transport import _HEADER_BOUND, _TRANSPORTS, _http
from tests.integration.test_write_admission_every_surface import _ALL as _WRITERS
from tests.integration.test_write_admission_every_surface import _SURFACES, _copy_in, _pgwire
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "org_admin"
_SEED = [(1, "east"), (2, "west"), (3, "east"), (4, "west")]
_IDS = {1, 2, 3, 4}
_EAST = {1, 3}
_WORKERS = 2
_REASON = "not under this policy"


_PUSHED = {
    "source_id": "pushed",
    "domain_id": "sales",
    "schema": "org_default",  # the org's control-plane schema, where ingest writes (REQ-1771)
    "table": "pushed_events",
    "approval_hook": True,
    "columns": [
        {"name": "ext_id", "data_type": "text", "visible_to": [_ROLE], "is_primary_key": True},
        {"name": "region", "data_type": "text", "visible_to": [_ROLE]},
    ],
}


# Read by the policy's filter, and not itself covered: orders 1 and 3 are paid above 5.
_PAYMENTS = {
    "source_id": "sales-pg",
    "domain_id": "sales",
    "schema": "public",
    "table": "payments",
    "columns": [
        {"name": "order_id", "data_type": "integer", "visible_to": [_ROLE]},
        {"name": "amount", "data_type": "integer", "visible_to": [_ROLE]},
    ],
}


class _Policy:
    """What the webhook answers, and what it was asked."""

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.connections = 0
        self.approve()

    def approve(self) -> None:
        self.answer = {"approved": True, "reason": "ok"}

    def deny(self) -> None:
        self.answer = {"approved": False, "reason": _REASON}

    def narrow(self, predicate: str) -> None:
        self.answer = {"approved": True, "reason": "ok", "additional_filter": predicate}


@pytest.fixture(scope="module")
def served_policy():
    policy = _Policy()

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # a connection stays open for the next question

        def setup(self) -> None:
            super().setup()
            policy.connections += 1

        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            policy.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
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


@pytest.fixture
def policy(served_policy):
    served_policy.approve()
    served_policy.asked.clear()
    yield served_policy
    served_policy.approve()


def _booted(served_policy, workers: int) -> WorkerBoot:
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    for column in orders["columns"]:
        if column["name"] == "id":
            column["is_primary_key"] = True
    orders["write_grants"] = config_write_grants([_ROLE], ["id", "region"])
    orders["approval_hook"] = True
    boot = WorkerBoot(
        workers,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders, _PAYMENTS, _PUSHED],
            "auth": {
                "provider": "none",
                "approval_hook": {
                    "type": "webhook",
                    "url": served_policy.url,
                    "timeout_ms": 5000,
                    "fallback": "deny",
                },
            },
            "views": [
                {
                    "id": "order_regions",
                    "sql": "SELECT id, region FROM sales.orders",
                    "materialize": False,
                    "domain_id": "sales",
                    "columns": [
                        {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                        {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                    ],
                },
                {
                    "id": "region_counts",
                    "sql": "SELECT region, COUNT(*) AS n FROM sales.orders GROUP BY region",
                    "materialize": True,
                    "domain_id": "sales",
                    "columns": [
                        {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                        {"name": "n", "data_type": "bigint", "visible_to": [_ROLE]},
                    ],
                },
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_PUBLIC_URL": "http://policy.test"},
    )
    sources = _config(_PG_HOST, _PG_PORT, boot.database)["sources"]
    boot._extra_config["sources"] = [*sources, {"id": "pushed", "type": "ingest"}]
    try:
        boot.create_database()
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(sa.text("CREATE TABLE public.payments (order_id integer, amount integer)"))
            conn.execute(sa.text("INSERT INTO public.payments VALUES (1, 10), (2, 1), (3, 10)"))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
    except BaseException:
        boot.cleanup()
        raise
    return boot


@pytest.fixture(scope="module")
def deployments(served_policy):
    booted: dict[int, WorkerBoot] = {}

    def of(workers: int) -> WorkerBoot:
        if workers not in booted:
            booted[workers] = _booted(served_policy, workers)
        return booted[workers]

    yield of
    for boot in booted.values():
        boot.cleanup()


@pytest.fixture
def server(deployments, served_policy, request):
    served_policy.approve()  # a boot builds the materialized view, which reads the covered table
    callspec = getattr(request.node, "callspec", None)
    over_mcp = callspec is not None and "mcp" in callspec.params.values()
    return deployments(1 if over_mcp else _WORKERS)


@pytest.fixture(autouse=True)
def source(server):
    """The source table reset to its seed, and a reader of its rows as they are AT the source."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("DELETE FROM public.orders"))
        for order_id, region in _SEED:
            conn.execute(
                sa.text("INSERT INTO public.orders (id, region) VALUES (:i, :r)"),
                {"i": order_id, "r": region},
            )

    def rows() -> list[tuple[int, str]]:
        with engine.connect() as conn:
            return [
                tuple(r)
                for r in conn.execute(sa.text("SELECT id, region FROM public.orders ORDER BY id"))
            ]

    yield rows
    engine.dispose()


# --- readers the row-filter test has no need of ---------------------------------------------------


def _sql(boot, role: str, sql: str) -> set[int]:
    status, body = _http(boot, role, "POST", "/data/sql", {"sql": sql})
    assert status == 200, f"{status} {body}"
    return {r["id"] for r in json.loads(body)["data"]["sql"]}


def _cached_sql(boot, role: str) -> set[int]:
    return _sql(boot, role, "-- @provisa cache=true\nSELECT id FROM sales.orders")


def _union(boot, role: str) -> set[int]:
    return _sql(
        boot,
        role,
        "SELECT id FROM sales.orders WHERE id < 3 UNION ALL "
        "SELECT id FROM sales.orders WHERE id >= 3",
    )


def _cached(transport: str):
    """``transport``'s read, its answer opted in to the response cache as that protocol says it."""
    if transport == "grpc":
        return lambda boot, role: _TRANSPORTS["grpc"](boot, role, (("x-provisa-cache", "true"),))
    return lambda boot, role: _TRANSPORTS[transport](boot, role, {"Cache-Control": "max-stale=300"})


def _under_a_cte(boot, role: str) -> set[int]:
    """The caller names a constant as the column the policy's filter reads."""
    return _sql(
        boot,
        role,
        "WITH picked AS (SELECT id, 'east' AS region FROM sales.orders) SELECT id FROM picked",
    )


def _view(boot, role: str) -> set[int]:
    return _sql(boot, role, "SELECT id FROM sales.view_order_regions")


def _prepared(boot, role: str) -> set[int]:
    """One prepared statement, executed again on a connection that holds it described."""
    with _pgwire(boot, role) as conn:
        read = "SELECT id FROM sales.orders WHERE id > %s"
        conn.execute(read, (0,), prepare=True).fetchall()
        return {r[0] for r in conn.execute(read, (0,), prepare=True).fetchall()}


def _cached_pgwire(boot, role: str) -> set[int]:
    with _pgwire(boot, role) as conn:
        read = "-- @provisa cache=true\nSELECT id FROM sales.orders"
        return {r[0] for r in conn.execute(read).fetchall()}


def _copy_out(boot, role: str) -> set[int]:
    with _pgwire(boot, role) as conn, conn.cursor() as cur:
        with cur.copy("COPY (SELECT id FROM sales.orders) TO STDOUT") as copy:
            return {int(bytes(line)) for line in copy}


def _sparql(boot, role: str) -> set[int]:
    status, body = _http(boot, role, "GET", "/data/sparql/vocabulary")
    assert status == 200, f"{status} {body}"
    predicate = next(
        p["iri"] for p in json.loads(body)["predicates"] if p["iri"].endswith("orders#id")
    )
    table = predicate.rpartition("#")[0]
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql",
        data=urllib.parse.urlencode(
            {"query": f"SELECT ?id WHERE {{ ?o a <{table}> . ?o <{predicate}> ?id }}"}
        ).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/sparql-results+json, application/json",
            "x-provisa-role": role,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as resp:
        bindings = json.loads(resp.read())["results"]["bindings"]
    return {int(b["id"]["value"]) for b in bindings}


def _subscription(boot, role: str) -> set[int]:
    """The first event of a GraphQL subscription: the table as it is when it opens."""
    import httpx

    with httpx.stream(
        "POST",
        f"http://127.0.0.1:{boot.ports['http']}/data/graphql",
        json={"query": "subscription { s__orders { id } }"},
        headers={"X-Provisa-Role": role, "Accept": "text/event-stream"},
        timeout=60.0,
    ) as resp:
        assert resp.status_code == 200, resp.read()
        for line in resp.iter_lines():
            if line.startswith("data: "):
                event = json.loads(line[len("data: ") :])
                assert not event.get("errors"), event
                return {r["id"] for r in event["data"]["s__orders"]}
    raise AssertionError("the subscription ended without an event")


_READERS = {
    **_TRANSPORTS,
    "sql_http_cached": _cached_sql,
    "sql_http_union": _union,
    "sql_http_cte": _under_a_cte,
    "sql_http_view": _view,
    "pgwire_prepared": _prepared,
    "pgwire_cached": _cached_pgwire,
    "pgwire_copy_out": _copy_out,
    "sparql": _sparql,
    "subscription": _subscription,
    **{
        f"{transport}_opted_in": _cached(transport)
        for transport in (*(t for t in _HEADER_BOUND if t != "sql_http"), "grpc")
    },
}


def _refusal(read, boot) -> str:
    """What the caller is told of a read the policy denies; no row may have been answered."""
    try:
        rows = read(boot, _ROLE)
    except Exception as exc:  # noqa: BLE001 -- each client's own error type
        told = [str(exc), repr(exc)]
        if hasattr(exc, "read"):
            told.append(exc.read().decode())  # pyright: ignore[reportAttributeAccessIssue]
        return " ".join(told)
    raise AssertionError(f"answered {rows}")


@pytest.mark.parametrize("transport", list(_READERS))
def test_a_read_is_refused_once_the_policy_denies_it(server, policy, transport):
    read = _READERS[transport]
    for _ in range(2 * _WORKERS):  # kept, and cached where it opts in, on either worker
        policy.asked.clear()
        assert read(server, _ROLE) == _IDS
        assert policy.asked, "the policy was not asked"
    policy.asked.clear()
    policy.deny()
    for _ in range(2 * _WORKERS):
        assert _REASON in _refusal(read, server)
    # A view may be built in the background meanwhile: the server's own work, asked for as that.
    asked = [a for a in policy.asked if a["operation"] != "build"]
    assert asked and all(a["operation"] == "query" and a["roles"] == [_ROLE] for a in asked)
    # Every asking names its user. Only the read a worker makes of itself before it reports ready
    # (app_startup._warm_data_query), once per worker, and a view's build are the system's.
    own = [a["user"] for a in asked if a["user"].startswith("system:")]
    assert all(a["user"] for a in policy.asked), policy.asked
    assert len(asked) - len(own) >= 2 * _WORKERS, asked
    assert set(own) <= {"system:startup"} and len(own) <= _WORKERS, asked
    builds = {a["user"] for a in policy.asked if a["operation"] == "build"}
    assert builds <= {"system:view-refresh"}, policy.asked
    # The decision is the call's own: nothing of a denial is kept either.
    policy.approve()
    assert read(server, _ROLE) == _IDS


@pytest.mark.parametrize("transport", list(_READERS))
def test_a_read_is_narrowed_by_the_filter_the_policy_adds(server, policy, transport):
    read = _READERS[transport]
    for _ in range(2 * _WORKERS):
        assert read(server, _ROLE) == _IDS
    policy.narrow("region = 'east'")
    for _ in range(2 * _WORKERS):
        assert read(server, _ROLE) == _EAST
    policy.approve()
    assert read(server, _ROLE) == _IDS


_NAMED_BARE = "id IN (SELECT order_id FROM payments WHERE amount > 5)"
_PAID = {1, 3}


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_table_the_filters_subquery_names_is_the_registered_one(server, policy, transport):
    policy.narrow(_NAMED_BARE)
    assert _TRANSPORTS[transport](server, _ROLE) == _PAID


def test_a_callers_cte_is_not_the_table_the_filter_names(server, policy):
    policy.narrow(_NAMED_BARE)
    read = (
        "WITH payments AS (SELECT 2 AS order_id, 100 AS amount UNION ALL SELECT 4, 100) "
        "SELECT id FROM sales.orders"
    )
    assert _sql(server, _ROLE, read) == _PAID
    with _pgwire(server, _ROLE) as conn:
        assert {r[0] for r in conn.execute(read).fetchall()} == _PAID


def test_a_callers_temporary_table_is_not_the_table_the_filter_names(server, policy):
    with _pgwire(server, _ROLE) as conn:
        conn.execute("CREATE TEMP TABLE payments (order_id INTEGER, amount INTEGER)")
        conn.execute("INSERT INTO payments (order_id, amount) VALUES (2, 100), (4, 100)")
        own = conn.execute("SELECT order_id FROM payments").fetchall()
        assert {r[0] for r in own} == {2, 4}
        policy.narrow(_NAMED_BARE)
        assert {r[0] for r in conn.execute("SELECT id FROM sales.orders").fetchall()} == _PAID


_FILTERED = {
    "graphql": (
        "POST",
        "/data/graphql",
        {"query": '{ s__orders(where: {region: {eq: "east"}}) { id } }'},
    ),
    "sql": ("POST", "/data/sql", {"sql": "SELECT id FROM sales.orders ORDER BY region"}),
    "cypher": (
        "POST",
        "/data/cypher",
        {"query": "MATCH (n:Orders) WHERE n.region = 'east' RETURN n.id AS id"},
    ),
}


@pytest.mark.parametrize("protocol", list(_FILTERED))
def test_the_policy_is_told_a_column_only_a_filter_or_a_sort_reads(server, policy, protocol):
    status, body = _http(server, _ROLE, *_FILTERED[protocol])
    assert status == 200, body
    (asked,) = [
        a for a in policy.asked if a["operation"] == "query" and a["user"] != "system:startup"
    ]
    assert sorted(asked["columns"]) == ["id", "region"]


def test_a_push_to_an_ingest_table_is_asked_for(server, policy):
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")

    def rows() -> list[tuple]:
        with engine.connect() as conn:
            read = "SELECT ext_id, region FROM org_default.pushed_events ORDER BY ext_id"
            return [tuple(r) for r in conn.execute(sa.text(read))]

    def push(*events: tuple[str, str]) -> tuple[int, str]:
        body = [{"ext_id": i, "region": r} for i, r in events]
        return _http(server, _ROLE, "POST", "/data/ingest/pushed/pushed_events", body)

    try:
        policy.deny()
        status, answer = push(("a", "east"))
        assert status == 403 and _REASON in answer, answer
        asked = policy.asked[-1]
        assert (asked["operation"], asked["roles"]) == ("mutation", [_ROLE])
        assert sorted(asked["columns"]) == ["ext_id", "region"]
        policy.narrow("region = 'east'")
        status, answer = push(("b", "east"), ("c", "west"))
        assert status == 403, answer
        assert rows() == []
        assert push(("d", "east"))[0] == 202
        assert rows() == [("d", "east")]
    finally:
        engine.dispose()


def test_a_materialized_view_of_a_covered_table_is_asked_for(server, policy):
    """Its stored rows are the covered table's."""
    read = {"sql": "SELECT region, n FROM sales.view_region_counts"}
    deadline, answered = time.monotonic() + 120, 0
    while answered < 2 * _WORKERS:  # built, as either worker has it: until then it is refused
        status, body = _http(server, _ROLE, "POST", "/data/sql", read)
        if status == 503 and "data.view_not_built" in body and time.monotonic() < deadline:
            answered = 0
            time.sleep(0.5)
            continue
        assert status == 200, body
        answered += 1
    policy.deny()
    status, body = _http(server, _ROLE, "POST", "/data/sql", read)
    assert status == 403 and _REASON in body, body


@pytest.mark.parametrize("surface", _WRITERS)
def test_a_write_the_policy_denies_changes_nothing(server, policy, source, surface):
    s = _SURFACES[surface]
    accepted, answer = s.insert(server, _ROLE, 10, "east")
    assert accepted, answer
    accepted, answer = s.delete(server, _ROLE, 10)
    assert accepted, answer
    assert [a["operation"] for a in policy.asked].count("mutation") >= 2, policy.asked
    policy.deny()
    for write in (
        lambda: s.insert(server, _ROLE, 10, "east"),
        lambda: s.set_region(server, _ROLE, 1, "changed"),
        lambda: s.delete(server, _ROLE, 1),
    ):
        accepted, answer = write()
        assert not accepted, answer
        assert _REASON in answer, answer
        assert source() == _SEED


@pytest.mark.parametrize("surface", _WRITERS)
def test_a_write_reaches_only_the_rows_the_policys_filter_admits(server, policy, source, surface):
    s = _SURFACES[surface]
    policy.narrow("region = 'east'")
    s.delete(server, _ROLE, 2)
    assert source() == _SEED
    accepted, answer = s.insert(server, _ROLE, 11, "west")
    assert not accepted, answer
    assert source() == _SEED
    accepted, answer = s.delete_region(server, _ROLE, "east")
    assert accepted, answer
    assert source() == [(2, "west"), (4, "west")]


def test_a_bulk_load_over_pgwire_is_asked_for(server, policy, source):
    import psycopg

    policy.deny()
    with pytest.raises(psycopg.Error, match=_REASON):
        _copy_in(server, _ROLE, ["50\teast"])
    assert policy.asked[-1]["operation"] == "mutation"
    assert sorted(policy.asked[-1]["columns"]) == ["id", "region"]
    policy.narrow("region = 'east'")
    with pytest.raises(psycopg.Error):
        _copy_in(server, _ROLE, ["51\teast", "52\twest"])
    assert source() == _SEED
    _copy_in(server, _ROLE, ["53\teast"])
    assert source() == [*_SEED, (53, "east")]
    policy.approve()
    _copy_in(server, _ROLE, ["54\twest"])
    assert (54, "west") in source()


def test_a_statement_that_reads_no_covered_table_is_not_asked_for(server, policy):
    policy.deny()
    status, body = _http(server, _ROLE, "POST", "/data/sql", {"sql": "SELECT 1 AS id"})
    assert status == 200, body
    assert policy.asked == []


def test_the_policy_is_asked_over_connections_that_are_kept(server, policy):
    """REQ-2404: each request runs on its own thread's loop, and one after another they ask over
    the connection their worker already has."""
    before = policy.connections
    for n in range(12):
        sql = f"SELECT id FROM sales.orders WHERE id <> {100 + n}"
        status, body = _http(server, _ROLE, "POST", "/data/sql", {"sql": sql})
        assert status == 200, body
    assert len(policy.asked) == 12, policy.asked
    assert policy.connections - before <= _WORKERS
