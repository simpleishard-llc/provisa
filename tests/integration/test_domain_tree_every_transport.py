# Copyright (c) 2026 Kenneth Stott
# Canary: 0cb840c4-f8bb-4ed5-9f5a-d25aab0e5475
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A grant on a business unit's domain reaches the domains under it, on every transport.

One real server. ``sales`` (the orders table) sits under ``retail``; ``finance`` (a depots
table) stands alone. Four roles, each granted ONE domain:

* ``bu_reader`` — ``retail``: reads ``sales.orders``, a table of a domain it never lists;
* ``bu_filtered`` — ``retail``, with a row filter on ``retail``: the filter is carried down the
  tree to the orders table;
* ``late_reader`` — ``finance``: reaches neither ``sales.orders`` nor an organization added
  under ``retail`` through the admin API, which ``bu_reader`` reaches without being edited;
* ``org_admin`` — every domain.

The table is still ``sales.orders`` and ``s__orders`` everywhere: the tree changes who reaches
a domain, never how a table is addressed. Everything here lands on the TEST instance: a
dedicated server on its own ports and database.

A second server holds the tree and role inheritance together: a role that inherits from one held to
a row filter on ``retail`` reads, updates and deletes the rows its parent does, and one of two such
parents the rows either does (REQ-1677)."""

# Requirements: REQ-1363, REQ-1677, REQ-2188

from __future__ import annotations

import json
import os
import time

import pytest
import sqlalchemy as sa

from tests.integration.test_row_filter_every_transport import _TRANSPORTS, _http, _ok
from tests.integration.test_write_admission_every_surface import (
    _bolt as _write_bolt,
    _cypher_http as _write_cypher,
    _graphql as _write_graphql,
    _pgwire_send as _write_pgwire,
    _sql_http as _write_sql,
)
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_NEW_ROLES = {"bu_reader": "retail", "bu_filtered": "retail", "late_reader": "finance"}
_ALL = {1, 2, 3, 4}
_EAST = {1, 3}


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    # org_admin is every org's reserved role, never declared in the file (REQ-1349), so it is named
    # here beside the declared ones: a column is served only to the roles it lists.
    roles = ["org_admin", *(r["id"] for r in base["roles"]), *_NEW_ROLES]
    for column in orders["columns"]:
        column["visible_to"] = roles
    depots = {
        "source_id": "sales-pg",
        "domain_id": "finance",
        "schema": "public",
        "table": "depots",
        "columns": [{"name": "id", "data_type": "integer", "visible_to": roles}],
    }
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "domains": [
                {"id": "retail", "description": "business unit"},
                {"id": "sales", "description": "organization", "parent_domain_id": "retail"},
                {"id": "finance", "description": "another business unit"},
            ],
            "tables": [orders, depots],
            "roles": base["roles"]
            + [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": [domain],
                }
                for role, domain in _NEW_ROLES.items()
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "domain_id": "retail",
                    "role_id": "bu_filtered",
                    "filter": "region = 'east'",
                },
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            conn.execute(sa.text("INSERT INTO public.orders VALUES (3, 'east'), (4, 'west')"))
            conn.execute(sa.text("CREATE TABLE public.depots (id integer PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO public.depots VALUES (10)"))
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _admin(boot, query: str) -> dict:
    out = _ok(*_http(boot, "org_admin", "POST", "/admin/graphql", {"query": query}))
    assert "errors" not in out, out
    return out["data"]


def _orders_over_sql(boot, role: str) -> tuple[int, str]:
    return _http(boot, role, "POST", "/data/sql", {"sql": "SELECT id FROM sales.orders"})


def _reads_no_order(boot, role: str) -> bool:
    """Whether ``role`` is refused the orders table: an error, never a row."""
    status, body = _orders_over_sql(boot, role)
    if status != 200:
        return True
    answered = json.loads(body)
    return bool(answered.get("errors")) and not (answered.get("data") or {}).get("sql")


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_business_unit_grant_reads_a_table_of_a_domain_under_it(server, transport):
    read = _TRANSPORTS[transport]
    assert read(server, "org_admin") == _ALL
    assert read(server, "bu_reader") == _ALL


def test_a_grant_beside_the_business_unit_reads_no_order(server):
    assert _reads_no_order(server, "late_reader"), _orders_over_sql(server, "late_reader")


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_row_filter_on_the_business_unit_covers_the_domains_under_it(server, transport):
    assert _TRANSPORTS[transport](server, "bu_filtered") == _EAST


def test_the_tree_is_reported_and_the_stored_grant_is_not_rewritten(server):
    data = _admin(server, "{ domains { id parentDomainId } roles { id domainAccess } }")
    parents = {d["id"]: d["parentDomainId"] for d in data["domains"]}
    assert (parents["sales"], parents["retail"], parents["finance"]) == ("retail", None, None)
    granted = {r["id"]: r["domainAccess"] for r in data["roles"]}
    assert granted["bu_reader"] == ["retail"]  # the grant that was made, not the flattened one


def test_a_domain_with_children_is_refused_deletion_naming_them(server):
    refused = _admin(server, 'mutation { deleteDomain(id: "retail") { success code params } }')[
        "deleteDomain"
    ]
    assert (refused["success"], refused["code"]) == (False, "schema.domain_has_dependents")
    assert ("domain", "sales") in {(d["kind"], d["id"]) for d in refused["params"]["dependents"]}


def test_an_unknown_parent_is_refused_by_name(server):
    refused = _admin(
        server,
        'mutation { createDomain(input: {id: "retail_latam", parentDomainId: "ghost"}) '
        "{ success code message } }",
    )["createDomain"]
    assert (refused["success"], refused["code"]) == (False, "schema.domain_parent_invalid")
    assert refused["message"] == "Parent domain 'ghost' not found"


def _domains_seen(boot, role: str) -> set[str]:
    out = _ok(*_http(boot, role, "POST", "/admin/graphql", {"query": "{ domains { id } }"}))
    assert "errors" not in out, out
    return {d["id"] for d in out["data"]["domains"]}


def test_an_organization_added_under_a_granted_unit_is_reached_without_editing_the_role(server):
    assert "retail_latam" not in _domains_seen(server, "bu_reader")
    added = _admin(
        server,
        'mutation { createDomain(input: {id: "retail_latam", description: "organization", '
        'parentDomainId: "retail"}) { success message } }',
    )["createDomain"]
    assert added["success"], added["message"]
    assert "retail_latam" in _domains_seen(server, "bu_reader")
    assert "retail_latam" not in _domains_seen(server, "late_reader")
    granted = {
        r["id"]: r["domainAccess"] for r in _admin(server, "{ roles { id domainAccess } }")["roles"]
    }
    assert granted["bu_reader"] == ["retail"]


# --- the tree and role inheritance together (REQ-1677) --------------------------------------------

_SEED = {1: "east", 2: "west", 3: "east", 4: "west", 5: "north", 6: "north"}
# Each role: the roles it inherits from, the one domain it is given.
_LINE = {
    "unit_reader": ([], "retail"),
    "unit_child": (["unit_reader"], "retail"),
    "unit_grandchild": (["unit_child"], "sales"),
    "north_reader": ([], "retail"),
    "either_reader": (["unit_reader", "north_reader"], "retail"),
    "whole_reader": ([], "retail"),
    "whole_child": (["whole_reader"], "retail"),
}
# A filter on ``retail`` for each right, no two alike: a write held by the read filter alone, or by
# the other write's, changes other rows than these.
_HELD_TO = {
    "unit_reader": {"R": "region = 'east'", "U": "id IN (1, 2)", "D": "id IN (3, 4)"},
    "north_reader": {"R": "region = 'north'", "U": "id = 5", "D": "id = 6"},
}
_READS = {
    "unit_reader": {1, 3},
    "unit_child": {1, 3},
    "unit_grandchild": {1, 3},
    "north_reader": {5, 6},
    "either_reader": {1, 3, 5, 6},
    "whole_reader": set(_SEED),
    "whole_child": set(_SEED),
}
_INSERT_SEED = ", ".join(f"({i}, '{region}')" for i, region in _SEED.items())


@pytest.fixture(scope="module")
def line():
    roots = [role for role, (parents, _domain) in _LINE.items() if not parents]
    columns = [
        {
            "name": name,
            "data_type": data_type,
            "visible_to": ["org_admin", *roots],
            "is_primary_key": name == "id",
        }
        for name, data_type in (("id", "integer"), ("region", "varchar"))
    ]
    table = {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "columns": columns,
    }
    # Every row, so that the filter for the right alone says which a write may touch.
    grants = [
        grant
        for role in roots
        for grant in (
            {
                "role": role,
                "operation": "update",
                "columns": ["region"],
                "rows": "TRUE",
                "check": "TRUE",
            },
            {"role": role, "operation": "delete", "rows": "TRUE"},
        )
    ]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "domains": [
                {"id": "retail", "description": "business unit"},
                {"id": "sales", "description": "organization", "parent_domain_id": "retail"},
            ],
            "tables": [
                {**table, "table": "orders", "write_grants": grants},
                # Always read from its copy.
                {**table, "table": "stock", "replicate": 0, "cache_ttl": 3600},
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "write"],
                    "domain_access": [domain],
                    "parents": parents,
                }
                for role, (parents, domain) in _LINE.items()
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "domain_id": "retail",
                    "role_id": role,
                    "filter": expr,
                    "rights": [right],
                }
                for role, held in _HELD_TO.items()
                for right, expr in held.items()
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            conn.execute(sa.text("CREATE TABLE public.stock (id integer PRIMARY KEY, region text)"))
            conn.execute(sa.text(f"INSERT INTO public.stock VALUES {_INSERT_SEED}"))
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


@pytest.fixture
def at_source(line):
    """``public.orders`` at its seed, and a connection to the source's own database."""
    engine = sa.create_engine(line.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("DELETE FROM public.orders"))
        conn.execute(sa.text(f"INSERT INTO public.orders VALUES {_INSERT_SEED}"))
        yield conn
    engine.dispose()


def _sql_ids(boot, role: str, sql: str) -> set[int]:
    return {
        r["id"] for r in _ok(*_http(boot, role, "POST", "/data/sql", {"sql": sql}))["data"]["sql"]
    }


def _stock_sql(boot, role: str) -> set[int]:
    return _sql_ids(boot, role, "SELECT id FROM sales.stock")


def _stock_graphql(boot, role: str) -> set[int]:
    out = _ok(*_http(boot, role, "POST", "/data/graphql", {"query": "{ s__stock { id } }"}))
    return {r["id"] for r in out["data"]["s__stock"]}


def _stock_cypher(boot, role: str) -> set[int]:
    query = {"query": "MATCH (n:Stock) RETURN n.id AS id"}
    return {r["id"] for r in _ok(*_http(boot, role, "POST", "/data/cypher", query))["rows"]}


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_role_reads_the_rows_the_roles_it_inherits_from_do(line, at_source, transport):
    read = _TRANSPORTS[transport]
    assert {role: read(line, role) for role in _LINE} == _READS


def test_a_copied_table_is_read_by_the_same_filters(line):
    deadline = time.monotonic() + 120
    while True:  # until its first build the copy is answered as building
        status, body = _http(
            line, "org_admin", "POST", "/data/sql", {"sql": "SELECT id FROM sales.stock"}
        )
        if status == 200:
            break
        assert status in (503, 504) and time.monotonic() < deadline, body
        time.sleep(1)
    engine = sa.create_engine(line.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("INSERT INTO public.stock VALUES (7, 'east')"))
    engine.dispose()
    for read in (_stock_sql, _stock_graphql, _stock_cypher):
        # 7 is at the source alone: every one of these reads is the copy's.
        assert {role: read(line, role) for role in _LINE} == _READS


def test_a_kept_answer_is_each_roles_own(line, at_source):
    kept = "-- @provisa cache=true\nSELECT id FROM sales.orders"
    assert _sql_ids(line, "org_admin", kept) == set(_SEED)
    assert {role: _sql_ids(line, role, kept) for role in _LINE} == _READS
    at_source.execute(sa.text("INSERT INTO public.orders VALUES (7, 'east')"))
    # 7 is at the source alone: these are the answers that were kept.
    assert {role: _sql_ids(line, role, kept) for role in _LINE} == _READS


_WRITES = {
    "sql_http": (
        _write_sql,
        "UPDATE sales.orders SET region = 'moved'",
        "DELETE FROM sales.orders",
    ),
    "pgwire": (
        _write_pgwire,
        "UPDATE sales.orders SET region = 'moved'",
        "DELETE FROM sales.orders",
    ),
    "cypher_http": (
        _write_cypher,
        "MATCH (n:Orders) WHERE n.id > 0 SET n.region = 'moved'",
        "MATCH (n:Orders) WHERE n.id > 0 DELETE n",
    ),
    "bolt": (
        _write_bolt,
        "MATCH (n:Orders) WHERE n.id > 0 SET n.region = 'moved'",
        "MATCH (n:Orders) WHERE n.id > 0 DELETE n",
    ),
    "graphql": (
        _write_graphql,
        's__updateOrders(set: {region: "moved"}, where: {id: {gt: 0}}) { affected_rows }',
        "s__deleteOrders(where: {id: {gt: 0}}) { affected_rows }",
    ),
}


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("surface", list(_WRITES))
def test_a_role_writes_the_rows_the_roles_it_inherits_from_do(line, at_source, surface, operation):
    send, update, delete = _WRITES[surface]

    def changed(role: str) -> set[int]:
        """The orders a write of every order by ``role`` changed or removed AT THE SOURCE."""
        at_source.execute(sa.text("DELETE FROM public.orders"))
        at_source.execute(sa.text(f"INSERT INTO public.orders VALUES {_INSERT_SEED}"))
        accepted, answer = send(line, role, update if operation == "update" else delete)
        assert accepted, answer
        left = {
            i: region for i, region in at_source.execute(sa.text("SELECT * FROM public.orders"))
        }
        return {i for i, region in _SEED.items() if left.get(i) != region}

    wrote = {role: changed(role) for role in _LINE}
    # A statement may read the rows it writes too, so its read filter may narrow it further.
    unit, north = ({1, 2}, {5}) if operation == "update" else ({3, 4}, {6})
    assert wrote["unit_reader"] and wrote["unit_reader"] <= unit
    assert wrote["north_reader"] == north
    assert wrote["unit_child"] == wrote["unit_grandchild"] == wrote["unit_reader"]
    assert wrote["either_reader"] >= wrote["unit_reader"] | north
    assert wrote["either_reader"] <= unit | north
    assert wrote["whole_child"] == wrote["whole_reader"] == set(_SEED)
