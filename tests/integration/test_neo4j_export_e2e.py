# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9b6f42-1c7d-4a85-b0e6-58d2f7a1c934
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a graph read over Cypher and exported to a real Neo4j holds there what it held here.

A real server over real rows in the test stack's PostgreSQL: shops, goods, and the junction of what
each shop sold, with a graph session of two stops and two legs between them. The graph is read as
the browser reads it and exported both ways, to the server and as a script run there. Each
relationship is its own, with its properties; each value has the type Neo4j has for it; what it
has none for is its text, and is named; and exporting again changes nothing."""

# Requirements: REQ-713, REQ-714, REQ-715, REQ-716, REQ-719

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest
import pytest_asyncio
import yaml

from tests import source_login

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_neo4j,
    pytest.mark.asyncio(loop_scope="session"),
]

_ROLE = "org_admin"
_SCHEMA = "neo4j_export_e2e"
_ORG = "neo4j_export_e2e"
_LABELS = ("ExportShops", "ExportGoods", "ExportStop")
_PATH = "C:\\users\\new"

_SHOP_TYPES = {
    "id": "integer",
    "name": "varchar",
    "opened": "date",
    "opens": "time",
    "seen": "timestamp",
    "checked": "timestamptz",
    "rating": "double",
    "note": "varchar",
    "folder": "varchar",
    "tags": "varchar[]",
    "detail": "jsonb",
}
_SOLD_TYPES = {
    "id": "integer",
    "shop_id": "integer",
    "good_id": "integer",
    "on_day": "date",
    "quantity": "integer",
}
_DDL = [
    f"CREATE TABLE {_SCHEMA}.export_shops (id int PRIMARY KEY, name text, opened date, opens time,"
    " seen timestamp, checked timestamptz, rating double precision, note text, folder text,"
    " tags text[], detail jsonb)",
    f"CREATE TABLE {_SCHEMA}.export_goods (id int PRIMARY KEY, name text)",
    f"CREATE TABLE {_SCHEMA}.export_sold (id int PRIMARY KEY, shop_id int, good_id int,"
    " on_day date, quantity int)",
    f"INSERT INTO {_SCHEMA}.export_shops VALUES (1, 'Ann''s; \"best\"', '2020-02-29', '08:30',"
    " '2024-05-06 07:08:09.5', '2024-05-06 07:08:09+00', 4, '2024-01-15',"
    f" '{_PATH}', ARRAY['a', 'b'], '{{\"floor\": 2}}')",
    f"INSERT INTO {_SCHEMA}.export_goods VALUES (1, 'Tea'), (2, 'Jam')",
    f"INSERT INTO {_SCHEMA}.export_sold VALUES (1, 1, 1, '2024-02-01', 3), (2, 1, 2, '2024-02-02', 5)",
]
_SESSION = (
    "CREATE (a:ExportStop {name: 'North', days: [date('2024-03-01'), date('2024-03-02')], "
    "wait: duration('PT1H30M'), at: datetime('2024-03-01T10:00:00+02:00')}), "
    "(b:ExportStop {name: 'South'}), "
    "(a)-[:EXPORT_LEG {line: 1, on: date('2024-03-01')}]->(b), "
    "(a)-[:EXPORT_LEG {line: 2, on: date('2024-03-02')}]->(b)"
)


async def _on_pg(*statements: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        database=os.environ.get("PG_DATABASE", "provisa"),
        timeout=15,
    )
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


def _table(name: str, types: dict[str, str]) -> dict:
    return {
        "source_id": "export-pg",
        "domain_id": "trade",
        "schema": _SCHEMA,
        "table": name,
        "columns": [
            {"name": c, "data_type": kind, "visible_to": [_ROLE], "is_primary_key": c == "id"}
            for c, kind in types.items()
        ],
    }


def _config() -> dict:
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "trade", "description": "Shops and what they sold"}],
        "roles": [],
        "sources": [
            {
                "id": "export-pg",
                "type": "postgresql",
                "host": "${env:PG_HOST}",
                "port": "${env:PG_PORT}",
                "database": "${env:PG_DATABASE}",
                **source_login.credentials(),
            }
        ],
        "tables": [
            _table("export_shops", _SHOP_TYPES),
            _table("export_goods", {"id": "integer", "name": "varchar"}),
            _table("export_sold", _SOLD_TYPES),
        ],
        "relationships": [
            {
                "id": "export-sold",
                "source_table_id": "export_shops",
                "target_table_id": "export_goods",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "one-to-many",
                "alias": "EXPORT_SOLD",
                "via_table": "export_sold",
                "via_source_column": "shop_id",
                "via_target_column": "good_id",
                "via_label_source": "fixed",
            }
        ],
    }


@pytest_asyncio.fixture(scope="module")
async def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _on_pg(
        f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
        f"CREATE SCHEMA {_SCHEMA}",
        *source_login.grant_statements(_SCHEMA),
        *_DDL,
    )
    config = tmp_path_factory.mktemp("neo4j_export") / "config.yaml"
    config.write_text(yaml.safe_dump(_config()))
    instance = IsolatedServer(_ORG, engine="duckdb", config=str(config))
    instance.start()
    try:
        yield instance
    finally:
        instance.stop_process()
        await _on_pg(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await drop_org_schema(_ORG)


def _post(server, path: str, body: dict) -> dict:
    resp = httpx.post(
        f"{server.base_url}{path}", json=body, headers={"X-Provisa-Role": _ROLE}, timeout=120
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _neo4j_url() -> str:
    return f"http://localhost:{os.environ['NEO4J_HTTP_PORT']}"


def _neo4j(*statements: str) -> list[list[list]]:
    """Each statement's rows, each run in Neo4j as a transaction of its own."""
    answers = []
    for statement in statements:
        resp = httpx.post(
            f"{_neo4j_url()}/db/neo4j/tx/commit",
            json={"statements": [{"statement": statement}]},
            timeout=60,
        )
        assert resp.status_code == 200 and resp.json()["errors"] == [], (statement, resp.text)
        answers.append([d["row"] for r in resp.json()["results"] for d in r["data"]])
    return answers


def _clear() -> None:
    _neo4j(*(f"MATCH (n:{label}) DETACH DELETE n" for label in _LABELS))


def _as_browser(value: Any) -> Any:
    """JSON as a browser sends it back: a float with no fraction is a whole number."""
    if isinstance(value, dict):
        return {k: _as_browser(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_browser(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


@pytest.fixture(scope="module")
def graph(server) -> dict[str, list[dict]]:
    """The model's graph and the session's, in the form the graph page exports it."""
    httpx.delete(
        f"{server.base_url}/data/cypher/session", headers={"X-Provisa-Role": _ROLE}, timeout=60
    ).raise_for_status()
    _post(server, "/data/cypher", {"query": _SESSION})
    nodes: dict[Any, dict] = {}
    edges: dict[Any, dict] = {}
    for query in (
        "MATCH (:ExportShops)-[r:EXPORT_SOLD]->(:ExportGoods) RETURN r",
        "MATCH (:ExportStop)-[r:EXPORT_LEG]->(:ExportStop) RETURN r",
    ):
        for row in _as_browser(_post(server, "/data/cypher", {"query": query})["rows"]):
            r = row["r"]
            for end in (r["startNode"], r["endNode"]):
                nodes[end["id"]] = {k: end[k] for k in ("id", "label", "tableLabel", "properties")}
            edges[r["identity"]] = {
                "id": r["identity"],
                "start": r["start"],
                "end": r["end"],
                "type": r["type"],
                "properties": r["properties"],
                "startNodeLabel": r["startNode"]["tableLabel"],
                "endNodeLabel": r["endNode"]["tableLabel"],
                "startLabel": r["startNode"]["label"],
                "endLabel": r["endNode"]["label"],
            }
    assert (len(nodes), len(edges)) == (5, 4), (nodes, edges)
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


def _held() -> dict[str, list]:
    """What Neo4j holds of the graph, every value beside its type."""
    typed = "[k IN keys({0}) | [k, valueType({0}[k]), toStringOrNull({0}[k])]]"
    nodes, rels = _neo4j(
        f"MATCH (n) WHERE any(l IN labels(n) WHERE l IN {list(_LABELS)}) "
        f"RETURN labels(n), {typed.format('n')} ORDER BY n._provisa_id, labels(n)",
        f"MATCH (a)-[r:EXPORT_SOLD|EXPORT_LEG]->(b) RETURN type(r), {typed.format('r')} "
        "ORDER BY type(r), r._provisa_id",
    )
    return {
        "nodes": [[n[0], sorted(n[1])] for n in nodes],
        "rels": [[r[0], sorted(r[1])] for r in rels],
    }


def _export(server, graph: dict[str, list[dict]]) -> dict:
    login = {"url": _neo4j_url(), "username": "neo4j", "password": "neo4j", "database": "neo4j"}
    return _post(server, "/data/neo4j-export", {**login, **graph})


async def test_each_relationship_is_its_own_with_its_properties(server, graph):
    _clear()
    answer = _export(server, graph)
    assert answer["errors"] == [], answer
    legs = _neo4j("MATCH ()-[r:EXPORT_LEG]->() RETURN r.line, toString(r.on) ORDER BY r.line")
    assert legs == [[[1, "2024-03-01"], [2, "2024-03-02"]]]
    sold = _neo4j(
        "MATCH (:ExportShops)-[r:EXPORT_SOLD]->(g:ExportGoods) "
        "RETURN g.name, r.quantity, toString(r.onDay), valueType(r.onDay) ORDER BY r.quantity"
    )
    day = "DATE NOT NULL"
    assert sold == [[["Tea", 3, "2024-02-01", day], ["Jam", 5, "2024-02-02", day]]]


async def test_exporting_twice_changes_nothing(server, graph):
    _clear()
    _export(server, graph)
    once = _held()
    assert (len(once["nodes"]), len(once["rels"])) == (5, 4), once
    _export(server, graph)
    assert _held() == once


async def test_a_value_has_the_type_neo4j_has_for_it(server, graph):
    _clear()
    answer = _export(server, graph)
    names = ("opened", "opens", "seen", "checked", "rating", "note", "tags", "detail")
    returned = ", ".join(f"valueType(n.{n})" for n in names)
    assert _neo4j(f"MATCH (n:ExportShops) RETURN {returned}")[0][0] == [
        f"{kind} NOT NULL"
        for kind in (
            *("DATE", "LOCAL TIME", "LOCAL DATETIME", "ZONED DATETIME", "FLOAT"),
            # A text column's text is text, however it looks; a map is held only as its text.
            *("STRING", "LIST<STRING NOT NULL>", "STRING"),
        )
    ]
    assert _neo4j(
        "MATCH (n:ExportShops) RETURN toString(n.opened), "
        "n.seen = localdatetime('2024-05-06T07:08:09.5'), n.name, n.folder"
    )[0][0] == ["2020-02-29", True, 'Ann\'s; "best"', _PATH]
    (kept,) = answer["kept_as_text"]
    assert (kept["on"].split(":")[-1], kept["property"], kept["reason"]) == (
        "ExportShops",
        "detail",
        "a map",
    )


async def test_the_script_writes_what_the_export_writes(server, graph):
    _clear()
    answer = _export(server, graph)
    exported = _held()
    _clear()
    written = _post(server, "/data/neo4j-export/script", graph)
    assert written["kept_as_text"] == answer["kept_as_text"]
    lines = [line for line in written["script"].splitlines() if line and line[:2] != "//"]
    assert all(line.endswith(";") for line in lines), lines
    _neo4j(*(line[:-1] for line in lines))
    assert _held() == exported


async def test_the_literals_neo4j_reads(server):
    """Values whose spelling Neo4j is particular about, each written and read back."""
    from provisa.api.rest.neo4j_statements import literal

    for value, data_type, expected in (
        (_PATH, None, "$v = 'C:' + $slash + 'users' + $slash + 'new'"),
        ("\u00e9\U0001f600\t\"'`;", None, "size($v) > 0"),
        (1e300, None, "$v = 1.0E300"),
        (1.5e-7, None, "$v = 1.5E-7"),
        (-(2**63), None, "$v < 0"),
        ("NaN", "double", "isNaN($v)"),
        ("-Infinity", "real", "$v < -1.0E300"),
        ("0044-03-15 BC", "date", "$v.year = -43"),
        ("10000-01-01T00:00:00", "timestamp", "$v.year = 10000"),
        ("08:30+02", "timetz", "$v.hour = 8"),
        ("2024-07-01T10:00:00+02:00[Europe/Paris]", "timestamptz", "$v.timezone = 'Europe/Paris'"),
        (["2024-03-01", "2024-03-02"], "list<date>", "$v[1] = date('2024-03-02')"),
        ("PT1H30M", "interval", "$v.minutes = 90"),
        # As the engine spells one within a node's properties.
        ("1 year 2 mons -3 days 01:30:00", "interval", "$v = duration('P14M-3DT1H30M')"),
        ({"srid": 4326, "longitude": 1, "latitude": 2.5}, None, "$v.latitude = 2.5"),
        ([1, 2.5], None, "$v = [1.0, 2.5]"),
        ([], None, "size($v) = 0"),
        ([True, False], None, "$v[0]"),
        ([{"a": 1}], None, "$v = '[{\"a\": 1}]'"),
    ):
        text = literal(value, data_type).text
        check = expected.replace("$v", "n.v").replace("$slash", "$s")
        resp = httpx.post(
            f"{_neo4j_url()}/db/neo4j/tx/commit",
            json={
                "statements": [
                    {
                        "statement": f"CREATE (n:ExportStop {{v: {text}}}) WITH n RETURN {check}",
                        "parameters": {"s": "\\"},
                    }
                ]
            },
            timeout=60,
        ).json()
        assert resp["errors"] == [], (text, resp)
        assert resp["results"][0]["data"][0]["row"] == [True], (text, resp)
    _clear()


# --- what the server reads itself: a query, whole, and the graph session -------------------------

_SOLD = "MATCH (:ExportShops)-[r:EXPORT_SOLD]->(:ExportGoods) RETURN r"
_LEGS = "MATCH (:ExportStop)-[r:EXPORT_LEG]->(:ExportStop) RETURN r"


def _query(query: str) -> dict:
    return {"read": "query", "query": query}


async def test_a_query_read_by_the_server_holds_what_the_drawn_graph_holds(server, graph):
    _clear()
    drawn = _export(server, graph)
    expected = _held()
    _clear()
    answers = [_export(server, _query(query)) for query in (_SOLD, _LEGS)]
    assert [a["errors"] for a in answers] == [[], []]
    assert [k for a in answers for k in a["kept_as_text"]] == drawn["kept_as_text"]
    assert _held() == expected
    # Its script writes the same, and a graph exported both ways is one graph.
    for query in (_SOLD, _LEGS):
        script = _post(server, "/data/neo4j-export/script", _query(query))["script"]
        _neo4j(*(ln[:-1] for ln in script.splitlines() if ln and ln[:2] != "//"))
    assert _held() == expected


async def test_an_export_neo4j_refuses_leaves_nothing_of_it(server, graph):
    _clear()
    _neo4j(
        "CREATE CONSTRAINT export_goods_name FOR (g:ExportGoods) REQUIRE g.name IS UNIQUE",
        "CREATE (:ExportGoods {name: 'Jam'})",
    )
    try:
        login = {"url": _neo4j_url(), "username": "neo4j", "password": "neo4j"}
        resp = httpx.post(
            f"{server.base_url}/data/neo4j-export",
            json={**login, **_query(_SOLD)},
            headers={"X-Provisa-Role": _ROLE},
            timeout=120,
        )
        assert (resp.status_code, resp.json()["code"]) == (502, "cypher.neo4j_rejected"), resp.text
        held = _held()
        assert (len(held["nodes"]), held["rels"]) == (1, []), held
    finally:
        _neo4j("DROP CONSTRAINT export_goods_name")
        _clear()


async def test_the_session_and_the_model_node_it_labels_are_exported(server, graph):
    _clear()
    _post(server, "/data/cypher", {"query": "MATCH (s:ExportShops) SET s:ExportFlagged"})
    try:
        _export(server, _query(_LEGS))
        legs = _held()
        assert _export(server, {"read": "session"})["errors"] == []
        once = _held()
        _export(server, {"read": "session"})
        assert _held() == once
    finally:
        _post(server, "/data/cypher", {"query": "MATCH (s:ExportFlagged) REMOVE s:ExportFlagged"})
    assert once["rels"] == legs["rels"]
    (shop,) = [node for node in once["nodes"] if node not in legs["nodes"]]
    assert {"ExportShops", "ExportFlagged"} <= set(shop[0])
    assert len(once["nodes"]) == len(legs["nodes"]) + 1
    # The node is the one an export of the model writes.
    _export(server, _query("MATCH (s:ExportShops) RETURN s"))
    assert len(_held()["nodes"]) == len(once["nodes"])
