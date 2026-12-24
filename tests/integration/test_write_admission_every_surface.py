# Copyright (c) 2026 Kenneth Stott
# Canary: 2c7e4b19-8f63-4d05-a9b2-6e1d3f8c5a70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One admission for every data write, on every surface that takes writes.

One real server over a PostgreSQL source, one table ``orders(id, region)``. A write is admitted
by the role's ``write`` right (REQ-868) and its write grant for the operation (REQ-2074), whose
rows and check here are the role's row filter — on the rows it touches and on the rows it leaves
behind. Every
assertion is on the rows AT THE SOURCE after the call, read directly from PostgreSQL, never on
what the surface answered alone.

Roles:

* ``org_admin``   — holds ``write``; insert, update and delete grants over both columns; no row
  filter.
* ``east_writer`` — the same rights, with a row filter ``region = 'east'``.
* ``region_only`` — holds ``write``; insert and update grants over ``region`` only, no delete.
* ``east_reader`` — reads everything in ``east``; no ``write`` right; no grant.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.helpers import config_write_grants

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_SEED = [(1, "east"), (2, "west"), (3, "east"), (4, "west")]
_ROLES = ["org_admin", "east_writer", "region_only", "east_reader"]


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    # Each test resets the source outside Provisa, which a table answered from memory shows only
    # after the hot table refresh interval (REQ-231).
    orders["hot"] = False
    for column in orders["columns"]:
        column["visible_to"] = _ROLES
        if column["name"] == "id":
            column["is_primary_key"] = True
    orders["write_grants"] = [
        *config_write_grants(["org_admin", "east_writer"], ["id", "region"]),
        {"role": "region_only", "operation": "insert", "columns": ["region"]},
        {"role": "region_only", "operation": "update", "columns": ["region"]},
    ]
    reads = ["query_development", "full_results"]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders],
            # org_admin is the reserved administrative role (REQ-1349): not declared.
            "roles": [
                {
                    "id": "east_writer",
                    "description": "Test role.",
                    "capabilities": [*reads, "write"],
                    "domain_access": ["*"],
                },
                {
                    "id": "region_only",
                    "description": "Test role.",
                    "capabilities": [*reads, "write"],
                    "domain_access": ["*"],
                },
                {
                    "id": "east_reader",
                    "description": "Test role.",
                    "capabilities": reads,
                    "domain_access": ["*"],
                },
            ],
            # A materialized view over the table, for the steps after a write.
            "views": [
                {
                    "id": "orders-by-region",
                    "sql": "SELECT region, COUNT(*) AS n FROM sales.orders GROUP BY region",
                    "materialize": True,
                    "domain_id": "sales",
                    "columns": [
                        {"name": "region", "data_type": "varchar", "visible_to": ["org_admin"]},
                        {"name": "n", "data_type": "bigint", "visible_to": ["org_admin"]},
                    ],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "east_writer",
                    "filter": "region = 'east'",
                },
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "east_reader",
                    "filter": "region = 'east'",
                },
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


@pytest.fixture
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


# --- surfaces -----------------------------------------------------------------------------------
# A surface is how it spells five writes; each call returns (accepted, what the surface answered).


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


def _sql_http(boot, role: str, sql: str) -> tuple[bool, str]:
    status, body = _http(boot, role, "POST", "/data/sql", {"sql": sql})
    return status == 200, f"{status} {body}"


def _mcp(boot, role: str, sql: str) -> tuple[bool, str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> tuple[bool, str]:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("run_sql", {"sql": sql, "role": role, "limit": 50})
                return not result.isError, "".join(getattr(c, "text", "") for c in result.content)

    return asyncio.run(_call())


def _cypher_http(boot, role: str, query: str) -> tuple[bool, str]:
    status, body = _http(boot, role, "POST", "/data/cypher", {"query": query})
    return status == 200, f"{status} {body}"


def _bolt(boot, role: str, query: str) -> tuple[bool, str]:
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, ""))
    try:
        with driver.session() as session:
            list(session.run(query))
            return True, "ok"
    except Neo4jError as exc:
        return False, str(exc)
    finally:
        driver.close()


def _graphql(boot, role: str, mutation: str) -> tuple[bool, str]:
    status, body = _http(
        boot, role, "POST", "/data/graphql", {"query": f"mutation {{ {mutation} }}"}
    )
    return status == 200 and '"errors"' not in body, f"{status} {body}"


class _Sql:
    def __init__(self, send) -> None:
        self._send = send

    def insert(self, boot, role, order_id, region):
        return self._send(
            boot, role, f"INSERT INTO sales.orders (id, region) VALUES ({order_id}, '{region}')"
        )

    def set_region(self, boot, role, order_id, region):
        return self._send(
            boot, role, f"UPDATE sales.orders SET region = '{region}' WHERE id = {order_id}"
        )

    def set_id(self, boot, role, order_id, new_id):
        return self._send(
            boot, role, f"UPDATE sales.orders SET id = {new_id} WHERE id = {order_id}"
        )

    def delete(self, boot, role, order_id):
        return self._send(boot, role, f"DELETE FROM sales.orders WHERE id = {order_id}")

    def delete_region(self, boot, role, region):
        return self._send(boot, role, f"DELETE FROM sales.orders WHERE region = '{region}'")


class _Cypher:
    def __init__(self, send) -> None:
        self._send = send

    def insert(self, boot, role, order_id, region):
        return self._send(boot, role, f"CREATE (n:Orders {{id: {order_id}, region: '{region}'}})")

    def set_region(self, boot, role, order_id, region):
        return self._send(
            boot, role, f"MATCH (n:Orders) WHERE n.id = {order_id} SET n.region = '{region}'"
        )

    def set_id(self, boot, role, order_id, new_id):
        return self._send(
            boot, role, f"MATCH (n:Orders) WHERE n.id = {order_id} SET n.id = {new_id}"
        )

    def delete(self, boot, role, order_id):
        return self._send(boot, role, f"MATCH (n:Orders) WHERE n.id = {order_id} DELETE n")

    def delete_region(self, boot, role, region):
        return self._send(boot, role, f"MATCH (n:Orders) WHERE n.region = '{region}' DELETE n")


class _GraphQL:
    def insert(self, boot, role, order_id, region):
        return _graphql(
            boot,
            role,
            f's__insertOrders(input: {{id: {order_id}, region: "{region}"}}) {{ affected_rows }}',
        )

    def set_region(self, boot, role, order_id, region):
        return _graphql(
            boot,
            role,
            f's__updateOrders(set: {{region: "{region}"}}, where: {{id: {{eq: {order_id}}}}}) '
            "{ affected_rows }",
        )

    def set_id(self, boot, role, order_id, new_id):
        return _graphql(
            boot,
            role,
            f"s__updateOrders(set: {{id: {new_id}}}, where: {{id: {{eq: {order_id}}}}}) "
            "{ affected_rows }",
        )

    def delete(self, boot, role, order_id):
        return _graphql(
            boot, role, f"s__deleteOrders(where: {{id: {{eq: {order_id}}}}}) {{ affected_rows }}"
        )

    def delete_region(self, boot, role, region):
        return _graphql(
            boot,
            role,
            f's__deleteOrders(where: {{region: {{eq: "{region}"}}}}) {{ affected_rows }}',
        )


def _pgwire_send(boot, role: str, sql: str) -> tuple[bool, str]:
    import psycopg

    try:
        with _pgwire(boot, role) as conn:
            conn.execute(sql)
        return True, "ok"
    except psycopg.Error as exc:
        return False, str(exc)


_SURFACES = {
    "sql_http": _Sql(_sql_http),
    "pgwire": _Sql(_pgwire_send),
    "mcp": _Sql(_mcp),
    "cypher_http": _Cypher(_cypher_http),
    "bolt": _Cypher(_bolt),
    "graphql": _GraphQL(),
}
_ALL = sorted(_SURFACES)


# --- the write right ------------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _ALL)
def test_a_role_without_the_write_right_writes_nothing(server, source, surface):
    s = _SURFACES[surface]
    for write in (
        lambda: s.insert(server, "east_reader", 10, "east"),
        lambda: s.set_region(server, "east_reader", 1, "changed"),
        lambda: s.delete(server, "east_reader", 1),
        lambda: s.delete_region(server, "east_reader", "east"),
    ):
        accepted, answer = write()
        assert not accepted, f"accepted: {answer}"
        assert "'write' right" in answer, answer
        assert source() == _SEED


@pytest.mark.parametrize("surface", _ALL)
def test_a_role_holding_the_rights_writes(server, source, surface):
    """The control: the same writes, as a role that holds the right and is named on the columns,
    are carried out."""
    s = _SURFACES[surface]
    accepted, answer = s.insert(server, "org_admin", 10, "north")
    assert accepted, answer
    assert (10, "north") in source()
    accepted, answer = s.set_region(server, "org_admin", 10, "south")
    assert accepted, answer
    assert (10, "south") in source()
    accepted, answer = s.delete(server, "org_admin", 10)
    assert accepted, answer
    assert source() == _SEED


# --- the columns ----------------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _ALL)
def test_a_column_that_does_not_name_the_role_is_not_written(server, source, surface):
    s = _SURFACES[surface]
    # ``region_only`` holds the write right and grants over ``region`` alone (REQ-2074).
    accepted, answer = s.set_region(server, "region_only", 2, "moved")
    assert accepted, answer
    assert (2, "moved") in source()

    # REQ-2074: a column outside the grant is refused, and an operation without its grant is
    # refused naming the table, role and operation, on every surface. GraphQL offers the role only
    # the input columns its grants hold, so there a column outside them does not validate.
    graphql = surface == "graphql"
    column = "Field 'id' is not defined by type" if graphql else "write access to column 'id'"
    for write, refusal in (
        # sets a column its grant does not name
        (lambda: s.set_id(server, "region_only", 2, 20), column),
        # an INSERT writes id too
        (lambda: s.insert(server, "region_only", 21, "west"), column),
        # it may not delete this table
        (
            lambda: s.delete(server, "region_only", 2),
            "DELETE on 'orders': role 'region_only' is not permitted to delete this table",
        ),
    ):
        before = source()
        accepted, answer = write()
        assert not accepted, f"accepted: {answer}"
        assert refusal in answer, answer
        assert source() == before


# --- the row filter -------------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _ALL)
def test_a_filtered_role_changes_only_rows_it_can_read(server, source, surface):
    s = _SURFACES[surface]
    # Writes that name a west row touch nothing.
    s.set_id(server, "east_writer", 2, 20)
    assert source() == _SEED
    s.delete(server, "east_writer", 2)
    assert source() == _SEED
    s.delete_region(server, "east_writer", "west")
    assert source() == _SEED
    # Its own rows it may change and remove.
    accepted, answer = s.set_id(server, "east_writer", 1, 11)
    assert accepted, answer
    assert source() == [(2, "west"), (3, "east"), (4, "west"), (11, "east")]
    accepted, answer = s.delete_region(server, "east_writer", "east")
    assert accepted, answer
    assert source() == [(2, "west"), (4, "west")]


@pytest.mark.parametrize("surface", _ALL)
def test_a_filtered_role_may_not_write_a_row_it_could_not_then_read(server, source, surface):
    s = _SURFACES[surface]
    accepted, answer = s.insert(server, "east_writer", 30, "west")
    assert not accepted, answer
    assert "outside role 'east_writer'" in answer, answer
    accepted, answer = s.set_region(server, "east_writer", 1, "west")
    assert not accepted, answer
    assert "outside role 'east_writer'" in answer, answer
    assert source() == _SEED

    # A row inside its filter is written.
    accepted, answer = s.insert(server, "east_writer", 31, "east")
    assert accepted, answer
    assert (31, "east") in source()


@pytest.mark.parametrize("surface", ["sql_http", "mcp"])
def test_an_unqualified_delete_removes_only_the_rows_the_role_can_read(server, source, surface):
    send = _sql_http if surface == "sql_http" else _mcp
    accepted, answer = send(server, "east_writer", "DELETE FROM sales.orders")
    assert accepted, answer
    assert source() == [(2, "west"), (4, "west")]


# --- TRUNCATE -------------------------------------------------------------------------------------


@pytest.mark.parametrize("surface", ["sql_http", "mcp"])
def test_truncate_runs_for_a_writer_with_no_row_filter(server, source, surface):
    """REQ-1942: TRUNCATE is a mutation run as itself, for a role holding write with no row filter
    on the table."""
    send = _sql_http if surface == "sql_http" else _mcp
    accepted, answer = send(server, "org_admin", "TRUNCATE TABLE sales.orders")
    assert accepted, answer
    assert source() == []


@pytest.mark.parametrize("surface", ["sql_http", "mcp"])
def test_truncate_is_refused_for_a_role_with_a_row_filter_naming_delete(server, source, surface):
    send = _sql_http if surface == "sql_http" else _mcp
    accepted, answer = send(server, "east_writer", "TRUNCATE TABLE sales.orders")
    assert not accepted, answer
    assert "row filter" in answer and "region = 'east'" in answer and "DELETE" in answer, answer
    assert source() == _SEED


@pytest.mark.parametrize("surface", ["sql_http", "mcp"])
def test_truncate_is_refused_for_a_role_without_write(server, source, surface):
    send = _sql_http if surface == "sql_http" else _mcp
    accepted, answer = send(server, "east_reader", "TRUNCATE TABLE sales.orders")
    assert not accepted, answer
    assert "'write'" in answer, answer
    assert source() == _SEED


# --- pgwire ---------------------------------------------------------------------------------------


def _pgwire(boot, role: str):
    import psycopg

    return psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    )


def _copy_in(boot, role: str, lines: list[str]) -> None:
    with _pgwire(boot, role) as conn, conn.cursor() as cur:
        with cur.copy("COPY sales.orders (id, region) FROM STDIN") as copy:
            for line in lines:
                copy.write(line + "\n")


def test_a_bulk_load_over_pgwire_is_admitted_like_an_insert(server, source):
    """``COPY … FROM STDIN`` into a registered table, admitted as an INSERT of its columns: the
    write right and the insert grant before any data is asked for, the row filter over every row
    before any row is written; rows read at the source."""
    import psycopg

    with pytest.raises(psycopg.Error, match="'write' right"):
        _copy_in(server, "east_reader", ["50\teast"])
    with pytest.raises(psycopg.Error, match="write access to column 'id'"):
        _copy_in(server, "region_only", ["51\twest"])
    # one row outside the filter refuses the whole load, before any row lands
    with pytest.raises(psycopg.Error, match="outside role 'east_writer'"):
        _copy_in(server, "east_writer", ["52\teast", "53\twest"])
    assert source() == _SEED

    _copy_in(server, "east_writer", ["54\teast", "55\teast"])
    assert source() == [*_SEED, (54, "east"), (55, "east")]
    _copy_in(server, "org_admin", ["56\twest"])
    assert (56, "west") in source()


def test_a_copy_out_over_pgwire_is_a_governed_read(server, source):
    """``COPY … TO STDOUT`` is a read and keeps working: it is planned by the pipeline every
    pgwire read is, so the role's row filter is in what it returns."""

    def _rows(role: str) -> list[tuple[int, str]]:
        with _pgwire(server, role) as conn, conn.cursor() as cur:
            with cur.copy("COPY (SELECT id, region FROM sales.orders) TO STDOUT") as copy:
                text = b"".join(bytes(chunk) for chunk in copy).decode()
        return sorted(
            (int(i), r) for i, r in (line.split("\t") for line in text.splitlines() if line)
        )

    assert _rows("org_admin") == _SEED
    assert _rows("east_reader") == [(1, "east"), (3, "east")]


# --- after a write --------------------------------------------------------------------------------

_VIEW = "view-views.view_orders_by_region"  # a view's MV is named for its table


# Each case reads its own statement (its own limit), so its cache entry is its own: the source
# fixture resets the table behind Provisa's back, which no cache entry hears about.
def _cached_query(case: str) -> dict:
    return {
        "query": f"query @cached {{ s__orders(limit: {1000 + _ALL.index(case)}) {{ id region }} }}"
    }


def _admin_gql(boot, query: str) -> dict:
    status, body = _http(boot, "org_admin", "POST", "/admin/graphql", {"query": query})
    assert status == 200, body
    return json.loads(body)


def _view_status(boot) -> str:
    listed = _admin_gql(boot, "query { mvList { id status lastError } }")["data"]["mvList"]
    return next(v for v in listed if v["id"] == _VIEW)["status"]


def _cached_read(boot, case: str) -> tuple[str, list[tuple[int, str]]]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/graphql",
        data=json.dumps(_cached_query(case)).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": "org_admin"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode())
        served = resp.headers.get("X-Provisa-Cache", "")
    rows = sorted((r["id"], r["region"]) for r in body["data"]["s__orders"])
    return served, rows


@pytest.mark.parametrize("surface", _ALL)
def test_a_write_on_any_surface_is_followed_by_the_same_steps(server, source, surface):
    """What follows a successful write is the same on every surface: a materialized view over the
    table is marked stale, and a cached read of the table is not served from before the write."""
    refreshed = _admin_gql(
        server, f'mutation {{ refreshMv(mvId: "{_VIEW}") {{ success message }} }}'
    )
    assert refreshed["data"]["refreshMv"]["success"], refreshed
    assert _view_status(server) == "fresh"
    _cached_read(server, surface)
    served, rows = _cached_read(server, surface)
    assert served == "HIT", served  # the read is being served from the cache
    assert rows == _SEED

    accepted, answer = _SURFACES[surface].insert(server, "org_admin", 60, "north")
    assert accepted, answer
    assert (60, "north") in source()

    assert _view_status(server) == "stale"
    served, rows = _cached_read(server, surface)
    assert served != "HIT", served
    assert rows == [*_SEED, (60, "north")]


# --- Cypher parameters ----------------------------------------------------------------------------


def _cypher_http_params(boot, role: str, query: str, params: dict) -> tuple[bool, str]:
    status, body = _http(boot, role, "POST", "/data/cypher", {"query": query, "params": params})
    return status == 200, f"{status} {body}"


def _bolt_params(boot, role: str, query: str, params: dict) -> tuple[bool, str]:
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, ""))
    try:
        with driver.session() as session:
            return True, json.dumps([r.data() for r in session.run(query, params)], default=str)
    except Neo4jError as exc:
        return False, str(exc)
    finally:
        driver.close()


_WITH_PARAMS = {"cypher_http": _cypher_http_params, "bolt": _bolt_params}


@pytest.mark.parametrize("surface", sorted(_WITH_PARAMS))
def test_a_cypher_write_binds_its_parameters(server, source, surface):
    send = _WITH_PARAMS[surface]
    accepted, answer = send(
        server,
        "org_admin",
        "CREATE (n:Orders {id: $id, region: $region})",
        {"id": 70, "region": "north"},
    )
    assert accepted, answer
    assert (70, "north") in source()  # the values, never "$id" / "$region"

    accepted, answer = send(
        server,
        "org_admin",
        "MATCH (n:Orders) WHERE n.id = $id SET n.region = $region",
        {"id": 70, "region": "south"},
    )
    assert accepted, answer
    assert (70, "south") in source()

    accepted, answer = send(
        server, "org_admin", "MATCH (n:Orders) WHERE n.id = $id DELETE n", {"id": 70}
    )
    assert accepted, answer
    assert source() == _SEED


@pytest.mark.parametrize("surface", sorted(_WITH_PARAMS))
def test_a_parameterised_write_affects_the_rows_its_literal_form_does(server, source, surface):
    if surface == "cypher_http":
        literal = json.loads(
            _cypher_http(
                server,
                "org_admin",
                "MATCH (n:Orders) WHERE n.region = 'east' SET n.region = 'east'",
            )[1].split(" ", 1)[1]
        )["affected_rows"]
        bound = json.loads(
            _cypher_http_params(
                server,
                "org_admin",
                "MATCH (n:Orders) WHERE n.region = $r SET n.region = $r",
                {"r": "east"},
            )[1].split(" ", 1)[1]
        )["affected_rows"]
        assert bound == literal == 2
    accepted, answer = _WITH_PARAMS[surface](
        server, "org_admin", "MATCH (n:Orders) WHERE n.region = $r DELETE n", {"r": "west"}
    )
    assert accepted, answer
    assert source() == [(1, "east"), (3, "east")]


@pytest.mark.parametrize("surface", sorted(_WITH_PARAMS))
def test_a_parameter_the_request_does_not_supply_is_refused(server, source, surface):
    accepted, answer = _WITH_PARAMS[surface](
        server, "org_admin", "CREATE (n:Orders {id: $id, region: $region})", {"id": 71}
    )
    assert not accepted, answer
    assert "Unbound Cypher parameters: ['region']" in answer, answer
    assert source() == _SEED


@pytest.mark.parametrize("surface", sorted(_WITH_PARAMS))
def test_a_bound_value_is_admitted_against_the_row_filter_like_a_literal(server, source, surface):
    accepted, answer = _WITH_PARAMS[surface](
        server,
        "east_writer",
        "CREATE (n:Orders {id: $id, region: $region})",
        {"id": 72, "region": "west"},
    )
    assert not accepted, answer
    assert "outside role 'east_writer'" in answer, answer
    assert source() == _SEED


@pytest.mark.parametrize("surface", sorted(_WITH_PARAMS))
def test_a_cypher_read_binds_its_parameters(server, source, surface):
    accepted, answer = _WITH_PARAMS[surface](
        server,
        "org_admin",
        "MATCH (n:Orders) WHERE n.id = $id RETURN n.region AS region",
        {"id": 2},
    )
    assert accepted, answer
    assert "west" in answer and "east" not in answer, answer


def test_a_pgwire_write_answers_postgresqls_command_tag(server, source):
    """A client reads a write's rowcount from the command tag (``INSERT 0 n`` / ``UPDATE n`` /
    ``DELETE n``)."""
    with _pgwire(server, "org_admin") as conn:
        assert (
            conn.execute("INSERT INTO sales.orders (id, region) VALUES (80, 'north')").rowcount == 1
        )
        assert (
            conn.execute("UPDATE sales.orders SET region = 'east' WHERE region = 'east'").rowcount
            == 2
        )
        assert conn.execute("DELETE FROM sales.orders WHERE id = 80").rowcount == 1
    assert source() == _SEED
