# Copyright (c) 2026 Kenneth Stott
# Canary: 8bf5a1a0-abdf-4eb7-bc83-d458c9f7eb4e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship between two model nodes is the model's by its type and the two tables it joins,
alike over HTTP and Bolt (REQ-665, amended 2026-12-29; REQ-2176): the model's HAS relates makers to
parts through a junction table, so HAS from a maker to a town is kept in the graph session, read
beside the model's, and never written to the source."""

# Requirements: REQ-665, REQ-2176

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
_WRITER = "has_writer"
_NO_TOWNS = "has_no_towns"
_GUARDED = "has_guarded"
_RULED = "has_ruled"


def _table(name: str, keys: tuple[str, ...], *columns: tuple[str, str], roles=()) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": c, "data_type": t, "visible_to": list(roles), "is_primary_key": c in keys}
            for c, t in columns
        ],
        "write_grants": config_write_grants([_WRITER, _GUARDED], [c for c, _t in columns]),
    }


def _stalls() -> dict:
    """A table the writer reads whole, and ``_RULED`` with its first row alone (rls_rules), its
    name masked and its secret hidden."""
    table = _table(
        "stalls",
        ("id",),
        ("id", "integer"),
        ("name", "varchar"),
        ("secret", "varchar"),
        roles=(_WRITER, _RULED),
    )
    _, name, secret = table["columns"]
    name["masks"] = [
        {"to": [_WRITER], "mask": None},
        {"mask": {"type": "constant", "value": "MASKED"}},
    ]
    secret["visible_to"] = [_WRITER]
    return table


def _role(role_id: str, what: str, *, any_join: bool = True) -> dict:
    """``any_join``: it holds ignore_relationships, as the shipped modeler does. Makers and towns
    have no registered relationship, so REQ-603 refuses a role without it any read of both."""
    return {
        "description": what,
        "id": role_id,
        "capabilities": ["query_development", "full_results", "catalog_read", "write"]
        + ["ignore_relationships"] * any_join,
        "parents": ["developer", "data_writer"] + ["modeler"] * any_join,
        "domain_access": ["*"],
    }


@pytest.fixture(scope="module")
def server():
    both = (_WRITER, _NO_TOWNS, _GUARDED, _RULED)
    named = (("id", "integer"), ("name", "varchar"))
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table("makers", ("id",), *named, roles=both),
                _table("parts", ("id",), *named, roles=both),
                _table("towns", ("id",), *named, roles=(_WRITER, _GUARDED)),
                _stalls(),
                _table(
                    "maker_parts",
                    ("maker_id", "part_id"),
                    ("maker_id", "integer"),
                    ("part_id", "integer"),
                    roles=both,
                ),
            ],
            "relationships": [
                {
                    "id": "maker_parts",
                    "source_table_id": "makers",
                    "target_table_id": "parts",
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "one-to-many",
                    "alias": "HAS",
                    "via_table": "maker_parts",
                    "via_source_column": "maker_id",
                    "via_target_column": "part_id",
                    "via_label_source": "fixed",
                }
            ],
            "roles": [
                _role(_WRITER, "Reads and writes every table."),
                _role(_NO_TOWNS, "Reads no town."),
                _role(_GUARDED, "Relates tables by registered relationships.", any_join=False),
                _role(_RULED, "Relates them so, under rules of its own.", any_join=False),
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "stalls",
                    "role_id": _RULED,
                    "filter": "id <> 2",
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for name in ("makers", "parts", "towns"):
                conn.execute(
                    sa.text(f"CREATE TABLE public.{name} (id integer PRIMARY KEY, name text)")
                )
                conn.execute(
                    sa.text(f"INSERT INTO public.{name} VALUES (1, '{name}-1'), (2, '{name}-2')")
                )
            conn.execute(
                sa.text(
                    "CREATE TABLE public.stalls (id integer PRIMARY KEY, name text, secret text)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO public.stalls VALUES (1, 'stall-1', 'shut'), (2, 'stall-2', 'shut')"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE TABLE public.maker_parts (maker_id integer, part_id integer, "
                    "PRIMARY KEY (maker_id, part_id))"
                )
            )
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _request(server, method: str, path: str, body: dict | None, role: str) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role, "Connection": "close"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise AssertionError(exc.read().decode()) from exc


@pytest.fixture
def held(server):
    """The junction's rows, which each test begins with one of; the session ends after it."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("INSERT INTO public.maker_parts VALUES (1, 1)"))

    def rows() -> set:
        with engine.connect() as conn:
            found = conn.execute(sa.text("SELECT maker_id, part_id FROM public.maker_parts"))
            return {tuple(r) for r in found}

    try:
        yield rows
    finally:
        _request(server, "DELETE", "/data/cypher/session", None, _WRITER)
        with engine.connect() as conn:
            conn.execute(sa.text("TRUNCATE public.maker_parts"))
        engine.dispose()


def _http(server, statement: str, role: str) -> list[tuple]:
    answer = _request(server, "POST", "/data/cypher", {"query": statement}, role)
    return sorted(tuple(r.values()) for r in answer.get("rows", []))


def _bolt(server, statement: str, role: str) -> list[tuple]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(role, "")
    ) as driver:
        with driver.session() as session:
            return sorted(tuple(r.values()) for r in session.run(statement))


_HOPS = "MATCH (m:Makers)-[:HAS]->(x) RETURN m.name AS m, x.name AS x"


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_a_model_type_between_other_tables_is_kept_in_the_session(server, held, run, verb):
    run(
        server,
        f"MATCH (m:Makers {{id: 1}}), (t:Towns {{id: 1}}) {verb} (m)-[:HAS]->(t)",
        _WRITER,
    )
    assert held() == {(1, 1)}
    both = [("makers-1", "parts-1"), ("makers-1", "towns-1")]
    assert run(server, _HOPS, _WRITER) == both
    assert run(server, "MATCH (n)-[:HAS]->(x) RETURN n.name AS n, x.name AS x", _WRITER) == both
    assert run(server, "MATCH (m:Makers) RETURN count(m) AS n", _WRITER) == [(2,)]
    # By its domain and table: (m:Makers) alone is not taken for a model's start while the session
    # holds anything (path_functions._on_model), whatever the relationship.
    walk = "MATCH (m:Sales:Makers {id: 1})-[:HAS*1..2]->(x) RETURN x.name AS x"
    assert run(server, walk, _WRITER) == [("parts-1",), ("towns-1",)]
    # A role that reads no town reads nothing of it, in the same principal's session.
    assert run(server, _HOPS, _NO_TOWNS) == both[:1]
    count = "MATCH ()-[r:HAS]->() RETURN count(r) AS n"
    assert run(server, count, _NO_TOWNS) == [(1,)]
    # Between the model's own tables it is still the junction's row.
    run(
        server,
        f"MATCH (m:Makers {{id: 2}}), (p:Parts {{id: 2}}) {verb} (m)-[:HAS]->(p)",
        _WRITER,
    )
    assert held() == {(1, 1), (2, 2)}
    run(server, "MATCH (:Makers)-[r:HAS]->(:Towns) DELETE r", _WRITER)
    assert run(server, _HOPS, _WRITER) == [("makers-1", "parts-1"), ("makers-2", "parts-2")]
    assert held() == {(1, 1), (2, 2)}


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
def test_a_create_of_both_kinds_writes_each_where_it_belongs(server, held, run):
    run(
        server,
        "MATCH (m:Makers {id: 2}), (p:Parts {id: 2}), (t:Towns {id: 2}) "
        "CREATE (m)-[:HAS]->(p), (m)-[:HAS]->(t)",
        _WRITER,
    )
    assert held() == {(1, 1), (2, 2)}
    assert run(server, _HOPS, _WRITER) == [
        ("makers-1", "parts-1"),
        ("makers-2", "parts-2"),
        ("makers-2", "towns-2"),
    ]


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
def test_merges_of_the_ends_and_the_relationship_make_it_once(server, held, run):
    for _ in range(2):
        run(
            server,
            "MERGE (m:Makers {id: 1}) MERGE (t:Towns {id: 1}) MERGE (m)-[:HAS {since: 3}]->(t)",
            _WRITER,
        )
    assert held() == {(1, 1)}
    since = "MATCH (m:Makers)-[r:HAS]->(t:Towns) RETURN t.name AS t, r.since AS n"
    assert run(server, since, _WRITER) == [("towns-1", 3)]


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_the_row_matched_decides_an_end_with_no_label(server, held, run, verb):
    run(
        server,
        "MATCH (m:Makers {id: 2}), (x) WHERE x.name IN ['parts-2', 'towns-2'] "
        f"{verb} (m)-[:HAS]->(x)",
        _WRITER,
    )
    assert held() == {(1, 1), (2, 2)}
    assert run(server, _HOPS, _WRITER) == [
        ("makers-1", "parts-1"),
        ("makers-2", "parts-2"),
        ("makers-2", "towns-2"),
    ]


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
@pytest.mark.parametrize("rel_type", ["HAS", "LIKES"])
def test_a_role_held_to_registered_relationships_is_refused_by_name(server, held, run, rel_type):
    # REQ-603: whatever the type, the model's or a free one, matching both nodes is a join of two
    # tables with no registered relationship. Nothing is written or kept.
    with pytest.raises(Exception, match="Invalid JOIN: makers and towns"):
        run(
            server,
            f"MATCH (m:Makers {{id: 1}}), (t:Towns {{id: 1}}) CREATE (m)-[:{rel_type}]->(t)",
            _GUARDED,
        )
    assert held() == {(1, 1)}
    assert run(server, _HOPS, _WRITER) == [("makers-1", "parts-1")]


def _http_drawn(server, shown: list[int], role: str) -> list[tuple]:
    """The relationships the Cypher page draws among the nodes ``shown`` (REQ-345)."""
    nodes = [{"label": "", "id": i} for i in shown]
    answer = _request(server, "POST", "/data/impute-relationships", {"nodes": nodes}, role)
    assert answer["unread"] == []
    found = [r["node"] for r in answer["rows"] if "startNode" in r["node"]]
    return sorted((e["type"], e["start"], e["end"]) for e in found)


def _bolt_drawn(server, shown: list[int], role: str) -> list[tuple]:
    """What Neo4j Browser's own probe draws among them."""
    from neo4j import GraphDatabase

    probe = "MATCH (a)-[r]->(b) WHERE id(a) IN $existingNodeIds AND id(b) IN $newNodeIds RETURN r"
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(role, "")
    ) as driver:
        with driver.session() as session:
            found = list(session.run(probe, existingNodeIds=[], newNodeIds=shown))
    return sorted((r["r"].type, r["r"].start_node.id, r["r"].end_node.id) for r in found)


@pytest.mark.parametrize(
    "run, drawn", [(_http, _http_drawn), (_bolt, _bolt_drawn)], ids=["http", "bolt"]
)
@pytest.mark.parametrize("rel_type", ["HAS", "LIKES"])
def test_a_sessions_own_relationship_is_approved_for_it(server, held, run, drawn, rel_type):
    """REQ-665: a role held to registered relationships matches and is drawn the relationship its
    session holds between two tables the model does not relate, and no other rows of them."""
    matched = f"MATCH (m:Makers)-[:{rel_type}]->(t:Towns) RETURN m.name AS m, t.name AS t"
    refused = "Invalid JOIN"

    def none_held():
        # The model's HAS is between other tables, so it gives no row; no model has a LIKES.
        if rel_type == "HAS":
            assert run(server, matched, _GUARDED) == []
            return
        with pytest.raises(Exception, match="no relationship type"):
            run(server, matched, _GUARDED)

    none_held()
    run(
        server,
        f"MATCH (m:Makers {{id: 1}}), (t:Towns {{id: 1}}) CREATE (m)-[:{rel_type}]->(t)",
        _WRITER,
    )
    assert run(server, matched, _GUARDED) == [("makers-1", "towns-1")]
    ((maker,),) = run(server, "MATCH (m:Makers {id: 1}) RETURN id(m) AS i", _GUARDED)
    ((town,),) = run(server, "MATCH (t:Towns {id: 1}) RETURN id(t) AS i", _GUARDED)
    assert drawn(server, [maker, town], _GUARDED) == [(rel_type, maker, town)]
    for other in (
        "MATCH (m:Makers), (t:Towns) RETURN m.name AS m, t.name AS t",
        "MATCH (m:Makers), (t:Towns) WHERE m.id = t.id RETURN m.name AS m, t.name AS t",
        f"MATCH (:Makers)-[:{rel_type}]->(:Towns), (m:Makers), (t:Towns) "
        "RETURN m.name AS m, t.name AS t",
    ):
        with pytest.raises(Exception, match=refused):
            run(server, other, _GUARDED)
    with pytest.raises(AssertionError, match=refused):
        plain = "SELECT m.name, t.name FROM sales.makers m JOIN sales.towns t ON m.id = t.id"
        _request(server, "POST", "/data/sql", {"sql": plain}, _GUARDED)
    _request(server, "DELETE", "/data/cypher/session", None, _WRITER)
    none_held()


@pytest.mark.parametrize("run", [_http, _bolt], ids=["http", "bolt"])
def test_each_table_keeps_its_rules_along_a_sessions_relationship(server, held, run):
    """REQ-665: approved, it widens nothing the role reads of either table."""
    for stall in (1, 2):
        run(
            server,
            f"MATCH (m:Makers {{id: 1}}), (s:Stalls {{id: {stall}}}) CREATE (m)-[:LIKES]->(s)",
            _WRITER,
        )
    read = "MATCH (m:Makers)-[:LIKES]->(s:Stalls) RETURN m.name AS m, s.name AS s"
    assert run(server, read, _WRITER) == [("makers-1", "stall-1"), ("makers-1", "stall-2")]
    assert run(server, read, _RULED) == [("makers-1", "MASKED")]
    whole = "MATCH (:Makers)-[:LIKES]->(s:Stalls {id: 1}) RETURN s"
    assert "shut" in str(run(server, whole, _WRITER))
    assert "shut" not in str(run(server, whole, _RULED))
