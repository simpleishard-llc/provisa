# Copyright (c) 2026 Kenneth Stott
# Canary: 33ec2398-6656-45e0-970b-2c76ff12b518
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2402: provisa.shortest_path answers the same rows on every surface it is bound on, and the
same path as Cypher's own shortestPath; Cypher and Bolt walk natively and refuse it by name.

One real server over a PostgreSQL source holding customers, purchases and products, each purchase
joining one customer to one product: customer 1 bought product 7 (purchase 10), customer 2 bought
products 7 and 8 (purchases 11 and 12), customer 3 bought nothing. ``walker`` reads all three; ``no_purchases`` cannot read
purchases, so no path joins a customer to a product for it.
"""

# Requirements: REQ-2402

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.parse
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLES = ["org_admin", "walker", "no_purchases"]

_DDL = [
    "CREATE TABLE public.customers (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.products (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.purchases (id integer PRIMARY KEY, customer_id integer, "
    "product_id integer)",
    "INSERT INTO public.customers VALUES (1, 'c1'), (2, 'c2'), (3, 'c3')",
    "INSERT INTO public.products VALUES (7, 'p7'), (8, 'p8')",
    "INSERT INTO public.purchases VALUES (10, 1, 7), (11, 2, 7), (12, 2, 8)",
]


def _table(name: str, columns: list[str], readers: list[str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": c,
                "data_type": "text" if c == "name" else "integer",
                "visible_to": readers,
                **({"is_primary_key": True} if c == "id" else {}),
            }
            for c in columns
        ],
    }


def _relationship(rel_id: str, target: str, column: str) -> dict:
    return {
        "id": rel_id,
        "source_table_id": "purchases",
        "target_table_id": target,
        "source_column": column,
        "target_column": "id",
        "cardinality": "many-to-one",
    }


def _grant(command: str) -> dict:
    """The org's grant of system command ``command`` to the test roles (REQ-1008, amended
    2026-12-02): shipped, a system command is granted to viewer alone."""
    return {
        "name": command,
        "source_id": "",
        "function_name": "",
        "returns": "",
        "visible_to": _ROLES,
        "domain_id": "meta",
        "impl_kind": "system_grant",
    }


@pytest.fixture(scope="module")
def server():
    # catalog_read: a system command of the meta domain is reached through it (REQ-1132).
    reads = ["query_development", "full_results", "command_execution", "catalog_read"]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table("customers", ["id", "name"], _ROLES),
                _table("products", ["id", "name"], _ROLES),
                _table(
                    "purchases",
                    ["id", "customer_id", "product_id"],
                    ["org_admin", "walker"],
                ),
            ],
            "relationships": [
                _relationship("purchase-customer", "customers", "customer_id"),
                _relationship("purchase-product", "products", "product_id"),
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": reads,
                    "domain_access": ["*"],
                }
                for role in ("walker", "no_purchases")
            ],
            "functions": [
                _grant("provisa.cypher_field_names"),
                _grant("provisa.shortest_path"),
            ],
        },
        # REQ-2075: a local MCP call names only roles within the pinned set.
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_MCP_ROLE": ",".join(_ROLES),
            # REQ-2135: SPARQL's vocabulary is named under the deployment's address.
            "PROVISA_PUBLIC_URL": "http://sparql.test",
        },
    )
    boot.create_database()
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for ddl in _DDL:
            conn.execute(sa.text(ddl))
    engine.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


# --- surfaces ------------------------------------------------------------------------------------


def _http(boot, role: str, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _ok(status: int, text: str) -> dict:
    assert status == 200, text
    return json.loads(text)


def _sql_http(boot, role: str, sql: str) -> list[dict]:
    return _ok(*_http(boot, role, "POST", "/data/sql", {"sql": sql}))["data"]["sql"]


def _pgwire(boot, role: str, sql: str) -> list[dict]:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        connect_timeout=30,
        autocommit=True,
        row_factory=dict_row,
    ) as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]


def _labels(boot) -> dict[str, str]:
    """Each table's Cypher label, as cypher_field_names reads it."""
    out = {}
    for table in ("customers", "products", "purchases"):
        (row,) = _pgwire(
            boot, "walker", f"SELECT * FROM provisa.cypher_field_names('sales', '{table}')"
        )
        out[table] = row["label"]
    return out


def _graphql(boot, role: str, args: dict) -> list[dict]:
    fields = _ok(
        *_http(
            boot,
            role,
            "POST",
            "/data/graphql",
            {"query": "{ __schema { queryType { fields { name } } } }"},
        )
    )["data"]["__schema"]["queryType"]["fields"]
    (field,) = [f["name"] for f in fields if f["name"].lower().endswith("shortestpath")]
    written = ", ".join(f"{k}: {json.dumps(v)}" for k, v in args.items())
    answer = _ok(
        *_http(boot, role, "POST", "/data/graphql", {"query": f"{{ {field}({written}) }}"})
    )
    assert "errors" not in answer, answer
    return answer["data"][field]


def _rest(boot, role: str, args: dict) -> list[dict]:
    query = urllib.parse.urlencode(args)
    return _ok(
        *_http(boot, role, "GET", f"/data/rest/meta/commands/provisa.shortest_path?{query}")
    )["data"]


def _grpc(boot, role: str, args: dict) -> list[dict]:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    _pool, svc = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", role)
    method = svc.FindMethodByName("CallCommand")
    req_cls = GetMessageClass(method.input_type)
    resp_cls = GetMessageClass(method.output_type)
    with grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}") as channel:
        call = channel.unary_unary(
            f"/{svc.full_name}/CallCommand",
            request_serializer=req_cls.SerializeToString,
            response_deserializer=resp_cls.FromString,
        )
        resp = call(
            req_cls(name="provisa_shortest_path", args_json=json.dumps(args)),
            metadata=(("x-provisa-role", role),),
            timeout=120,
        )
        return json.loads(resp.rows_json)


def _mcp(boot, role: str, args: dict) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call():
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("shortest_path", {**args, "role": role})

    result = asyncio.run(_call())
    text = "".join(getattr(c, "text", "") for c in result.content)
    assert not result.isError, text
    return result.structuredContent["result"]


def _sparql(boot, role: str, args: dict) -> list[dict]:
    """The command called by a SERVICE clause, its arguments as triples."""
    given = " ; ".join(f"provisa:{k} {json.dumps(v)}" for k, v in args.items())
    query = (
        "SELECT ?path ?step ?label ?key ?relationship WHERE { "
        f"SERVICE <urn:provisa:command:provisa.shortest_path> {{ [] {given} }} }} "
        "ORDER BY ?path ?step"
    )
    url = f"/data/sparql?{urllib.parse.urlencode({'query': query})}"
    answer = _ok(*_http(boot, role, "GET", url))
    columns = answer["head"]["vars"]
    assert columns == ["path", "step", "label", "key", "relationship"]
    return [
        {c: _term(b[c]) if c in b else None for c in columns} for b in answer["results"]["bindings"]
    ]


def _term(term: dict) -> str | int:
    integer = term.get("datatype", "").endswith("#integer")
    return int(term["value"]) if integer else term["value"]


def _cypher_http(boot, role: str, query: str, params: dict) -> tuple[int, str]:
    return _http(boot, role, "POST", "/data/cypher", {"query": query, "params": params})


def _bolt(boot, role: str, query: str, params: dict) -> list[dict]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, ""))
    try:
        with driver.session() as session:
            return [r.data() for r in session.run(query, params)]
    finally:
        driver.close()


def _sql_call(args: dict) -> str:
    return (
        "SELECT * FROM provisa.shortest_path("
        f"'{args['start_label']}', '{args['start_key']}', "
        f"'{args['end_label']}', '{args['end_key']}')"
    )


def _rows(rows: list[dict]) -> list[tuple]:
    return [(r["path"], r["step"], r["label"], r["key"], r["relationship"]) for r in rows]


def _surfaces(boot, role: str, args: dict) -> dict[str, list[tuple]]:
    return {
        "pgwire": _rows(_pgwire(boot, role, _sql_call(args))),
        "sql_http": _rows(_sql_http(boot, role, _sql_call(args))),
        "graphql": _rows(_graphql(boot, role, args)),
        "rest": _rows(_rest(boot, role, args)),
        "grpc": _rows(_grpc(boot, role, args)),
        "mcp": _rows(_mcp(boot, role, args)),
        "sparql": _rows(_sparql(boot, role, args)),
    }


# --- the scenario --------------------------------------------------------------------------------


def _ends(labels: dict[str, str], customer: int, product: int) -> dict:
    return {
        "start_label": labels["customers"],
        "start_key": str(customer),
        "end_label": labels["products"],
        "end_key": str(product),
    }


def test_every_surface_answers_the_same_steps(server):
    labels = _labels(server)
    answers = _surfaces(server, "walker", _ends(labels, 1, 7))
    expected = answers["pgwire"]
    assert [(label, key) for _p, _s, label, key, _r in expected] == [
        (labels["customers"], "1"),
        (labels["purchases"], "10"),
        (labels["products"], "7"),
    ]
    assert [r[4] is None for r in expected] == [True, False, False]
    assert answers == {surface: expected for surface in answers}


def _cypher_steps(path: dict) -> list[tuple]:
    rels = [None, *(e["type"] for e in path["edges"])]
    return [
        (1, i, n["label"], str(n["properties"]["id"]), r)
        for i, (n, r) in enumerate(zip(path["nodes"], rels, strict=True))
    ]


def test_the_steps_are_cypher_shortest_paths_for_the_same_ends(server):
    labels = _labels(server)
    query = (
        f"MATCH p = shortestPath((a:{labels['customers']} {{id: 2}})-[*]-"
        f"(b:{labels['products']} {{id: 8}})) RETURN p"
    )
    answer = _ok(*_cypher_http(server, "walker", query, {}))
    ((path,),) = [list(r.values()) for r in answer["rows"]]
    native = _cypher_steps(path)
    assert len(native) == 3
    assert _rows(_pgwire(server, "walker", _sql_call(_ends(labels, 2, 8)))) == native


@pytest.mark.parametrize("surface", ["cypher_http", "bolt"])
def test_cypher_and_bolt_refuse_the_command_by_name(server, surface):
    labels = _labels(server)
    query = f"CALL provisa.shortest_path('{labels['customers']}', '1', '{labels['products']}', '7')"
    if surface == "cypher_http":
        status, text = _cypher_http(server, "walker", query, {})
        assert status != 200
    else:
        from neo4j.exceptions import Neo4jError

        with pytest.raises(Neo4jError) as refused:
            _bolt(server, "walker", query, {})
        text = str(refused.value)
    assert "Unknown command" in text and "provisa.shortest_path" in text, text


def test_a_role_that_cannot_read_purchases_gets_no_path_through_them(server):
    labels = _labels(server)
    answers = _surfaces(server, "no_purchases", _ends(labels, 1, 7))
    assert answers == {surface: [] for surface in answers}


def test_no_path_is_zero_rows_and_the_hop_limit_is_applied(server):
    labels = _labels(server)
    ends = _ends(labels, 1, 7)
    call = _sql_call(ends)[: -len(")")]
    assert _pgwire(server, "walker", f"{call}, '', 'both', 1)") == []
    assert _rows(_pgwire(server, "walker", f"{call}, '', 'both', 2)")) == _rows(
        _pgwire(server, "walker", _sql_call(ends))
    )
    # customer 3 bought nothing: no path reaches a product
    assert _pgwire(server, "walker", _sql_call(_ends(labels, 3, 7))) == []


def test_an_unknown_label_is_refused_by_name(server):
    import psycopg

    labels = _labels(server)
    with pytest.raises(psycopg.Error, match="Ghost"):
        _pgwire(
            server,
            "walker",
            f"SELECT * FROM provisa.shortest_path('Ghost', '1', '{labels['products']}', '7')",
        )
    # A label the role cannot read is unknown to it, named the same way.
    with pytest.raises(psycopg.Error, match="Unknown label"):
        _pgwire(
            server,
            "no_purchases",
            f"SELECT * FROM provisa.shortest_path('{labels['purchases']}', '10', "
            f"'{labels['products']}', '7')",
        )


def test_a_sparql_service_joins_the_rows_to_the_graph_beside_it(server):
    labels = _labels(server)
    args = _ends(labels, 2, 8)
    given = " ; ".join(f"provisa:{k} {json.dumps(v)}" for k, v in args.items())
    query = (
        "PREFIX product: <http://sparql.test/vocab/sales/products#> "
        "SELECT ?step ?name WHERE { "
        f"SERVICE <urn:provisa:command:provisa.shortest_path> {{ [] {given} }} "
        f"?p product:id ?id ; product:name ?name "
        f"FILTER(STR(?id) = ?key && ?label = {json.dumps(labels['products'])}) }}"
    )
    url = f"/data/sparql?{urllib.parse.urlencode({'query': query})}"
    (row,) = _ok(*_http(server, "walker", "GET", url))["results"]["bindings"]
    assert {k: _term(v) for k, v in row.items()} == {"step": 2, "name": "p8"}


def test_a_sparql_service_naming_no_command_is_refused_by_name(server):
    query = "SELECT * WHERE { SERVICE <urn:provisa:command:provisa.no_such> { } }"
    url = f"/data/sparql?{urllib.parse.urlencode({'query': query})}"
    status, text = _http(server, "walker", "GET", url)
    assert status == 404 and "provisa.no_such" in text, text
