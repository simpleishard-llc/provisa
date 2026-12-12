# Copyright (c) 2026 Kenneth Stott
# Canary: 33ec2398-6656-45e0-970b-2c76ff12b518
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2402: provisa.shortest_path, provisa.neighbors and provisa.paths each answer the same rows on
every surface they are bound on (pgwire, HTTP SQL, Flight SQL, GraphQL, REST, gRPC, MCP, SPARQL), and
shortest_path the same path as Cypher's own shortestPath; Cypher and Bolt walk natively and refuse it
by name.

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
from contextlib import contextmanager

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLES = ["org_admin", "walker", "no_purchases"]

_STEP_COLUMNS = ("path", "step", "label", "key", "relationship")
#: Each path command's output columns, as core/system_commands.yaml declares them.
_COLUMNS = {
    "shortest_path": _STEP_COLUMNS,
    "neighbors": ("hops", "label", "key", "relationship"),
    "paths": _STEP_COLUMNS,
}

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
                *(_grant(f"provisa.{command}") for command in _COLUMNS),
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


def _flight_sql(boot, role: str, sql: str, parameters: tuple | None = None):
    """``sql``'s answer over Flight SQL, as its Arrow table."""
    with _flight_cursor(boot, role) as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetch_arrow_table()


@contextmanager
def _flight_cursor(boot, role: str):
    import adbc_driver_flightsql.dbapi as flight_sql

    with (
        flight_sql.connect(
            f"grpc://127.0.0.1:{boot.ports['flight']}",
            db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": role},
            autocommit=True,
        ) as conn,
        conn.cursor() as cursor,
    ):
        yield cursor


def _labels(boot) -> dict[str, str]:
    """Each table's Cypher label, as cypher_field_names reads it."""
    out = {}
    for table in ("customers", "products", "purchases"):
        (row,) = _pgwire(
            boot, "walker", f"SELECT * FROM provisa.cypher_field_names('sales', '{table}')"
        )
        out[table] = row["label"]
    return out


def _graphql(boot, role: str, command: str, args: dict) -> list[dict]:
    fields = _ok(
        *_http(
            boot,
            role,
            "POST",
            "/data/graphql",
            {"query": "{ __schema { queryType { fields { name } } } }"},
        )
    )["data"]["__schema"]["queryType"]["fields"]
    ending = command.replace("_", "")
    (field,) = [f["name"] for f in fields if f["name"].lower().endswith(ending)]
    written = ", ".join(f"{k}: {json.dumps(v)}" for k, v in args.items())
    answer = _ok(
        *_http(boot, role, "POST", "/data/graphql", {"query": f"{{ {field}({written}) }}"})
    )
    assert "errors" not in answer, answer
    return answer["data"][field]


def _rest(boot, role: str, command: str, args: dict) -> list[dict]:
    query = urllib.parse.urlencode(args)
    return _ok(*_http(boot, role, "GET", f"/data/rest/meta/commands/provisa.{command}?{query}"))[
        "data"
    ]


def _grpc(boot, role: str, command: str, args: dict) -> list[dict]:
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
            req_cls(name=f"provisa_{command}", args_json=json.dumps(args)),
            metadata=(("x-provisa-role", role),),
            timeout=120,
        )
        return json.loads(resp.rows_json)


def _mcp(boot, role: str, command: str, args: dict) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call():
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(command, {**args, "role": role})

    result = asyncio.run(_call())
    text = "".join(getattr(c, "text", "") for c in result.content)
    assert not result.isError, text
    return result.structuredContent["result"]


#: SPARQL answers a SELECT's rows in no order of its own: the one each command answers in.
_SPARQL_ORDER = {
    "shortest_path": "?path ?step",
    "neighbors": "?hops ?label ?key",
    "paths": "?path ?step",
}


def _sparql(boot, role: str, command: str, args: dict) -> list[dict]:
    """The command called by a SERVICE clause, its arguments as triples."""
    given = " ; ".join(f"provisa:{k} {json.dumps(v)}" for k, v in args.items())
    query = (
        f"SELECT {' '.join(f'?{c}' for c in _COLUMNS[command])} WHERE {{ "
        f"SERVICE <urn:provisa:command:provisa.{command}> {{ [] {given} }} }} "
        f"ORDER BY {_SPARQL_ORDER[command]}"
    )
    url = f"/data/sparql?{urllib.parse.urlencode({'query': query})}"
    answer = _ok(*_http(boot, role, "GET", url))
    columns = answer["head"]["vars"]
    assert columns == list(_COLUMNS[command])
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


def _sql_call(command: str, args: dict) -> str:
    """``command`` called with ``args``, which name its parameters in declared order."""
    given = ", ".join(str(v) if isinstance(v, int) else f"'{v}'" for v in args.values())
    return f"SELECT * FROM provisa.{command}({given})"


def _rows(command: str, rows: list[dict]) -> list[tuple]:
    return [tuple(r[c] for c in _COLUMNS[command]) for r in rows]


def _surfaces(boot, role: str, command: str, args: dict) -> dict[str, list[tuple]]:
    sql = _sql_call(command, args)
    answers = {
        "pgwire": _pgwire(boot, role, sql),
        "sql_http": _sql_http(boot, role, sql),
        "flight_sql": _flight_sql(boot, role, sql).to_pylist(),
        "graphql": _graphql(boot, role, command, args),
        "rest": _rest(boot, role, command, args),
        "grpc": _grpc(boot, role, command, args),
        "mcp": _mcp(boot, role, command, args),
        "sparql": _sparql(boot, role, command, args),
    }
    return {surface: _rows(command, rows) for surface, rows in answers.items()}


# --- the scenario --------------------------------------------------------------------------------


def _ends(labels: dict[str, str], customer: int, product: int) -> dict:
    return {
        "start_label": labels["customers"],
        "start_key": str(customer),
        "end_label": labels["products"],
        "end_key": str(product),
    }


def _walks(labels: dict[str, str]) -> dict[str, dict]:
    """A call of each command whose every walk passes through a purchase."""
    return {
        "shortest_path": _ends(labels, 1, 7),
        "neighbors": {
            "label": labels["products"],
            "key": "7",
            "relationships": "",
            "direction": "both",
            "hops": 2,
        },
        "paths": {
            "start_label": labels["products"],
            "start_key": "7",
            "end_label": labels["products"],
            "end_key": "8",
            "max_hops": 4,
        },
    }


def test_every_surface_answers_the_same_steps(server):
    labels = _labels(server)
    answers = _surfaces(server, "walker", "shortest_path", _ends(labels, 1, 7))
    expected = answers["pgwire"]
    assert [(label, key) for _p, _s, label, key, _r in expected] == [
        (labels["customers"], "1"),
        (labels["purchases"], "10"),
        (labels["products"], "7"),
    ]
    assert [r[4] is None for r in expected] == [True, False, False]
    assert answers == {surface: expected for surface in answers}


def test_every_surface_answers_the_same_neighbors(server):
    labels = _labels(server)
    answers = _surfaces(server, "walker", "neighbors", _walks(labels)["neighbors"])
    expected = answers["pgwire"]
    assert [(hops, label, key) for hops, label, key, _r in expected] == sorted(
        [
            (1, labels["purchases"], "10"),
            (1, labels["purchases"], "11"),
            (2, labels["customers"], "1"),
            (2, labels["customers"], "2"),
        ]
    )
    assert all(r[3] for r in expected)
    assert answers == {surface: expected for surface in answers}


def test_every_surface_answers_the_same_paths(server):
    labels = _labels(server)
    answers = _surfaces(server, "walker", "paths", _walks(labels)["paths"])
    expected = answers["pgwire"]
    # Both products were bought by customer 2 alone: one path, through both purchases.
    assert [r[:4] for r in expected] == [
        (1, 0, labels["products"], "7"),
        (1, 1, labels["purchases"], "11"),
        (1, 2, labels["customers"], "2"),
        (1, 3, labels["purchases"], "12"),
        (1, 4, labels["products"], "8"),
    ]
    assert [r[4] is None for r in expected] == [True, False, False, False, False]
    assert answers == {surface: expected for surface in answers}


@pytest.mark.parametrize("command", _COLUMNS)
def test_flight_sql_answers_the_columns_it_describes_with_rows_or_none(server, command):
    """The schema a client is told before the call is the one its rows arrive with, whether the
    walk reaches anything (walker) or not (no_purchases)."""
    sql = _sql_call(command, _walks(_labels(server))[command])
    reached = _flight_sql(server, "walker", sql)
    nothing = _flight_sql(server, "no_purchases", sql)
    assert reached.num_rows > 0
    assert nothing.num_rows == 0
    with _flight_cursor(server, "walker") as cursor:
        described = cursor.adbc_execute_schema(sql)
    assert described.names == list(_COLUMNS[command])
    assert reached.schema == described
    assert nothing.schema == described


def test_flight_sql_binds_the_arguments_of_a_call(server):
    ends = _ends(_labels(server), 1, 7)
    bound = _flight_sql(
        server,
        "walker",
        "SELECT * FROM provisa.shortest_path($1, $2, $3, $4)",
        tuple(ends.values()),
    )
    written = _flight_sql(server, "walker", _sql_call("shortest_path", ends))
    assert bound.num_rows == 3
    assert bound.to_pylist() == written.to_pylist()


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
    sql = _sql_call("shortest_path", _ends(labels, 2, 8))
    assert _rows("shortest_path", _pgwire(server, "walker", sql)) == native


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


@pytest.mark.parametrize("command", _COLUMNS)
def test_a_role_that_cannot_read_purchases_gets_no_path_through_them(server, command):
    args = _walks(_labels(server))[command]
    answers = _surfaces(server, "no_purchases", command, args)
    assert answers == {surface: [] for surface in answers}


def test_no_path_is_zero_rows_and_the_hop_limit_is_applied(server):
    labels = _labels(server)
    ends = _ends(labels, 1, 7)
    call = _sql_call("shortest_path", ends)[: -len(")")]
    assert _pgwire(server, "walker", f"{call}, '', 'both', 1)") == []
    assert _pgwire(server, "walker", f"{call}, '', 'both', 2)") == _pgwire(
        server, "walker", _sql_call("shortest_path", ends)
    )
    # customer 3 bought nothing: no path reaches a product
    assert _pgwire(server, "walker", _sql_call("shortest_path", _ends(labels, 3, 7))) == []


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


@pytest.mark.parametrize("command", _COLUMNS)
def test_flight_sql_refuses_an_unknown_label_by_name(server, command):
    import adbc_driver_manager

    labels = _labels(server)
    args = _walks(labels)[command]
    first = next(iter(args))
    with pytest.raises(adbc_driver_manager.Error, match="Unknown label 'Ghost'"):
        _flight_sql(server, "walker", _sql_call(command, {**args, first: "Ghost"}))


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
