# Copyright (c) 2026 Kenneth Stott
# Canary: 1c1c60e8-ccea-4248-980b-0aa1e9ecfcfe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1961 on a running server: the type a catalog lists for a column is the type a read of it
returns, a numeric is exact where the model records its size, and a changed size is what the
next read returns.

One table on a real PostgreSQL source, registered with a sized numeric, a bare numeric, an
integer and a smallint, read over Flight (catalog, rows, no rows, a computed column), pgwire,
SQL over HTTP, GraphQL, REST, JSON:API, gRPC and Bolt: a sized numeric is the string of its exact
digits wherever the surface has no exact decimal (declared String in GraphQL and its OpenAPI and
JSON:API descriptions, string in proto, a string on Bolt) and still compares as a number. A second table, registered through the admin API, has
a varchar(20) and a char(3) column: each is text in the model and is described on pgwire, and
listed in pg_attribute, with its native type's OID and length typmod. Then the model's size for the column is changed through the admin API: to a wider
scale, which the next read returns; and to a scale the stored values do not fit, which the
next read refuses naming the column rather than rounding.
"""

# Requirements: REQ-1961, REQ-2194

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.flight as fl
import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.table_version import VERSIONS_QUERY, version_in

pytestmark = [pytest.mark.integration]

_ROLES = ["org_admin", "analyst"]
_QUERY = "SELECT id, amount, ratio, small FROM sales.ledger ORDER BY id"


def _columns(amount_type: str) -> list[dict]:
    return [
        {"name": "id", "data_type": "integer", "visible_to": _ROLES},
        {"name": "amount", "data_type": amount_type, "visible_to": _ROLES},
        {"name": "ratio", "data_type": "numeric", "visible_to": _ROLES},
        {"name": "small", "data_type": "smallint", "visible_to": _ROLES},
    ]


def _flight(port: int, sql: str) -> pa.Table:
    client = fl.connect(f"grpc://127.0.0.1:{port}")
    try:
        ticket = fl.Ticket(json.dumps({"query": sql, "role": "org_admin"}).encode())
        return client.do_get(ticket, fl.FlightCallOptions(timeout=60)).read_all()
    finally:
        client.close()


def _listed(port: int) -> pa.Schema:
    client = fl.connect(f"grpc://127.0.0.1:{port}")
    try:
        return client.get_flight_info(fl.FlightDescriptor.for_path("sales", "ledger")).schema
    finally:
        client.close()


def _post(port: int, path: str, body: dict, headers: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _ledger_version(port: int) -> int:
    answer = _post(port, "/admin/graphql", {"query": VERSIONS_QUERY})
    return version_in(answer, "sales-pg", "ledger")


def _declare_amount(port: int, amount_type: str) -> None:
    columns = ", ".join(
        f'{{name: "{c["name"]}", visibleTo: ["org_admin", "analyst"], dataType: "{c["data_type"]}"}}'
        for c in _columns(amount_type)
    )
    result = _post(
        port,
        "/admin/graphql",
        {
            "query": 'mutation { updateTable(input: {sourceId: "sales-pg", domainId: "sales", '
            f'schemaName: "public", tableName: "ledger", version: {_ledger_version(port)}, '
            f"columns: [{columns}]}}) "
            "{ success message } }"
        },
    )
    assert result["data"]["updateTable"]["success"], result


def _get(port: int, path: str) -> dict:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", headers={"X-Provisa-Role": "org_admin"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _graphql_field(port: int, table: str) -> str:
    """The role's GraphQL root field reading ``table``."""
    answer = _get(port, "/data/introspection")
    schema = answer.get("data", answer)["__schema"]
    (root,) = [t for t in schema["types"] if t["name"] == schema["queryType"]["name"]]
    (field,) = [
        f["name"] for f in root["fields"] if f["name"].replace("_", "").lower().endswith(table)
    ]
    return field


def _named_type(type_ref: dict) -> str:
    """The named type a field's (possibly NON_NULL / LIST wrapped) introspected type is."""
    while type_ref.get("ofType") is not None:
        type_ref = type_ref["ofType"]
    return type_ref["name"]


def _schema_properties(spec: dict) -> list[dict]:
    """Every ``properties`` object in an OpenAPI document, at any depth."""
    found: list[dict] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                found.append(props)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec)
    return found


def _grpc_ledger(boot: WorkerBoot) -> list[tuple]:
    """The ledger's rows read over gRPC with the role's published proto: (id, amount, ratio)."""
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    pool, service = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", "org_admin")
    (method,) = [
        m
        for m in service.methods
        if m.name.lower().endswith("ledger") and m.name.startswith("Query")
    ]
    row_type = pool.FindMessageTypeByName(method.output_type.full_name)
    assert row_type.fields_by_name["amount"].type == row_type.fields_by_name["amount"].TYPE_STRING
    assert row_type.fields_by_name["ratio"].type == row_type.fields_by_name["ratio"].TYPE_DOUBLE
    request_type, reply_type = GetMessageClass(method.input_type), GetMessageClass(row_type)
    with grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}") as channel:
        call = channel.unary_stream(
            f"/{service.full_name}/{method.name}",
            request_serializer=request_type.SerializeToString,
            response_deserializer=reply_type.FromString,
        )
        replies = call(request_type(), metadata=(("x-provisa-role", "org_admin"),), timeout=60)
        return sorted((r.id, r.amount, r.ratio) for r in replies)


def _bolt_ledger(boot: WorkerBoot) -> list[dict]:
    """The ledger's rows read over Bolt with the Neo4j driver."""
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=("org_admin", ""))
    try:
        with driver.session() as session:
            return [
                r.data()
                for r in session.run(
                    "MATCH (n:Ledger) RETURN n.id AS id, n.amount AS amount, n.ratio AS ratio "
                    "ORDER BY id"
                )
            ]
    finally:
        driver.close()


def _every_pgwire_form_reads_the_rows(conn: Any) -> None:
    """REQ-2194: the ledger read straight from its PostgreSQL source in each form the protocol has:
    a simple query, an extended one (the source's own messages passed on) with text and binary
    results, one outside UTC (its rows decoded and encoded again), a cursor fetched forward and
    back, and COPY."""
    rows = [(1, Decimal("12.50"), 0.5, 3), (2, Decimal("0.25"), 0.25, 4)]
    bound = "SELECT id, amount, ratio, small FROM sales.ledger WHERE id > %s ORDER BY id"
    assert conn.execute(_QUERY).fetchall() == rows
    assert conn.execute(bound, (0,)).fetchall() == rows
    assert conn.execute(bound, (0,), binary=True).fetchall() == rows
    conn.execute("SET TimeZone = 'Asia/Tokyo'")
    assert conn.execute(_QUERY).fetchall() == rows
    assert conn.execute(bound, (0,)).fetchall() == rows
    conn.execute("SET TimeZone = 'UTC'")
    with conn.transaction():
        conn.execute(f"DECLARE c SCROLL CURSOR FOR {_QUERY}")
        assert conn.execute("FETCH 1 FROM c").fetchall() == rows[:1]
        assert conn.execute("FETCH ALL FROM c").fetchall() == rows[1:]
        assert conn.execute("FETCH BACKWARD 2 FROM c").fetchall() == rows[::-1]
        conn.execute("CLOSE c")
    with conn.cursor() as cursor, cursor.copy(f"COPY ({_QUERY}) TO STDOUT") as copied:
        text = b"".join(copied).decode()
    assert text.splitlines() == ["1\t12.50\t0.5\t3", "2\t0.25\t0.25\t4"]


def _until(read, wanted, timeout: float = 120.0):
    """``read()`` once it answers ``wanted`` — a model change is served once the runtime has
    reloaded it, which is not the instant the change is saved."""
    deadline = time.monotonic() + timeout
    while True:
        got = read()
        if wanted(got) or time.monotonic() > deadline:
            return got
        time.sleep(2)


# REQ-826, REQ-1961: a size a person declares over an unsized numeric (not the measured one), and
# what the engine route answers when the size does not hold a value. The widest value
# numeric(20,5) holds, which a double cannot carry.
_DECLARED = "123456789012345.12345"
_FEDERATED_SQL = "-- @provisa route=federated\nSELECT id, amount FROM sales.measures ORDER BY id"


def _http_answer(port: int, body: dict, headers: dict | None = None) -> str:
    """The text of an HTTP answer, a refusal's status included."""
    try:
        return json.dumps(
            _post(port, "/data/sql" if "sql" in body else "/data/graphql", body, headers)
        )
    except urllib.error.HTTPError as refused:
        return refused.read().decode()


def _a_declared_size_is_read_exactly_or_refused_by_name(boot: WorkerBoot) -> None:
    """A table registered through the admin API with its unsized numeric declared numeric(20,5):
    on the engine route (DuckDB) it is read exactly, cast at its source, and once a value has
    more decimals than the size holds, each surface refuses the read with one message (22003)
    naming the column, the table and what to do. gRPC has no route hint, so its read of the
    table is the source's own (an open question in the job's report)."""
    import psycopg

    http_port, flight_port = boot.ports["http"], boot.ports["flight"]
    registered = _post(
        http_port,
        "/admin/graphql",
        {
            "query": 'mutation { registerTable(input: {sourceId: "sales-pg", '
            'domainId: "sales", schemaName: "public", tableName: "measures", columns: ['
            '{name: "id", visibleTo: ["org_admin"], dataType: "integer"}, '
            '{name: "amount", visibleTo: ["org_admin"], dataType: "numeric(20,5)"}]}) '
            "{ success message } }"
        },
    )
    assert registered["data"]["registerTable"]["success"], registered

    def _read():
        try:
            return _flight(flight_port, _FEDERATED_SQL).column("amount").to_pylist()
        except fl.FlightError as not_yet:
            return not_yet

    exact = [Decimal(_DECLARED), Decimal("0.50000")]
    assert _until(_read, lambda got: got == exact) == exact
    answered = json.loads(_http_answer(http_port, {"sql": _FEDERATED_SQL, "role": "org_admin"}))
    assert [row["amount"] for row in answered["data"]["sql"]] == [_DECLARED, "0.50000"]

    source = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with source.connect() as conn:
        conn.execute(sa.text("INSERT INTO public.measures VALUES (3, 0.123456)"))
    source.dispose()

    refusal = (
        "column 'amount' of sales-pg.public.measures holds a value its registered type "
        "numeric(20,5) does not hold: register the column as numeric(p,s), s the most decimals "
        "and p - s the most digits before the point a value of it can have"
    )
    with pytest.raises(fl.FlightError) as flight:
        _flight(flight_port, _FEDERATED_SQL)
    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user="org_admin",
        password="x",
        dbname="provisa",
        connect_timeout=10,
        autocommit=True,
    ) as conn:
        with pytest.raises(psycopg.Error) as pgwire:
            conn.execute(_FEDERATED_SQL).fetchall()
    measures = _graphql_field(http_port, "measures")
    answers = {
        "Flight SQL": str(flight.value),
        "pgwire": str(pgwire.value),
        "SQL over HTTP": _http_answer(http_port, {"sql": _FEDERATED_SQL, "role": "org_admin"}),
        "GraphQL": _http_answer(
            http_port,
            {"query": f"query @route(engine: FEDERATED) {{ {measures} {{ id amount }} }}"},
            {"X-Provisa-Role": "org_admin"},
        ),
    }
    assert pgwire.value.sqlstate == "22003", answers["pgwire"]
    unlike = {name: text for name, text in answers.items() if refusal not in text}
    assert not unlike, unlike


def test_a_numeric_is_listed_and_read_as_the_model_declares_it_on_every_surface():
    boot = WorkerBoot(
        1,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        # REQ-2171 (JSON FORM SETTINGS): the strings below are the form of this setting turned on.
        env={"PROVISA_EXACT_DECIMALS": "true"},
    )
    boot.create_database()
    try:
        source = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with source.connect() as conn:
            conn.execute(
                sa.text(
                    "CREATE TABLE public.ledger (id integer PRIMARY KEY, amount numeric(18,2), "
                    "ratio numeric, small smallint)"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE TABLE public.codes (id integer PRIMARY KEY, code varchar(20), "
                    "flag char(3))"
                )
            )
            conn.execute(sa.text("INSERT INTO public.codes VALUES (1, 'A-1', 'yes')"))
            conn.execute(
                sa.text("CREATE TABLE public.measures (id integer PRIMARY KEY, amount numeric)")
            )
            conn.execute(sa.text(f"INSERT INTO public.measures VALUES (1, {_DECLARED}), (2, 0.5)"))
            conn.execute(
                sa.text("INSERT INTO public.ledger VALUES (1, 12.50, 0.5, 3), (2, 0.25, 0.25, 4)")
            )
        source.dispose()
        base = _config(
            os.environ.get("PG_HOST", "localhost"),
            int(os.environ.get("PG_PORT", "5432")),
            boot.database,
        )
        boot._extra_config = {
            "tables": [
                *base["tables"],
                {
                    "source_id": "sales-pg",
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "ledger",
                    "columns": _columns("numeric(18,2)"),
                },
            ]
        }
        boot.start()
        boot.wait_all_ready(timeout=300)
        flight_port, http_port = boot.ports["flight"], boot.ports["http"]

        declared = {
            "id": pa.int32(),
            "amount": pa.decimal128(18, 2),
            "ratio": pa.float64(),
            "small": pa.int16(),
        }

        # The catalog lists the registered types...
        listed = _listed(flight_port)
        assert {f.name: f.type for f in listed} == declared

        # ...a read returns them, exact where the size is recorded...
        rows = _flight(flight_port, _QUERY)
        assert {f.name: f.type for f in rows.schema} == declared
        assert rows.column("amount").to_pylist() == [Decimal("12.50"), Decimal("0.25")]
        assert rows.column("ratio").to_pylist() == [0.5, 0.25]

        # ...and a read of no rows returns the same schema.
        none = _flight(
            flight_port, "SELECT id, amount, ratio, small FROM sales.ledger WHERE id < 0"
        )
        assert none.num_rows == 0
        assert {f.name: f.type for f in none.schema} == declared

        # A computed column is its engine's, exact as sent: the square of a two-digit scale has
        # four digits after the point, whatever the model says of the column squared.
        # (Over a PostgreSQL direct route the product arrives with no size and is floating point;
        # over an engine route it is the engine's exact decimal. The value is the same.)
        squared = _flight(
            flight_port, "SELECT amount * amount AS sq FROM sales.ledger WHERE id = 1"
        )
        assert [float(v) for v in squared.column("sq").to_pylist()] == [156.25]

        # pgwire returns a sized numeric as a numeric, and one the model records no size for as
        # float8 — described so and sent so (the governed statement casts it at its source).
        import psycopg

        with psycopg.connect(
            host="127.0.0.1",
            port=boot.ports["pgwire"],
            user="org_admin",
            password="x",
            dbname="provisa",
            connect_timeout=10,
            autocommit=True,
        ) as conn:
            cursor = conn.execute(_QUERY)
            described = {d.name: d.type_code for d in cursor.description or []}
            first = cursor.fetchall()[0]
            assert first[1] == Decimal("12.50")
            assert described["amount"] == 1700  # numeric
            assert described["ratio"] == 701  # float8
            assert first[2] == 0.5 and isinstance(first[2], float)
            _every_pgwire_form_reads_the_rows(conn)

        # A computed decimal PostgreSQL reports no size for is floating point, whatever its rows
        # hold (#202); stating its size keeps it exact.
        loose = _flight(flight_port, "SELECT amount / 3 AS q FROM sales.ledger ORDER BY id")
        assert loose.schema.field("q").type == pa.float64()
        stated = _flight(
            flight_port,
            "SELECT CAST(amount / 3 AS NUMERIC(12, 6)) AS q FROM sales.ledger ORDER BY id",
        )
        assert stated.schema.field("q").type == pa.decimal128(12, 6)
        assert stated.column("q").to_pylist() == [Decimal("4.166667"), Decimal("0.083333")]

        # HTTP answers JSON, which has no decimal: a sized numeric is the string of its exact
        # digits (REQ-1867, amended 2026-11-02).
        answered = _post(http_port, "/data/sql", {"sql": _QUERY, "role": "org_admin"})
        assert [row["amount"] for row in answered["data"]["sql"]] == ["12.50", "0.25"]

        # GraphQL, REST and JSON:API answer JSON too: the same exact digits on each, and the
        # unsized numeric as the floating point its source cast it to.
        ledger = _graphql_field(http_port, "ledger")
        graphql = _post(
            http_port,
            "/data/graphql",
            {"query": f"{{ {ledger} {{ id amount ratio }} }}"},
            {"X-Provisa-Role": "org_admin"},
        )
        assert "errors" not in graphql, graphql
        assert sorted((r["id"], r["amount"], r["ratio"]) for r in graphql["data"][ledger]) == [
            (1, "12.50", 0.5),
            (2, "0.25", 0.25),
        ]
        rest = _get(http_port, "/data/rest/sales/ledger")
        rest_rows = rest["data"] if isinstance(rest, dict) else rest
        assert sorted((r["id"], r["amount"], r["ratio"]) for r in rest_rows) == [
            (1, "12.50", 0.5),
            (2, "0.25", 0.25),
        ]
        jsonapi = _get(http_port, "/data/jsonapi/sales/ledger")
        assert sorted(
            (r["attributes"]["amount"], r["attributes"]["ratio"]) for r in jsonapi["data"]
        ) == [("0.25", 0.25), ("12.50", 0.5)]

        # The GraphQL schema declares what is served (amended 2026-11-23): a sized numeric is a
        # String of its exact digits, an unsized one a Float; the OpenAPI and JSON:API
        # descriptions built from it say the same.
        answer = _get(http_port, "/data/introspection")
        types = {t["name"]: t for t in answer.get("data", answer)["__schema"]["types"]}
        query_type = answer.get("data", answer)["__schema"]["queryType"]["name"]

        def _field_types(type_name: str) -> dict[str, str]:
            return {f["name"]: _named_type(f["type"]) for f in types[type_name]["fields"]}

        declared_gql = _field_types(_field_types(query_type)[ledger])
        assert set(declared_gql) >= {"id", "amount", "ratio", "small"}
        assert declared_gql["amount"] == "String"
        assert declared_gql["ratio"] == "Float"

        # Aggregates are on for a registered table unless it turns them off (REQ-2400), so the
        # schema also declares one type per aggregate function over the same columns. A sized
        # numeric is still aggregated as a number: its avg, stddev and variance are computed numbers
        # (Float), its min and max are values of the column (String of its digits), and its sum is
        # exact and carried as the column is (REQ-1961, amended 2026-12-11).
        ledger_aggregate = _graphql_field(http_port, "ledgeraggregate")
        functions = _field_types(
            _field_types(_field_types(query_type)[ledger_aggregate])["aggregate"]
        )
        for function in ("avg", "stddev", "variance"):
            computed = _field_types(functions[function])
            assert (computed["amount"], computed["ratio"]) == ("Float", "Float"), function
        for function in ("sum", "min", "max"):
            stored = _field_types(functions[function])
            assert (stored["amount"], stored["ratio"]) == ("String", "Float"), function
        aggregated = _post(
            http_port,
            "/data/graphql",
            {
                "query": f"{{ {ledger_aggregate} {{ aggregate {{ count sum {{ amount }} "
                "min { amount } max { amount } } } }"
            },
            {"X-Provisa-Role": "org_admin"},
        )
        assert "errors" not in aggregated, aggregated
        assert aggregated["data"][ledger_aggregate]["aggregate"] == {
            "count": 2,
            "sum": {"amount": "12.75"},
            "min": {"amount": "0.25"},
            "max": {"amount": "12.50"},
        }
        # Each description declares a nullable column's schema as admitting null (OpenAPI 3.1,
        # value_schemas.nullable), and the unsized numeric, and a numeric's computed aggregates, as
        # the floating point they are: a number or a float special's string, as a source's NaN is
        # written (REQ-2171).
        floating = {
            "anyOf": [
                {"type": "number", "format": "double"},
                {"type": "string", "enum": ["NaN", "Infinity", "-Infinity"]},
                {"type": "null"},
            ]
        }
        digits = {"type": ["string", "null"]}
        for spec_path in ("/data/rest/openapi.json", "/data/jsonapi/openapi.json"):
            spec = _get(http_port, spec_path)
            if spec_path == "/data/rest/openapi.json":
                # The REST spec describes an aggregate's result apart from the row: its avg,
                # stddev and variance are numbers, its sum, min and max are typed as the column
                # (REQ-1961), each null over zero rows (REQ-2400).
                schemas = spec["components"]["schemas"]
                (name,) = [n for n in schemas if n.lower().endswith("ledgeraggregateresult")]
                result = schemas.pop(name)["properties"]
                for function in ("avg", "stddev", "variance"):
                    computed = result[function]["properties"]["amount"]
                    assert computed == floating, (function, computed)
                for function in ("sum", "min", "max"):
                    stored = result[function]["properties"]["amount"]
                    assert stored == digits, (function, stored)
            described = [
                props
                for props in _schema_properties(spec)
                if {"amount", "ratio", "small"} <= set(props)
            ]
            assert described, spec_path
            for props in described:
                assert props["amount"] == digits, (spec_path, props["amount"])
                assert props["ratio"] == floating, (spec_path, props["ratio"])

        # A GraphQL comparison on a sized numeric compares numbers, not text: as text "12.50"
        # sorts before "9.75".
        greater = _post(
            http_port,
            "/data/graphql",
            {"query": f'{{ {ledger}(where: {{amount: {{gt: "9.75"}}}}) {{ id amount }} }}'},
            {"X-Provisa-Role": "org_admin"},
        )
        assert "errors" not in greater, greater
        assert greater["data"][ledger] == [{"id": 1, "amount": "12.50"}]

        # gRPC: the proto field of a sized numeric is a string carrying its exact digits; an
        # unsized numeric's is a double.
        assert _grpc_ledger(boot) == [(1, "12.50", 0.5), (2, "0.25", 0.25)]

        # Bolt: a sized numeric is a string of its exact digits; an unsized one a float.
        assert _bolt_ledger(boot) == [
            {"id": 1, "amount": "12.50", "ratio": 0.5},
            {"id": 2, "amount": "0.25", "ratio": 0.25},
        ]

        # A varchar(n) or char(n) column is text in the model and keeps its native type: pgwire
        # describes it with that type's OID and length typmod, and pg_attribute agrees
        # (amended 2026-10-28, VARCHAR AND CHAR KEEP THEIR TYPE).
        registered = _post(
            http_port,
            "/admin/graphql",
            {
                "query": 'mutation { registerTable(input: {sourceId: "sales-pg", '
                'domainId: "sales", schemaName: "public", tableName: "codes", columns: ['
                '{name: "id", visibleTo: ["org_admin"], dataType: "integer"}, '
                '{name: "code", visibleTo: ["org_admin"], dataType: "text"}, '
                '{name: "flag", visibleTo: ["org_admin"], dataType: "text"}]}) '
                "{ success message } }"
            },
        )
        assert registered["data"]["registerTable"]["success"], registered

        def _codes_described():
            try:
                with psycopg.connect(
                    host="127.0.0.1",
                    port=boot.ports["pgwire"],
                    user="org_admin",
                    password="x",
                    dbname="provisa",
                    connect_timeout=10,
                    autocommit=True,
                ) as conn:
                    cursor = conn.execute("SELECT code, flag FROM sales.codes")
                    wire = [(d.name, d.type_code, d.display_size) for d in cursor.description or []]
                    cursor.fetchall()
                    listed = conn.execute(
                        "SELECT a.attname, a.atttypid::int, a.atttypmod FROM pg_attribute a "
                        "JOIN pg_class c ON c.oid = a.attrelid WHERE c.relname = 'codes' "
                        "AND a.attname IN ('code', 'flag') ORDER BY a.attname"
                    ).fetchall()
                    return wire, listed
            except psycopg.Error as not_yet:
                return not_yet

        wanted = (
            [("code", 1043, 20), ("flag", 1042, 3)],
            [("code", 1043, 24), ("flag", 1042, 7)],
        )
        assert _until(_codes_described, lambda got: got == wanted) == wanted

        _a_declared_size_is_read_exactly_or_refused_by_name(boot)

        # The model's size for the column changes: the next read is typed by the new declaration.
        _declare_amount(http_port, "numeric(18,3)")
        wider = _until(
            lambda: _flight(flight_port, _QUERY).schema.field("amount").type,
            lambda got: got == pa.decimal128(18, 3),
        )
        assert wider == pa.decimal128(18, 3)
        assert _listed(flight_port).field("amount").type == pa.decimal128(18, 3)
        assert _flight(flight_port, _QUERY).column("amount").to_pylist() == [
            Decimal("12.500"),
            Decimal("0.250"),
        ]

        # A size the stored values do not fit is refused naming the column, never rounded.
        _declare_amount(http_port, "numeric(18,1)")

        def _read_or_refusal():
            try:
                return _flight(flight_port, _QUERY)
            except fl.FlightError as refused:
                return refused

        refused = _until(_read_or_refusal, lambda got: isinstance(got, fl.FlightError))
        assert isinstance(refused, fl.FlightError), "0.25 was read as numeric(18,1)"
        assert "amount" in str(refused) and "registered" in str(refused)

        # A size no numeric can have is not saved at all.
        impossible = _post(
            http_port,
            "/admin/graphql",
            {
                "query": 'mutation { updateTable(input: {sourceId: "sales-pg", domainId: "sales", '
                f'schemaName: "public", tableName: "ledger", version: {_ledger_version(http_port)}, '
                'columns: [{name: "amount", visibleTo: ["org_admin"], dataType: "numeric(5,9)"}]}) '
                "{ success message } }"
            },
        )
        assert impossible.get("errors") or not impossible["data"]["updateTable"]["success"]
    finally:
        boot.cleanup()
