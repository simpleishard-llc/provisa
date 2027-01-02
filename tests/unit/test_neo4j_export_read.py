# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0f7a92-1d3e-4b86-a4f7-92e60b1d8c35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An export to Neo4j of a query's whole answer, and of the caller's graph session, read on the
server as the caller: over a launched server and a stand-in for a Neo4j server, which says what it
was sent. tests/integration/test_neo4j_export_e2e.py runs them against Neo4j itself."""

# Requirements: REQ-713, REQ-2176

from __future__ import annotations

import asyncio
import base64
import json
import re
import socket
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import psycopg
import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    Records,
    _connect,
    _launched,
    _send,
    postgres,  # noqa: F401 -- a fixture
)

_SETUP = """
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, dropped_off timestamp, day date,
    fare numeric(10, 2), distance double precision, shared boolean, zone text);
INSERT INTO public.trips
    SELECT n, n, NULL, NULL, DATE '2024-01-01', 1.5, n, true, 'z' || n
    FROM generate_series(1, 1200) AS n;
DELETE FROM public.orders;
INSERT INTO public.orders VALUES (1, 'east'), (2, 'west'), (3, 'north');
CREATE TABLE public.counted (n integer);
INSERT INTO public.counted VALUES (0);
CREATE FUNCTION public.count_up(i integer) RETURNS TABLE(done integer)
    LANGUAGE sql SECURITY DEFINER AS
    $$ UPDATE public.counted SET n = n + 1 RETURNING n $$;
CREATE FUNCTION public.other_up(i integer) RETURNS TABLE(done integer)
    LANGUAGE sql SECURITY DEFINER AS
    $$ UPDATE public.counted SET n = n + 1 RETURNING n $$;
CREATE FUNCTION public.hidden_up(i integer) RETURNS TABLE(done integer)
    LANGUAGE sql SECURITY DEFINER AS
    $$ UPDATE public.counted SET n = n + 1 RETURNING n $$
"""

_DB = "provisa_neo4j_read"


def _command(name: str, kind: str, function: str = "count_up") -> dict[str, Any]:
    return {
        "name": name,
        "source_id": "sales-pg",
        "schema": "public",
        "function_name": function,
        "returns": "",
        "kind": kind,
        "domain_id": "sales",
        "visible_to": ["org_admin"],
        "arguments": [{"name": "i", "type": "Int"}],
        "output_columns": [{"name": "done", "type": "integer"}],
    }


#: A query command that takes a relation, which is read before its service is called: none is
#: there to answer it.
_TAKES_A_RELATION = {
    "name": "score",
    "source_id": "",
    "schema": "public",
    "function_name": "score",
    "returns": "",
    "kind": "query",
    "impl_kind": "http",
    "binding": {"url": "http://127.0.0.1:9/score"},
    "domain_id": "sales",
    "visible_to": ["org_admin"],
    "arguments": [{"name": "input", "type": "String", "arg_kind": "result_set"}],
    "output_columns": [{"name": "done", "type": "integer"}],
}


class Neo4j:
    """A stand-in for a Neo4j server's HTTP transactional API: what it was sent, in order."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.logins: set[str] = set()
        #: The statement it refuses, by a text in it; the seconds it takes over one.
        self.refuses: str | None = None
        self.takes = 0.0
        #: What it does with a commit in place of answering it.
        self.on_commit: Callable[[], None] | None = None
        self.refuses_commit = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                sent = json.loads(self.rfile.read(size)) if size else {"statements": []}
                said = [s["statement"] for s in sent["statements"]]
                outer.logins.add(self.headers["Authorization"])
                outer.calls.append((self.command, self.path, said))
                errors = []
                if outer.refuses is not None and any(outer.refuses in s for s in said):
                    errors = [{"code": "Neo.ClientError", "message": f"no {outer.refuses}"}]
                if outer.refuses_commit and self.path.endswith("/7/commit"):
                    errors = [{"code": "Neo.ClientError", "message": "no commit"}]
                if said and "/tx/7" in self.path:
                    time.sleep(outer.takes)
                if outer.on_commit is not None and self.path.endswith("/7/commit"):
                    outer.on_commit()
                    self.close_connection = True
                    return
                body = json.dumps(
                    # An address of its own: the login goes to the one the user gave alone.
                    {"commit": "http://elsewhere.invalid/db/neo4j/tx/7/commit", "errors": errors}
                ).encode()
                try:
                    self.send_response(201 if self.path.endswith("/tx") else 200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the export was cancelled while this was answered

            do_POST = do_DELETE = _answer

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_address[1]}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    @property
    def data(self) -> list[str]:
        """What its transaction was sent."""
        return [s for _, path, said in self.calls if "/tx/7" in path for s in said]

    @property
    def paths(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _ in self.calls]


@pytest.fixture
def neo4j():
    server = Neo4j()
    yield server
    server.close()


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(
        postgres,
        _DB,
        env={"PROVISA_DEFAULT_ROW_LIMIT": "1000"},
        setup=_SETUP,
        functions=[
            _command("count_up", "mutation"),
            _command("count_read", "query"),
            _command("bump", "mutation", "other_up"),
            _TAKES_A_RELATION,
        ],
        relationships=[
            {
                "id": "trip-order",
                "source_table_id": "trips",
                "target_table_id": "orders",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "graphql_alias": "ordered",
            },
            # Each trip to every one of its day, which is every trip: 1,440,000 pairs.
            {
                "id": "trip-day",
                "source_table_id": "trips",
                "target_table_id": "trips",
                "source_column": "day",
                "target_column": "day",
                "cardinality": "one-to-many",
                "graphql_alias": "sameDay",
            },
        ],
    ) as boot:
        yield boot


def _sent(
    boot: WorkerBoot, path: str, body: dict[str, Any], role: str = "org_admin", method: str = "POST"
) -> tuple[int, Any]:
    with _connect(boot) as sock:
        answer = _send(sock, method, path, json.dumps(body).encode(), {"X-Provisa-Role": role})
    return answer.status, json.loads(answer.body) if answer.body else None


def _cypher(boot: WorkerBoot, query: str) -> list[dict[str, Any]]:
    status, document = _sent(boot, "/data/cypher", {"query": query})
    assert status == 200, document
    return document["rows"]


_LOGIN = {"username": "neo4j", "password": "s3cret-of-the-test"}


def _export(
    boot: WorkerBoot, neo4j: Neo4j, asked: dict[str, Any], role: str = "org_admin"
) -> tuple[int, Any]:
    return _sent(boot, "/data/neo4j-export", {**asked, **_LOGIN, "url": neo4j.url}, role)


def _query(query: str, **variables: Any) -> dict[str, Any]:
    return {"read": "query", "query": query, "variables": variables}


@pytest.fixture
def session(server):
    """The graph session, empty before and after."""
    _sent(server, "/data/cypher/session", {}, method="DELETE")
    yield
    _sent(server, "/data/cypher/session", {}, method="DELETE")


def _merged(neo4j: Neo4j) -> dict[int, tuple[str, str]]:
    """Each node written, by its id: the labels it is found by, and what it is then given."""
    found = {}
    for said in neo4j.data:
        if node := re.match(r"MERGE \(n(\S*) \{_provisa_id: (-?\d+)\}\)(.*)", said, re.DOTALL):
            assert int(node[2]) not in found, "a node is written once"
            found[int(node[2])] = (node[1], node[3])
    return found


def _related(neo4j: Neo4j) -> list[str]:
    return [said for said in neo4j.data if said.startswith("MATCH")]


# --- a query, whole ------------------------------------------------------------------------------


def test_a_query_is_exported_whole_in_one_transaction(server, neo4j):
    status, said = _export(server, neo4j, _query("MATCH (n:Trips) RETURN n"))
    assert (status, said) == (200, {"imported": 1200, "errors": [], "kept_as_text": []})
    assert neo4j.paths == [
        ("POST", "/db/neo4j/tx/commit"),  # the index each node is looked up by
        ("POST", "/db/neo4j/tx"),
        *[("POST", "/db/neo4j/tx/7")] * 3,
        ("POST", "/db/neo4j/tx/7/commit"),
    ]
    assert [len(sent) for _, path, sent in neo4j.calls if path.endswith("/7")] == [500, 500, 200]
    assert len(_merged(neo4j)) == 1200
    login = base64.b64encode(f"{_LOGIN['username']}:{_LOGIN['password']}".encode()).decode()
    assert neo4j.logins == {f"Basic {login}"}


def test_a_relationship_brings_its_ends(server, neo4j):
    status, said = _export(server, neo4j, _query("MATCH (:Trips)-[r]->(:Orders) RETURN r"))
    assert (status, said["imported"]) == (200, 9), said
    assert len(_merged(neo4j)) == 6 and len(_related(neo4j)) == 3
    assert neo4j.calls[0][1] == "/db/neo4j/tx/commit", "the indexes are a transaction of their own"
    # Each end is found by the labels its node was written under.
    written = {f"{{_provisa_id: {i}}}": named for i, (named, _) in _merged(neo4j).items()}
    for said in _related(neo4j):
        ends = re.findall(r"\([ab](\S*) (\{_provisa_id: -?\d+\})\)", said)
        assert len(ends) == 2 and all(written[i].startswith(named) for named, i in ends), said


def test_a_path_and_a_parameter(server, neo4j):
    asked = _query("MATCH p = (t:Trips)-[]->(:Orders) WHERE t.id = $id RETURN p", id=2)
    status, said = _export(server, neo4j, asked)
    assert (status, said["imported"]) == (200, 3), said


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
def test_a_query_sent_with_params_is_refused_by_name(server, neo4j, path):  # REQ-352
    """As /data/cypher refuses it, and never read without its values."""
    asked = {"read": "query", "query": "MATCH (n:Orders) RETURN n", "params": {"id": 2}}
    refused = _sent(server, "/data/cypher", {k: asked[k] for k in ("query", "params")})
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    status, said = _sent(server, path, asked)
    assert (status, said["code"]) == (400, "cypher.refused"), said
    assert said["detail"] == refused[1]["detail"]
    assert neo4j.calls == []


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
def test_null_variables_are_none_given(server, neo4j, path):  # REQ-352
    asked = {**_query("MATCH (n:Orders) RETURN n"), "variables": None}
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    status, said = _sent(server, path, asked)
    assert status == 200, said


@pytest.mark.parametrize(
    "query", ["MATCH (n:Orders) RETURN n;", "// all\nMATCH (n:Orders) RETURN n"]
)
def test_a_query_is_read_as_the_page_wrote_it(server, neo4j, query):
    status, said = _export(server, neo4j, _query(query))
    assert status == 200, said
    assert said["imported"] == 3


def test_several_statements_export_nothing(server, neo4j):
    asked = _query("MATCH (n:Orders) RETURN n; MATCH (n:Trips) RETURN n")
    status, said = _export(server, neo4j, asked)
    assert status == 400, said
    assert neo4j.calls == []


def test_the_script_holds_the_statements_the_server_is_sent(server, neo4j):
    asked = _query("MATCH (:Trips)-[r]->(:Orders) RETURN r")
    assert _export(server, neo4j, asked)[0] == 200
    status, said = _sent(server, "/data/neo4j-export/script", asked)
    assert status == 200 and said["kept_as_text"] == []
    for statement in neo4j.data:
        assert f"\n{statement};\n" in said["script"]


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
@pytest.mark.parametrize(
    ("query", "status", "code"),
    [
        ("MATCH (n:Trips) RETURN count(n) AS c", 400, "cypher.export_no_graph"),
        ("CALL db.labels()", 400, "cypher.export_no_graph"),
        ("MATCH (n:Trips) WHERE n.zone = 'none' RETURN n", 400, "cypher.export_empty"),
        ("CREATE (n:Kept {name: 'x'}) RETURN n", 400, "cypher.export_writes"),
        (
            "MATCH (a:Trips)-[]->(b:Trips) RETURN a, b",
            413,
            "cypher.export_over_limit",
        ),
    ],
)
def test_what_cannot_be_exported_is_refused_with_the_reason(
    server, neo4j, session, path, query, status, code
):
    asked = _query(query)
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    got, said = _sent(server, path, asked)
    assert (got, said["code"]) == (status, code), said
    assert said["detail"]
    assert neo4j.calls == []
    held = _sent(server, "/data/cypher/session", {}, method="GET")[1]
    assert "Kept" not in json.dumps(held), "a refused statement ran"


@pytest.fixture
def counted(postgres):  # noqa: F811
    """How many times the commands ran."""
    with psycopg.connect(postgres.dsn(_DB), autocommit=True) as conn:

        def ran() -> int:
            row = conn.execute("SELECT n FROM public.counted").fetchone()
            assert row is not None
            return row[0]

        yield ran


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:Orders) CALL count_up(1) YIELD done RETURN n",
        "CALL count_up(1) YIELD done MATCH (n:Orders) RETURN n",
        "CALL count_up($i) YIELD done WITH done MATCH (n:Orders) RETURN n",
        "CALL { CALL count_up(1) YIELD done RETURN done } MATCH (n:Orders) RETURN n",
        "MATCH (n:Orders) WHERE EXISTS { CALL count_up(1) YIELD done RETURN done } RETURN n",
        "MATCH (n:Orders) RETURN n UNION CALL count_up(1) YIELD done MATCH (n:Orders) RETURN n",
        # Refused for another reason too: the command does not run first.
        "MATCH (n:Orders) CALL count_up(1) YIELD done RETURN count(n) AS c, done",
        "MATCH (n:Orders) WHERE n.id = 99 CALL count_up(1) YIELD done RETURN n",
        "MATCH (a:Trips), (b:Trips) CALL count_up(1) YIELD done RETURN a, b",
        # A command that acts on the caller's own graph session alone.
        "CALL provisa.graph_clear() YIELD cleared MATCH (n:Orders) RETURN n",
    ],
)
def test_a_query_that_calls_a_command_that_is_no_query_runs_nothing(
    server, neo4j, session, counted, path, query
):
    _cypher(server, "CREATE (:Gizmo {name: 'kept'})")
    before = counted()
    asked = _query(query, i=1)
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    status, said = _sent(server, path, asked)
    assert counted() == before, said
    assert (status, said["code"]) == (400, "cypher.export_runs_command"), said
    assert neo4j.calls == []
    held = _sent(server, "/data/cypher/session", {}, method="GET")[1]
    assert "Gizmo" in json.dumps(held)


_COUNTS_UP = "SELECT * FROM count_up(1)"
_READS = "SELECT id FROM sales.orders"
_SCORES = "MATCH (n:Orders) CALL score($s) YIELD done RETURN id(n) AS id"
_COUNTS = "MATCH (n:Orders) CALL count_up($i) YIELD done RETURN id(n) AS id"
_ENDS = "MATCH (n:Orders) RETURN id(n) AS source, id(n) AS target"


def _projects(node: str, parameters: str, ends: str = _ENDS) -> str:
    return (
        f'CALL gds.graph.project.cypher("g", "{node}", "{ends}", {{parameters: {parameters}}}) '
        "YIELD graphName MATCH (n:Orders) RETURN n"
    )


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
@pytest.mark.parametrize(
    ("query", "params", "code"),
    [
        (_projects(_SCORES, f"{{s: '{_COUNTS_UP}'}}"), {}, "cypher.export_runs_command"),
        (_projects(_SCORES, "{s: $s}"), {"s": _COUNTS_UP}, "cypher.export_runs_command"),
        (_projects(_SCORES, "$p"), {"p": {"s": _COUNTS_UP}}, "cypher.export_runs_command"),
        # The name is bound to a query that reads outside the projection.
        (
            _projects(_SCORES, f"{{s: '{_COUNTS_UP}'}}"),
            {"s": _READS},
            "cypher.export_runs_command",
        ),
        (
            _projects(_ENDS.replace("AS source", "AS id"), "{s: $s}", _SCORES),
            {"s": _COUNTS_UP},
            "cypher.export_runs_command",
        ),
        (_projects("CALL score", "{input: $s}"), {"s": _COUNTS_UP}, "cypher.export_runs_command"),
        (_projects(_COUNTS, "{i: 1}"), {}, "cypher.export_runs_command"),
        (_projects("CALL count_up($i)", "{i: 1}"), {}, "cypher.export_runs_command"),
        # What it would run is not known, so it is refused as a call that cannot be made.
        (_projects(_SCORES, "{}"), {"s": _READS}, "cypher.command_call_refused"),
        (_projects("CALL count_read($i)", "{}"), {"i": 1}, "cypher.command_call_refused"),
        (
            "MATCH (n:Orders) CALL score($s) YIELD done RETURN n",
            {},
            "cypher.command_call_refused",
        ),
    ],
)
def test_a_statement_handed_to_a_projection_runs_nothing(
    server, neo4j, session, counted, path, query, params, code
):
    before = counted()
    asked = _query(query, **params)
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    status, said = _sent(server, path, asked)
    assert counted() == before, said
    assert (status, said["code"]) == (400, code), said
    assert neo4j.calls == []


#: The names a statement may call the functions of the source by: a command's own in any case and
#: with a schema, the function ``other_up`` behind the command ``bump``, and ``hidden_up``, which
#: nobody registered.
_NAMED = {
    "count_up": "cypher.export_runs_command",
    "COUNT_UP": "cypher.export_runs_command",
    "Count_Up": "cypher.export_runs_command",
    '"count_up"': "cypher.export_runs_command",
    "public.COUNT_UP": "cypher.export_runs_command",
    "pg_catalog.count_up": "cypher.export_runs_command",
    "bump": "cypher.export_runs_command",
    "other_up": "cypher.export_runs_command",
    "OTHER_UP": "cypher.export_runs_command",
    "public.other_up": "cypher.export_runs_command",
    "hidden_up": "cypher.command_call_refused",
    "public.hidden_up": "cypher.command_call_refused",
}


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
@pytest.mark.parametrize("name", list(_NAMED))
@pytest.mark.parametrize(
    "query", ["CALL score($s) YIELD done MATCH (n:Orders) RETURN n", _projects(_SCORES, "{s: $s}")]
)
def test_a_function_of_the_source_is_run_by_no_name(
    server, neo4j, session, counted, path, name, query
):
    refused = (400, _NAMED[name])
    # A relation nobody registered is refused where it is read.
    unread = (403, "data.governance_refused") if "hidden" in name else refused
    for statement, expected in (
        (f"SELECT {name}(id) AS id FROM sales.orders", refused),
        (f"SELECT * FROM {name}(1)", unread),
    ):
        before = counted()
        asked = _query(query, s=statement)
        if not path.endswith("script"):
            asked |= {**_LOGIN, "url": neo4j.url}
        status, said = _sent(server, path, asked)
        assert counted() == before, (statement, said)
        assert (status, said["code"]) == expected, (statement, said)
        assert neo4j.calls == []


@pytest.mark.parametrize("path", ["/data/neo4j-export", "/data/neo4j-export/script"])
@pytest.mark.parametrize("name", ["COUNT_UP", "public.COUNT_UP", "other_up", "hidden_up"])
@pytest.mark.parametrize(
    ("query", "refused"),
    [
        ("MATCH (n:Orders) CALL {f}(1) YIELD done RETURN n", 404),  # no command of that name
        ("MATCH (n:Orders) RETURN n, {f}(1) AS c", 400),
        ("MATCH (n:Orders) WHERE {f}(1) = 1 RETURN n", 400),
    ],
)
def test_nor_by_one_the_query_itself_calls(server, neo4j, counted, path, name, query, refused):
    before = counted()
    asked = _query(query.format(f=name))
    if not path.endswith("script"):
        asked |= {**_LOGIN, "url": neo4j.url}
    status, said = _sent(server, path, asked)
    assert counted() == before, said
    assert status == refused, said
    assert neo4j.calls == []


def test_a_projection_with_parameters_of_its_own_is_exported(server, neo4j, session, counted):
    before = counted()
    node = "MATCH (n:Orders) CALL count_read($i) YIELD done RETURN id(n) AS id"
    asked = _query(_projects(node, "{i: $j}"), i="unread", j=1)
    status, said = _export(server, neo4j, asked)
    assert (status, said["imported"]) == (200, 3), said
    assert counted() > before


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:Orders) RETURN n, count_up(1) AS c",
        "MATCH (n:Orders) WHERE count_up(1) = 1 RETURN n",
    ],
)
def test_a_command_named_as_a_function_does_not_run(server, neo4j, counted, query):
    before = counted()
    status, said = _export(server, neo4j, _query(query))
    assert status == 400, said
    assert counted() == before and neo4j.calls == []


def test_a_query_that_calls_a_query_command_is_exported(server, neo4j, counted):
    before = counted()
    asked = _query("MATCH (n:Orders) CALL count_read(1) YIELD done RETURN n, done")
    status, said = _export(server, neo4j, asked)
    assert (status, said["imported"]) == (200, 3), said
    assert counted() > before


def _recorded(records: Records) -> list[tuple[int, str, Any, list[str]]]:
    rows = [
        (r["status_code"], r["source"], r["enforced"].get("exported_to"), r["table_names"])
        for r in records.rest()
    ]
    records.settled()
    return rows


@pytest.mark.parametrize(
    ("role", "query", "code"),
    [
        ("masked", "MATCH (n:Orders) RETURN n", 200),
        ("reader", "MATCH (t:Trips) RETURN t", 403),
    ],
)
def test_the_audit_says_a_read_was_exported_and_where_to(server, neo4j, role, query, code):
    records = Records(server)
    status, said = _sent(server, "/data/cypher", {"query": query}, role)
    ((recorded, source, to, tables),) = _recorded(records)
    assert (recorded, source, to) == (code, "http", None), said
    address = neo4j.url.removeprefix("http://")
    with_login = {**_query(query), **_LOGIN, "url": f"http://ann:hidden-login@{address}"}
    assert _sent(server, "/data/neo4j-export", with_login, role)[0] == status
    assert _recorded(records) == [(code, "neo4j-export", neo4j.url, tables)]
    assert _sent(server, "/data/neo4j-export/script", _query(query), role)[0] == status
    assert _recorded(records) == [(code, "neo4j-export", "script", tables)]


def test_an_answer_a_remote_read_cut_is_not_whole(monkeypatch):
    from types import SimpleNamespace

    from provisa.api.errors import ApiError
    from provisa.api.rest import cypher_router, neo4j_read
    from provisa.core.statement_warnings import warn
    from provisa.graphql_remote.executor import answer_row_cut_warning

    async def planned(*_a, **_k):
        return SimpleNamespace(drawn={"n": "node"})

    async def answered(*_a, **_k):
        warn(answer_row_cut_warning("issues", 10))
        return cypher_router.JSONResponse(content={"columns": ["n"], "rows": []})

    monkeypatch.setattr(cypher_router, "planned_read", planned)
    monkeypatch.setattr(cypher_router, "_answered_read", answered)
    reader = neo4j_read._Reader(
        request=None,  # pyright: ignore[reportArgumentType]
        state=SimpleNamespace(roles={}),
        role_id="reader",
        model=None,
        label_map=None,
        session=None,
    )
    taken: list[Any] = []
    with pytest.raises(ApiError) as refused:
        asyncio.run(neo4j_read._take_answer(reader, "MATCH (n) RETURN n", {}, taken.append))
    assert (refused.value.status_code, refused.value.code) == (413, "cypher.export_cut")
    assert "max_rows=10" in str(refused.value.detail) and taken == []


def test_an_answer_a_row_limit_cut_exports_nothing(server, neo4j):
    asked = _query("MATCH (n:Trips) RETURN n")
    status, said = _export(server, neo4j, asked, role="masked")
    assert (status, said["code"]) == (413, "cypher.export_cut"), said
    assert neo4j.calls == []


def test_masks_and_row_rules_apply(server, neo4j):
    asked = _query("MATCH (n:Orders) RETURN n")
    assert _export(server, neo4j, asked, role="masked")[1]["imported"] == 1
    ((_, given),) = _merged(neo4j).values()
    assert '"***"' in given and "east" not in given
    neo4j.calls.clear()
    assert _export(server, neo4j, asked)[1]["imported"] == 3
    assert "east" in "".join(neo4j.data)


def test_a_hidden_column_is_not_exported(server, neo4j):
    asked = _query("MATCH (n:Orders) RETURN n")
    assert _export(server, neo4j, asked, role="reader")[1]["imported"] == 3
    assert "region" not in "".join(neo4j.data)


# --- the server that is written to ---------------------------------------------------------------


def test_a_statement_refused_part_way_leaves_nothing(server, neo4j):
    neo4j.refuses = '"z900"'
    asked = _query("MATCH (n:Trips) RETURN n ORDER BY n.id")
    status, said = _export(server, neo4j, asked)
    assert (status, said["code"]) == (502, "cypher.neo4j_rejected"), said
    assert neo4j.refuses in said["detail"]
    assert neo4j.paths[-1] == ("DELETE", "/db/neo4j/tx/7")
    assert not any(path.endswith("/7/commit") for _, path in neo4j.paths)


def test_a_client_that_leaves_ends_the_export_and_undoes_it(server, neo4j):
    neo4j.takes = 3.0
    body = {**_query("MATCH (n:Trips) RETURN n"), **_LOGIN, "url": neo4j.url}
    sent = json.dumps(body).encode()
    with socket.create_connection(("127.0.0.1", server.ports["http"]), timeout=60) as sock:
        sock.sendall(
            b"POST /data/neo4j-export HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: org_admin\r\n"
            b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(sent) + sent
        )
        _until(lambda: ("POST", "/db/neo4j/tx/7") in neo4j.paths)
    _until(lambda: ("DELETE", "/db/neo4j/tx/7") in neo4j.paths)
    assert not any(path.endswith("/7/commit") for _, path in neo4j.paths)


def test_a_commit_the_server_did_not_answer_may_have_been_stored(server, neo4j):
    neo4j.on_commit = lambda: None  # it closes the connection
    status, said = _export(server, neo4j, _query("MATCH (n:Orders) RETURN n"))
    assert (status, said["code"]) == (504, "cypher.neo4j_commit_unanswered"), said
    assert "may have been stored" in said["detail"]
    assert neo4j.paths[-1] == ("DELETE", "/db/neo4j/tx/7")


def test_a_commit_the_server_refuses_stored_nothing(server, neo4j):
    neo4j.refuses_commit = True
    status, said = _export(server, neo4j, _query("MATCH (n:Orders) RETURN n"))
    assert (status, said["code"]) == (502, "cypher.neo4j_rejected"), said


def test_a_client_that_leaves_during_the_commit_is_logged_as_maybe_stored(server, neo4j):
    neo4j.on_commit = lambda: time.sleep(3)
    body = {**_query("MATCH (n:Orders) RETURN n"), **_LOGIN, "url": neo4j.url}
    sent = json.dumps(body).encode()
    before = server.log_text().count("went unanswered")
    with socket.create_connection(("127.0.0.1", server.ports["http"]), timeout=60) as sock:
        sock.sendall(
            b"POST /data/neo4j-export HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: org_admin\r\n"
            b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(sent) + sent
        )
        _until(lambda: ("POST", "/db/neo4j/tx/7/commit") in neo4j.paths)
    _until(lambda: server.log_text().count("went unanswered") > before)


@pytest.mark.parametrize(
    ("slow", "maybe_stored"), [("commit", True), ("statement", False)], ids=["commit", "before"]
)
def test_an_export_whose_time_runs_out(neo4j, monkeypatch, slow, maybe_stored):
    from starlette.requests import Request

    from provisa.api.rest import graph_tools_router
    from provisa.api.rest.neo4j_read import Graph
    from provisa.api.rest.neo4j_statements import ExportedNode, ModelTypes
    from provisa.audit.context import audit_identity_scope

    if slow == "commit":
        neo4j.on_commit = lambda: time.sleep(5)
    else:
        neo4j.takes = 5.0

    async def gather(*_a, **_k):
        node = ExportedNode(id=1, label="Orders", tableLabel="", labels=[], properties={"id": 1})
        return Graph([node], [], ModelTypes({}, {}))

    monkeypatch.setattr(graph_tools_router, "gather", gather)
    monkeypatch.setattr(graph_tools_router, "_EXPORT_SECONDS", 1.5)
    body = graph_tools_router.Neo4jQueryExport(
        read="query", query="MATCH (n:Orders) RETURN n", url=neo4j.url, **_LOGIN
    )

    async def exported():
        request = Request({"type": "http", "headers": []})
        with audit_identity_scope("ann", "http"):
            return await graph_tools_router.neo4j_export(request, body)

    if not maybe_stored:
        with pytest.raises(TimeoutError):
            asyncio.run(exported())
        return
    answer = asyncio.run(exported())
    said = json.loads(bytes(answer.body))
    assert (answer.status_code, said["code"]) == (504, "cypher.neo4j_commit_unanswered")
    assert "may have been stored" in said["detail"]


def _until(true) -> None:
    end = time.monotonic() + 60
    while not true():
        assert time.monotonic() < end, "it did not come to be within 60 seconds"
        time.sleep(0.05)


def test_the_password_is_in_no_log_and_in_no_refusal(server, neo4j):
    asked = {"read": "query", **_LOGIN}  # neither a query nor an address
    status, said = _sent(server, "/data/neo4j-export", asked)
    assert status == 422
    assert _LOGIN["password"] not in json.dumps(said)
    status, said = _sent(
        server,
        "/data/neo4j-export",
        {**_query("MATCH (n:Trips) RETURN n LIMIT 1"), **_LOGIN, "url": "http://127.0.0.1:1"},
    )
    assert (status, said["code"]) == (502, "cypher.neo4j_unreachable")
    assert _LOGIN["password"] not in json.dumps(said)
    assert _LOGIN["password"] not in server.log_text()


# --- the graph session ---------------------------------------------------------------------------


def test_an_empty_session_is_refused(server, neo4j, session):
    status, said = _export(server, neo4j, {"read": "session"})
    assert (status, said["code"]) == (400, "cypher.export_empty"), said
    assert neo4j.calls == []


def test_the_session_is_exported_with_the_model_nodes_it_touches(server, neo4j, session):
    for query in (
        "CREATE (:Gizmo:Extra {name: 'g'})-[:NEXT {n: 1}]->(:Gizmo {name: 'h'})",
        "CREATE ({name: 'bare'})",
        "MATCH (t:Trips) WHERE t.id = 1 SET t:Flagged",
        "MATCH (t:Trips) WHERE t.id = 2 SET t.note = 'noted'",
        "MATCH (o:Orders), (g:Gizmo {name: 'g'}) WHERE o.id = 3 CREATE (g)-[:ABOUT {w: 2}]->(o)",
    ):
        _cypher(server, query)
    status, said = _export(server, neo4j, {"read": "session"})
    assert (status, said["errors"]) == (200, []), said
    nodes = _merged(neo4j)
    by_text = {
        text: named + given
        for text in ('"g"', '"h"', '"bare"', '"z1"', '"z2"', '"north"')
        for named, given in nodes.values()
        if text in given
    }
    assert len(nodes) == len(by_text) == 6, nodes
    assert by_text['"g"'].startswith(":`Gizmo` SET n:`Extra`")
    assert by_text['"bare"'].startswith(" SET")
    # A model node is known by its own label, as an export of the model writes it.
    assert ":`Flagged`" in by_text['"z1"'] and not by_text['"z1"'].startswith(":`Flagged`")
    assert '"noted"' in by_text['"z2"']
    related = _related(neo4j)
    assert len(related) == 2, related
    assert sum(":`NEXT`" in r and "1" in r for r in related) == 1
    assert sum(":`ABOUT`" in r and "2" in r for r in related) == 1


def test_a_node_read_by_a_session_label_is_the_node_its_own_label_names(server, neo4j, session):
    _cypher(server, "MATCH (t:Trips) WHERE t.id = 1 SET t:Flagged")
    written = {}
    for label in ("Trips", "Flagged"):
        neo4j.calls.clear()
        asked = _query(f"MATCH (t:{label})-[r]->(:Orders) WHERE t.id = 1 RETURN t, r")
        status, said = _export(server, neo4j, asked)
        assert status == 200, said
        written[label] = {i: named for i, (named, _) in _merged(neo4j).items()}
        assert len(written[label]) == 2
        assert sum(":`Flagged`" in given for _, given in _merged(neo4j).values()) == 1
        (related,) = _related(neo4j)
        assert ":`Flagged`" not in related
    assert written["Flagged"] == written["Trips"]


def test_a_query_is_read_as_its_session_sees_it(server, neo4j, session):
    _cypher(server, "CREATE (:Gizmo {name: 'g'})")
    status, said = _export(server, neo4j, _query("MATCH (g:Gizmo) RETURN g"))
    assert (status, said["imported"]) == (200, 1), said
    ((named, _),) = _merged(neo4j).values()
    assert named == ":`Gizmo`"


def test_the_session_is_read_as_the_role(server, neo4j, session):
    _cypher(server, "MATCH (o:Orders) SET o:Flagged")
    status, said = _export(server, neo4j, {"read": "session"}, role="masked")
    assert (status, said["imported"]) == (200, 1), said
    assert "***" in "".join(neo4j.data) and "east" not in "".join(neo4j.data)
