# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2b9c71-4a8d-4f03-b6e1-7c9d2a0f3b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a role's row cap bounds the final answer of a statement over a command's rows,
after the statement orders and limits them, on every surface that reaches the command (REQ-005,
REQ-2448).

``capped`` holds no FULL_RESULTS and a cap of 5 rows. Its graph of 4 people and 4 teams is 8
nodes, each label read within the cap; every person is in team 4, the node PageRank ranks first,
and the last node the projection holds. ``events`` has 8 rows, more than the cap: a projection of
them would be built from the first 5, so it is refused by name. The command ``ranked`` answers
those 8 rows on every surface (the gds procedures are called over Cypher and Bolt only).
"""

# Requirements: REQ-005, REQ-2448

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "capped"
_CAP = 5


def _table(name: str, *columns: tuple[str, str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": c, "data_type": t, "visible_to": [_ROLE], "is_primary_key": c == "id"}
            for c, t in columns
        ],
    }


def _command(name: str, table: str) -> dict:
    return {
        "name": name,
        "source_id": "sales-pg",
        "schema": "public",
        "function_name": name,
        "returns": "",
        "kind": "query",
        "impl_kind": "source_query",
        "binding": {"sql": f"SELECT id, name FROM public.{table}"},
        "domain_id": "sales",
        "visible_to": [_ROLE],
        "arguments": [],
        "output_columns": [
            {"name": "id", "type": "integer"},
            {"name": "name", "type": "text"},
        ],
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table("people", ("id", "integer"), ("name", "varchar"), ("team_id", "integer")),
                _table("teams", ("id", "integer"), ("name", "varchar")),
                _table("events", ("id", "integer"), ("name", "varchar")),
                _table("many", ("id", "integer"), ("name", "varchar")),
                {
                    **_table("copies", ("id", "integer"), ("name", "varchar")),
                    "write_grants": config_write_grants([_ROLE], ["id", "name"]),
                },
            ],
            "relationships": [
                {
                    "id": "people-team",
                    "source_table_id": "people",
                    "source_column": "team_id",
                    "target_table_id": "teams",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "team",
                }
            ],
            # A command every surface reaches whose rows are more than the cap: native SQL run
            # on the source, so only its governance caps them (REQ-1988).
            "functions": [
                _command("ranked", "events"),
                _command("ranked_many", "many"),
            ],
            "roles": [
                {
                    "description": "Reads under a row cap of its own.",
                    "id": _ROLE,
                    "capabilities": [
                        "query_development",
                        "catalog_read",
                        "command_execution",
                        "write",
                    ],
                    # The gds procedures are meta commands granted to viewer, developer's parent.
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                    "max_rows": _CAP,
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for statement in (
                "CREATE TABLE public.teams (id integer PRIMARY KEY, name text)",
                "INSERT INTO public.teams VALUES (1, 't1'), (2, 't2'), (3, 't3'), (4, 't4')",
                "CREATE TABLE public.people (id integer PRIMARY KEY, name text, team_id integer)",
                "INSERT INTO public.people VALUES (1, 'p1', 4), (2, 'p2', 4), (3, 'p3', 4), "
                "(4, 'p4', 4)",
                "CREATE TABLE public.events (id integer PRIMARY KEY, name text)",
                "INSERT INTO public.events SELECT i, 'e' || i FROM generate_series(1, 8) i",
                "CREATE TABLE public.many (id integer PRIMARY KEY, name text)",
                "INSERT INTO public.many SELECT i, 'm' || i FROM generate_series(1, 3000) i",
                "CREATE TABLE public.copies (id integer PRIMARY KEY, name text)",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _call(boot, path: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": _ROLE},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _rows(answer: dict) -> list[dict]:
    return [
        r if isinstance(r, dict) else dict(zip(answer["columns"], r, strict=True))
        for r in answer["rows"]
    ]


def _cypher(boot, statement: str) -> list[dict]:
    status, answer = _call(boot, "/data/cypher", {"query": statement})
    assert status == 200, answer
    return _rows(answer)


def _sql(boot, statement: str) -> list[dict]:
    status, answer = _call(boot, "/data/sql", {"sql": statement})
    assert status == 200, answer
    return answer["data"]["sql"]


def _bolt(boot, statements: list[str], params: dict | None = None) -> list[list[dict]]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, "")) as driver:
        with driver.session() as session:
            return [[r.data() for r in session.run(s, params)] for s in statements]


def _pgwire(boot, statements: list[str]) -> list[list[tuple]]:
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=_ROLE,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        return [conn.execute(s).fetchall() for s in statements]  # pyright: ignore[reportArgumentType]


_PROJECT = "CALL gds.graph.project('g', ['Sales:People', 'Sales:Teams'], '*')"
_TOP = (
    "CALL gds.pageRank.stream('g') YIELD nodeId, score "
    "RETURN gds.util.asNode(nodeId).name AS name ORDER BY score DESC LIMIT 1"
)
_ALL = "CALL gds.pageRank.stream('g') YIELD nodeId, score RETURN nodeId, score LIMIT 100"
_COUNT = "CALL gds.pageRank.stream('g') YIELD nodeId RETURN count(*) AS n"


def _clear(boot) -> None:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher/session",
        headers={"x-provisa-role": _ROLE},
        method="DELETE",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        assert json.loads(resp.read().decode()) == {"cleared": True}


@pytest.fixture
def projected(server):
    (made,) = _cypher(server, _PROJECT)
    assert made["nodeCount"] == 8, made
    try:
        yield server
    finally:
        _clear(server)


def test_cypher_over_http_ranks_every_node_and_answers_within_the_cap(projected):
    assert _cypher(projected, _TOP) == [{"name": "t4"}]
    assert len(_cypher(projected, _ALL)) == _CAP
    assert _cypher(projected, _COUNT) == [{"n": _CAP}]


def test_cypher_over_bolt_ranks_every_node_and_answers_within_the_cap(server):
    made, top, every, counted, _cleared = _bolt(
        server, [_PROJECT, _TOP, _ALL, _COUNT, "CALL gds.graph.drop('g')"]
    )
    assert made[0]["nodeCount"] == 8
    assert top == [{"name": "t4"}]
    assert len(every) == _CAP
    assert counted == [{"n": _CAP}]


_RANKED_TOP = "SELECT id FROM ranked() ORDER BY id DESC LIMIT 2"
_RANKED_ALL = "SELECT * FROM ranked() ORDER BY id DESC"
_RANKED_MANY = "SELECT * FROM ranked() LIMIT 100"
_RANKED_COUNT = "SELECT count(*) AS n FROM ranked()"
_RANKED_PAGE = "SELECT id FROM ranked() ORDER BY id OFFSET 5"


def test_sql_over_http_orders_every_row_and_answers_within_the_cap(server):
    assert _sql(server, _RANKED_TOP) == [{"id": 8}, {"id": 7}]
    assert [r["id"] for r in _sql(server, _RANKED_ALL)] == [8, 7, 6, 5, 4]
    assert len(_sql(server, _RANKED_MANY)) == _CAP
    assert _sql(server, _RANKED_COUNT) == [{"n": _CAP}]
    assert _sql(server, _RANKED_PAGE) == []


def test_sql_over_pgwire_orders_every_row_and_answers_within_the_cap(server):
    top, every, many, counted, page = _pgwire(
        server, [_RANKED_TOP, _RANKED_ALL, _RANKED_MANY, _RANKED_COUNT, _RANKED_PAGE]
    )
    assert top == [(8,), (7,)]
    assert [r[0] for r in every] == [8, 7, 6, 5, 4]
    assert len(many) == _CAP
    assert counted == [(_CAP,)]
    assert page == []


def _graphql(boot, query: str) -> list[dict]:
    status, answer = _call(boot, "/data/graphql", {"query": query})
    assert status == 200 and not answer.get("errors"), answer
    return answer["data"]["s__ranked"]


def test_graphql_orders_every_row_and_answers_within_the_cap(server):
    top = _graphql(server, '{ s__ranked(order_by: "id desc", limit: 2) }')
    assert [r["id"] for r in top] == [8, 7]
    assert [r["id"] for r in _graphql(server, '{ s__ranked(order_by: "id desc") }')] == [
        8,
        7,
        6,
        5,
        4,
    ]
    assert len(_graphql(server, "{ s__ranked(limit: 100) }")) == _CAP
    assert _graphql(server, "{ s__ranked(offset: 5) }") == []


_CYPHER_RANKED_TOP = "CALL ranked() YIELD id RETURN id ORDER BY id DESC LIMIT 2"
_CYPHER_RANKED_COUNT = "CALL ranked() YIELD id RETURN count(*) AS n"


def test_cypher_orders_a_commands_every_row_over_http_and_bolt(server):
    assert _cypher(server, _CYPHER_RANKED_TOP) == [{"id": 8}, {"id": 7}]
    assert _cypher(server, _CYPHER_RANKED_COUNT) == [{"n": _CAP}]
    top, counted = _bolt(server, [_CYPHER_RANKED_TOP, _CYPHER_RANKED_COUNT])
    assert top == [{"id": 8}, {"id": 7}]
    assert counted == [{"n": _CAP}]


_MANY_TOP = (
    "CALL ranked_many() YIELD id, name WHERE id < $below RETURN name, id ORDER BY id DESC LIMIT 2"
)


def test_many_rows_bound_to_the_statement_are_answered_beside_its_own_values(server):
    """More rows than are written in a statement (compiler.given_rows), over HTTP and over Bolt,
    the statement binding a value of the client's too; and the rows governed on their own."""
    top = [{"name": "m2989", "id": 2989}, {"name": "m2988", "id": 2988}]
    for _ in range(2):  # the second is translated anew: one call's rows are never kept
        status, answer = _call(
            server, "/data/cypher", {"query": _MANY_TOP, "variables": {"below": 2990}}
        )
        assert status == 200, answer
        assert _rows(answer) == top
    assert _bolt(server, [_MANY_TOP], {"below": 2990}) == [top]
    alone = _sql(server, "SELECT * FROM ranked_many()")
    assert len(alone) == _CAP and all(r["name"] == f"m{r['id']}" for r in alone)


def test_a_projection_past_the_cap_is_refused_by_name(server):
    status, answer = _call(
        server, "/data/cypher", {"query": "CALL gds.graph.project('ev', 'Sales:Events', '*')"}
    )
    assert status == 400, answer
    assert "gds.projection_over_row_cap" in json.dumps(answer), answer
    status, answer = _call(
        server,
        "/data/cypher",
        {
            "query": "CALL gds.graph.project.cypher('ev', 'MATCH (e:Events) RETURN id(e) AS id', "
            "'MATCH (e:Events) WHERE false RETURN id(e) AS source, id(e) AS target')"
        },
    )
    assert status == 400, answer
    assert "gds.projection_over_row_cap" in json.dumps(answer), answer


def test_a_write_of_a_commands_rows_writes_no_more_than_the_cap(server):
    """A write that wraps the command reads its rows capped, as before: the table it writes
    holds no row past the cap, however the role counts them after."""
    status, answer = _call(
        server, "/data/sql", {"sql": "INSERT INTO copies (id, name) SELECT id, name FROM ranked()"}
    )
    assert status == 200, answer
    assert _sql(server, "SELECT count(*) AS n FROM copies") == [{"n": _CAP}]
