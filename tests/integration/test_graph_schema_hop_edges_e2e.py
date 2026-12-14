# Copyright (c) 2026 Kenneth Stott
# Canary: 7071cbb0-a783-4542-b72f-136c127b5fda
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which edges the graph serves of the relationships registered, on a real server: every one of
several leading to the same table, none through a junction the role is served no column of, and one
that joins on a key inside a JSON column by that key (REQ-351, REQ-1132, REQ-1586). A lookup's
label is a datatype property of the rows referencing it in the RDF export (REQ-2371)."""

# Requirements: REQ-347, REQ-351, REQ-1132, REQ-1586, REQ-2135, REQ-2165, REQ-2371

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from rdflib import Graph, URIRef

from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_ADMIN = "org_admin"
#: Served every table but the junction ``reviews``, of which no column is granted to it.
_NARROW = "narrow"
_BASE = "http://hops.test"

_DDL = """
CREATE TABLE venues (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE people (code TEXT PRIMARY KEY, name TEXT);
CREATE TABLE papers (id INTEGER PRIMARY KEY, venue_id INTEGER, meta TEXT);
CREATE TABLE talks (id INTEGER PRIMARY KEY, venue_id INTEGER);
CREATE TABLE moves (id INTEGER PRIMARY KEY, paper_id INTEGER, from_venue INTEGER, to_venue INTEGER);
CREATE TABLE reviews (id INTEGER PRIMARY KEY, paper_id INTEGER, person_code TEXT, verdict TEXT);
INSERT INTO venues VALUES (1, 'north'), (2, 'south'), (3, 'east');
INSERT INTO people VALUES ('p1', 'ada'), ('p2', 'bea');
INSERT INTO papers VALUES (10, 1, '{"editor": "p2"}'), (11, 2, '{"editor": "p1"}');
INSERT INTO talks VALUES (20, 1);
INSERT INTO moves VALUES (30, 10, 2, 3);
INSERT INTO reviews VALUES (40, 10, 'p1', 'accept');
"""

_COLUMNS = {
    "venues": {"id": "integer", "name": "varchar"},
    "people": {"code": "varchar", "name": "varchar"},
    "papers": {"id": "integer", "venue_id": "integer", "meta": "varchar"},
    "talks": {"id": "integer", "venue_id": "integer"},
    "moves": {
        "id": "integer",
        "paper_id": "integer",
        "from_venue": "integer",
        "to_venue": "integer",
    },
    "reviews": {
        "id": "integer",
        "paper_id": "integer",
        "person_code": "varchar",
        "verdict": "varchar",
    },
}


def _relationship(
    rel_id: str, source: str, column: str, target: str, target_column: str, **more: str
) -> dict:
    return {
        "id": rel_id,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": column,
        "target_column": target_column,
        "cardinality": "many-to-one",
        **more,
    }


_RELATIONSHIPS = [
    # Two tables' relationships of one type to one table, each a lookup of the venue's name.
    _relationship(
        "papers-to-venues",
        "papers",
        "venue_id",
        "venues",
        "id",
        alias="HELD_AT",
        relation_kind="lookup",
    ),
    _relationship(
        "talks-to-venues",
        "talks",
        "venue_id",
        "venues",
        "id",
        alias="HELD_AT",
        relation_kind="lookup",
    ),
    # Two of one table, both named for the junction they go through: where a paper moved from,
    # and where it moved to.
    *(
        _relationship(
            f"papers-moved-{way}",
            "papers",
            "id",
            "venues",
            "id",
            graphql_alias=f"moved{way.capitalize()}",
            via_table="moves",
            via_source_column="paper_id",
            via_target_column=f"{way}_venue",
            via_label_source="table",
        )
        for way in ("from", "to")
    ),
    _relationship(
        "papers-reviewed-by",
        "papers",
        "id",
        "people",
        "code",
        alias="REVIEWED_BY",
        via_table="reviews",
        via_source_column="paper_id",
        via_target_column="person_code",
        via_label_source="fixed",
    ),
    _relationship(
        "papers-edited-by",
        "papers",
        "meta",
        "people",
        "code",
        alias="EDITED_BY",
        graphql_alias="editedBy",
        source_json_key="editor",
    ),
]


def _config(directory: Path) -> str:
    database = directory / "papers.sqlite"
    conn = sqlite3.connect(database)
    conn.executescript(_DDL)
    conn.close()
    cfg = {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "work", "description": "Papers and talks"}],
        "roles": [
            {
                "id": _NARROW,
                "parents": [],
                "description": "Served every table but the junction reviews.",
                "capabilities": ["usage", "query_development"],
                "domain_access": ["work"],
            }
        ],
        "sources": [{"id": "papers-db", "type": "sqlite", "path": str(database)}],
        "tables": [
            {
                "source_id": "papers-db",
                "table": table,
                "schema": "default",
                "domain_id": "work",
                "columns": [
                    {
                        "name": name,
                        "data_type": data_type,
                        "visible_to": [_ADMIN] if table == "reviews" else [_ADMIN, _NARROW],
                    }
                    for name, data_type in columns.items()
                ],
            }
            for table, columns in _COLUMNS.items()
        ],
        "relationships": _RELATIONSHIPS,
    }
    path = directory / "graph-hop-edges.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    return str(path)


@pytest.fixture(scope="module")
def server(tmp_path_factory) -> Iterator[IsolatedServer]:
    directory = tmp_path_factory.mktemp("graph-hop-edges")
    srv = IsolatedServer(
        "graph_hop_edges",
        engine="duckdb",
        config=_config(directory),
        control_plane="own",
        materialize_store_url=f"duckdb:///{directory / 'materialize.duckdb'}",
        env={"PROVISA_PUBLIC_URL": _BASE},
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _text(srv: IsolatedServer, role: str, path: str, body: dict | None = None) -> str:
    req = urllib.request.Request(
        f"{srv.base_url}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
    )
    try:
        with urllib.request.urlopen(req, timeout=srv.request_timeout + 10) as resp:
            return resp.read().decode()
    except urllib.error.HTTPError as refused:
        raise AssertionError(f"{refused.code}: {refused.read().decode()}") from refused


def _http(srv: IsolatedServer, role: str, path: str, body: dict | None = None) -> dict:
    return json.loads(_text(srv, role, path, body))


def _edges(srv: IsolatedServer, role: str) -> list[dict]:
    return _http(srv, role, "/data/graph-schema")["relationship_types"]


def _rows(srv: IsolatedServer, query: str) -> list[dict]:
    return _http(srv, _ADMIN, "/data/cypher", {"query": query})["rows"]


def test_two_tables_relationships_to_one_table_are_two_edges(server):
    held = {e["source"] for e in _edges(server, _ADMIN) if e["type"] == "HELD_AT"}
    assert {s.rsplit(":", 1)[-1] for s in held} == {"Papers", "Talks"}


def test_a_role_is_described_both_relationships_of_one_type_between_two_tables(server):
    moved = [e for e in _edges(server, _ADMIN) if e["type"] == "MOVES"]
    assert len({e["join"] for e in moved}) == 2, moved


def test_a_hop_of_no_type_follows_both_relationships_of_one_type(server):
    for hop in ("[r:MOVES]", "[r]"):
        rows = _rows(
            server,
            f"MATCH (p:Papers)-{hop}->(v:Venues) WHERE p.id = 10 AND type(r) = 'MOVES' "
            "RETURN v.name AS name ORDER BY name",
        )
        assert [r["name"] for r in rows] == ["east", "south"], hop


@pytest.mark.parametrize("target", ["(v)", "(v:Venues)"])
def test_a_comprehension_reads_both_relationships_of_one_type(server, target):
    rows = _rows(
        server,
        f"MATCH (p:Papers) RETURN p.id AS id, [(p)-[:MOVES]->{target} | v.name] AS names "
        "ORDER BY id",
    )
    assert [(r["id"], sorted(r["names"])) for r in rows] == [(10, ["east", "south"]), (11, [])]


def test_a_lookups_label_is_exported_as_a_property_of_the_rows_referencing_it(server):
    talks = f"{_BASE}/vocab/work/talks"
    exported = _text(
        server,
        _ADMIN,
        "/data/sparql/export",
        {"scope": "class", "value": talks, "format": "ntriples"},
    ).splitlines()
    labels = [line for line in exported if f" <{talks}#venues.name> " in line]
    assert sorted(line.split('"')[1] for line in labels if '"' in line) == ["north"]
    held_at = f"<{_BASE}/vocab/rel/HELD_AT>"
    assert any(
        line.startswith(f"{held_at} ") and "owl#FunctionalProperty" in line for line in exported
    ), [line for line in exported if held_at in line]


def test_an_export_answers_each_edge_of_both_relationships_of_one_type_once(server):
    """Issue #416: paper 10 moved from venue 2 to venue 3, two relationships of one type."""
    papers, moves = f"{_BASE}/vocab/work/papers", f"{_BASE}/vocab/rel/MOVES"
    exported = _text(
        server,
        _ADMIN,
        "/data/sparql/export",
        {"scope": "class", "value": papers, "format": "ntriples"},
    )
    query = f"CONSTRUCT {{ ?s <{moves}> ?o }} WHERE {{ ?s a <{papers}> ; <{moves}> ?o }}"
    constructed = _text(server, _ADMIN, f"/data/sparql?{urllib.parse.urlencode({'query': query})}")
    paper = f"{_BASE}/id/work/papers/10"
    moved = [(paper, f"{_BASE}/id/work/venues/{venue}") for venue in (2, 3)]
    for answer, form in ((exported, "nt"), (constructed, "turtle")):
        edges = Graph().parse(data=answer, format=form).subject_objects(URIRef(moves))
        assert sorted((str(s), str(o)) for s, o in edges) == moved, answer
    assert sum(f" <{moves}> <" in line for line in exported.splitlines()) == 2, exported


def test_a_junction_the_role_is_served_no_column_of_is_not_named(server):
    served = {e["type"]: e["junction_table_name"] for e in _edges(server, _ADMIN)}
    assert served["REVIEWED_BY"] == "reviews"
    described = _http(server, _NARROW, "/data/graph-schema")
    assert "HELD_AT" in {e["type"] for e in described["relationship_types"]}
    assert "review" not in json.dumps(described).lower(), described


def test_a_relationship_on_a_json_key_joins_by_the_key_in_cypher(server):
    rows = _rows(
        server,
        "MATCH (p:Papers)-[:EDITED_BY]->(e:People) RETURN p.id AS id, e.name AS name ORDER BY id",
    )
    assert [(r["id"], r["name"]) for r in rows] == [(10, "bea"), (11, "ada")]


def test_a_relationship_on_a_json_key_joins_by_the_key_in_graphql(server):
    answer = _http(
        server,
        _ADMIN,
        "/data/graphql",
        {"query": "{ papers(order_by: {id: asc}) { id editedBy { name } } }"},
    )
    assert "errors" not in answer, answer
    assert [(p["id"], p["editedBy"]["name"]) for p in answer["data"]["papers"]] == [
        (10, "bea"),
        (11, "ada"),
    ]
