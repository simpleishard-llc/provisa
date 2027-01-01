# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8c2a71-9d64-4b0e-a5c2-7e1b9d40f6a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: ``MATCH (a:L), (b:L) WHERE ... CREATE (a)-[:R]->(b)``, as a Neo4j client adds a
relationship, is a governed write over HTTP and Bolt (REQ-665, REQ-394), and the WHERE of a SET or
a DELETE takes a quantifier and a list comprehension (REQ-913).

Its ends are read as the role reads them: a row its row rule hides is no end, a masked column or a
join no approved relationship makes is refused as the read refuses it, and a role without the
write right writes nothing (REQ-041, REQ-038, REQ-2074).
"""

# Requirements: REQ-038, REQ-041, REQ-394, REQ-665, REQ-913, REQ-2074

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
_WRITER = "link_writer"
_READER = "link_reader"


def _table(name: str, keys: tuple[str, ...], *columns: tuple[str, str], masked: str = "") -> dict:
    """A table the writer writes and the reader reads with no grant to write it (REQ-2074);
    ``masked``: a column both read masked (REQ-038)."""
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": c,
                "data_type": t,
                "visible_to": [_WRITER, _READER],
                "is_primary_key": c in keys,
                **(
                    {"masks": [{"mask": {"type": "constant", "value": "xxx"}}]}
                    if c == masked
                    else {}
                ),
            }
            for c, t in columns
        ],
        "write_grants": config_write_grants([_WRITER], [c for c, _t in columns if c != masked]),
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table(
                    "items",
                    ("id",),
                    ("id", "integer"),
                    ("name", "varchar"),
                    ("code", "varchar"),
                    ("n", "integer"),
                    masked="code",
                ),
                _table(
                    "item_links", ("from_id", "to_id"), ("from_id", "integer"), ("to_id", "integer")
                ),
            ],
            "relationships": [
                {
                    "id": "item_links",
                    "source_table_id": "items",
                    "target_table_id": "items",
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "one-to-many",
                    "alias": "LINKS",
                    "via_table": "item_links",
                    "via_source_column": "from_id",
                    "via_target_column": "to_id",
                    "via_label_source": "fixed",
                }
            ],
            "roles": [
                {
                    "description": "Writes items and their links.",
                    "id": _WRITER,
                    "capabilities": ["query_development", "full_results", "catalog_read", "write"],
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                },
                {
                    "description": "Reads items and writes nothing.",
                    "id": _READER,
                    "capabilities": ["query_development", "full_results", "catalog_read"],
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                },
            ],
            # REQ-041: a row the writer may not see is a row it may not write, nor relate.
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "items",
                    "role_id": _WRITER,
                    "filter": "name <> 'hidden'",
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
                "CREATE TABLE public.items (id integer PRIMARY KEY, name text, code text, n integer)",
                "CREATE TABLE public.item_links (from_id integer, to_id integer, "
                "PRIMARY KEY (from_id, to_id))",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


@pytest.fixture
def db(server):
    """The source's tables, filled for one test and emptied after it."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO public.items VALUES (1, 'one', 'c1', 0), (2, 'two', 'c2', 0), "
                "(3, 'three', 'c3', 0), (4, 'hidden', 'c4', 0)"
            )
        )
    try:
        yield engine
    finally:
        with engine.connect() as conn:
            conn.execute(sa.text("TRUNCATE public.items, public.item_links"))
        engine.dispose()


def _held(engine, query: str) -> set:
    with engine.connect() as conn:
        return {tuple(r) for r in conn.execute(sa.text(query))}


def _links(engine) -> set:
    return _held(engine, "SELECT from_id, to_id FROM public.item_links")


def _numbers(engine) -> dict:
    return dict(_held(engine, "SELECT name, n FROM public.items"))


def _http(server, statement: str, role: str = _WRITER, **params) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.ports['http']}/data/cypher",
        data=json.dumps({"query": statement, "variables": params}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role, "Connection": "close"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _bolt(server, statement: str, role: str = _WRITER, **params) -> list[dict]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(role, "")
    ) as driver:
        with driver.session() as session:
            return [r.data() for r in session.run(statement, params)]


def _writer(server, surface: str):
    def write(statement: str, **params) -> None:
        if surface == "bolt":
            _bolt(server, statement, **params)
            return
        status, answer = _http(server, statement, **params)
        assert status == 200, answer

    return write


def _ids(server) -> dict[str, int]:
    status, answer = _http(server, "MATCH (n:Items) RETURN n.name AS name, id(n) AS id", _READER)
    assert status == 200, answer
    return {r["name"]: r["id"] for r in answer["rows"]}


@pytest.mark.parametrize("surface", ["http", "bolt"])
def test_a_relationship_is_created_between_the_nodes_a_where_matches(server, db, surface):
    write = _writer(server, surface)
    ids = _ids(server)
    write(
        "MATCH (a:Items), (b:Items) WHERE id(a) = $a AND elementId(b) = $b "
        "CREATE (a)-[:LINKS]->(b)",
        a=ids["one"],
        b=str(ids["two"]),
    )
    assert _links(db) == {(1, 2)}
    # Ends related by a relationship are read together, with a quantifier over a list the
    # client gives: the link back.
    write(
        "MATCH (a:Items)-[:LINKS]->(b:Items) WHERE a.name = 'one' "
        "AND any(x IN $names WHERE x = b.name) CREATE (b)-[:LINKS]->(a)",
        names=["two", "nobody"],
    )
    assert _links(db) == {(1, 2), (2, 1)}
    # A row the writer's row rule hides is no end: by its number, or among others.
    write(
        "MATCH (a:Items), (b:Items) WHERE id(a) = $a AND b.name IN ['two', 'three'] "
        "CREATE (a)-[:LINKS]->(b)",
        a=ids["hidden"],
    )
    write(
        "MATCH (a:Items {name: 'two'}) MATCH (b:Items) WHERE b.name IN ['hidden', 'three'] "
        "CREATE (a)-[:LINKS]->(b)"
    )
    assert _links(db) == {(1, 2), (2, 1), (2, 3)}
    # A masked column is no condition a read of the role takes (V005): nor a write's.
    masked = "MATCH (a:Items), (b:Items) WHERE a.code = 'c3' AND b.id = 1 CREATE (a)-[:LINKS]->(b)"
    if surface == "http":
        status, refused = _http(server, masked)
        assert (status, refused["code"]) == (403, "cypher.access_violations"), refused
        assert "V005" in json.dumps(refused), refused
    else:
        from neo4j.exceptions import Forbidden

        with pytest.raises(Forbidden, match="V005"):
            _bolt(server, masked)
    assert _links(db) == {(1, 2), (2, 1), (2, 3)}


@pytest.mark.parametrize("surface", ["http", "bolt"])
def test_ends_a_read_may_not_join_are_refused_by_name(server, db, surface):
    """Two tables a condition other than an approved relationship's equality relates are no read
    the role is served (V002), so the write that would read them is refused, writing nothing."""
    statement = "MATCH (a:Items), (b:Items) WHERE b.id < a.id CREATE (a)-[:LINKS]->(b)"
    if surface == "http":
        status, refused = _http(server, statement)
        assert (status, refused["code"]) == (403, "cypher.access_violations"), refused
    else:
        from neo4j.exceptions import Forbidden

        with pytest.raises(Forbidden, match="V002"):
            _bolt(server, statement)
    assert _links(db) == set()


def test_a_role_without_the_write_right_creates_no_relationship(server, db):
    statement = "MATCH (a:Items), (b:Items) WHERE a.id = 1 AND b.id = 3 CREATE (a)-[:LINKS]->(b)"
    status, refused = _http(server, statement, _READER)
    assert status == 403, refused
    with pytest.raises(Exception, match="(?i)permission|denied|refused|write"):
        _bolt(server, statement, _READER)
    assert _links(db) == set()


@pytest.mark.parametrize("surface", ["http", "bolt"])
def test_a_list_in_the_where_of_a_set_and_a_delete(server, db, surface):
    write = _writer(server, surface)
    # An item named as a column is the item, never the column.
    write(
        "MATCH (n:Items) WHERE any(name IN $names WHERE name = n.name) SET n.n = 5",
        names=["one", "hidden"],
    )
    assert _numbers(db) == {"one": 5, "two": 0, "three": 0, "hidden": 0}
    write(
        "MATCH (n:Items) WHERE size([x IN $names WHERE x = n.name]) > 0 SET n.n = 6",
        names=["two", "hidden"],
    )
    write("MATCH (n:Items) WHERE n.name IN [x IN $names | toLower(x)] SET n.n = 7", names=["THREE"])
    assert _numbers(db) == {"one": 5, "two": 6, "three": 7, "hidden": 0}
    ids = _ids(server)
    write("MATCH (n:Items) WHERE any(x IN $ids WHERE x = id(n)) DELETE n", ids=[ids["one"]])
    write("MATCH (n:Items) WHERE none(x IN $keep WHERE x = n.name) DELETE n", keep=["two"])
    assert _numbers(db) == {"two": 6, "hidden": 0}
