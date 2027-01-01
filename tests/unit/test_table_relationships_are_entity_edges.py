# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2f7a90-1c64-4b3e-9e58-a07b63d1f42c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-23, TABLE RELATIONSHIPS ARE THE ENTITY EDGES), on the default demo:
its configuration loaded into a model store, its entities and their edges built on DuckDB from its
own SQLite files and its GraphQL server's employees, and Cypher walking them. The demo states no term edge between its entities."""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from sqlalchemy import insert, select
from sqlglot import exp

from demo.graphql_server import server as shelter
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables, sources
from provisa.entities import edge_derivation
from tests.unit.test_demo_class_grounding import demo_environment
from tests.helpers import KEYRING

_REPO = Path(__file__).resolve().parents[2]
_DEMO = _REPO / "config" / "provisa-install.yaml"
_FILES = _REPO / "demo" / "files"


@pytest.fixture
async def demo(monkeypatch, control_plane):
    """A model store holding the default demo's configuration, as a launch loads it."""
    from provisa.api.app import state
    from provisa.core import secrets_providers, secrets_store
    from provisa.core.models import GraphQLRemoteConfig

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(state, "admin_db", control_plane.platform)
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setenv("PROVISA_COMMANDS_ALLOW_HOST_CODE", "true")
    for name, value in demo_environment(_DEMO).items():
        monkeypatch.setenv(name, value)
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
        await apply_config(parse_config_dict(read_config_with_includes(_DEMO)), conn)
    return db


async def _types(db) -> set[tuple[str, str, str, bool]]:
    async with db.acquire() as conn:
        return {
            (t.from_entity, t.name, t.to_entity, t.hierarchical)
            for t in await edge_derivation.in_force(conn)
        }


async def test_the_demos_table_relationships_are_its_entity_edges(demo):
    # The three ways two pets are companions stay three edges, by name.
    assert await _types(demo) == {
        ("pet", "TREATED_BY", "party", False),
        ("party", "ASKED_ABOUT", "pet", False),
        ("party", "ADOPTED", "pet", False),
        ("pet", "BONDED_PAIR", "pet", False),
        ("pet", "LITTERMATE", "pet", False),
        ("pet", "SHARES_ENCLOSURE", "pet", False),
    }
    async with demo.acquire() as conn:
        # No term edge stands between any two of them.
        assert {d.term_edges for d in await edge_derivation.derived_relationships(conn)} == {()}


# -- the edges, built from the demo's own rows ----------------------------------------------------


def _loaded() -> duckdb.DuckDBPyConnection:
    """The demo's SQLite files, its GraphQL server's employees, and its views over them, in DuckDB
    under schema ``src``."""
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    for name in ("pet_store.sqlite", "inquiries.sqlite"):
        held = sqlite3.connect(_FILES / name)
        for (table,) in held.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            read = held.execute(f"SELECT * FROM {table}")
            columns = [c[0] for c in read.description]
            rows = read.fetchall()
            typed = ", ".join(
                f"{c} {'BIGINT' if isinstance(rows[0][i], int) else 'VARCHAR'}"
                for i, c in enumerate(columns)
            )
            con.execute(f"CREATE TABLE src.{table} ({typed})")
            con.executemany(
                f"INSERT INTO src.{table} VALUES ({', '.join('?' * len(columns))})", rows
            )
        held.close()
    con.execute(
        "CREATE TABLE src.employees (id INTEGER, first_name VARCHAR, last_name VARCHAR, "
        "hire_date VARCHAR, department VARCHAR, ssn VARCHAR, contact JSON)"
    )
    con.executemany(
        "INSERT INTO src.employees VALUES (?, ?, ?, ?, ?, ?, ?)",
        [[*list(e.values())[:-1], json.dumps(e["contact"])] for e in shelter._EMPLOYEES],
    )
    for view in read_config_with_includes(_DEMO)["tables"]:
        if view["table"] in ("dim_pet", "employee_directory"):
            read = view["view_sql"].replace("pet_store", "src").replace("shelter", "src")
            con.execute(f"CREATE VIEW src.{view['table']} AS {read}")
    return con


@pytest.fixture
async def built(demo) -> SimpleNamespace:
    """The demo's entities and edges built as a refresh builds them; ``edges`` the stored edge
    table of the pet store's domain, ``rows`` the declarations it is built from."""
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_edges, refresh_plan
    from provisa.entities.served import edge_table, hub_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    async with demo.acquire() as conn:
        plans = await load_plans(conn, table_ref)
        edge_plan = await load_edge_plan(conn, table_ref)
        rows = await edge_derivation.stating_relationships(conn)
    con = _loaded()
    runtime = FakeRuntime(con)
    # DuckDB scores the similar names a party's threshold asks for (REQ-2475).
    runtime.engine = SimpleNamespace(backend=SimpleNamespace(matches_fuzzy=True))
    store = EngineStore(runtime, catalog=None, reason="test")
    book, at = ScanBook(), "2026-12-23 10:00:00"
    for plan in plans:
        await refresh_plan(plan, store, book=book, now=at, signals=Signals(), keys=KEYRING)
    await refresh_edges(edge_plan, store, book=book, now=at, signals=Signals())

    def stored(view) -> str:
        return store.table(view.schema_name, view.table_name).sql("duckdb")

    hubs = {n: stored(hub_table(n)) for n in ("pet", "party")}
    domains = {d.domain_id for d in edge_plan.declared}
    by_domain = {d: stored(edge_table(d)) for d in sorted(domains)}
    edges = " UNION ALL ".join(f"SELECT * FROM {t}" for t in by_domain.values())
    return SimpleNamespace(
        con=con, hubs=hubs, edges=f"({edges})", by_domain=by_domain, rows=rows, store=store
    )


def _named(built: Any, type_name: str, a: str, b: str, edges: str | None = None) -> list[tuple]:
    return built.con.execute(
        f"SELECT f.display_name, t.display_name FROM {edges or built.edges} e "
        f"JOIN {built.hubs[a]} f ON f.hub_key = e.from_key "
        f"JOIN {built.hubs[b]} t ON t.hub_key = e.to_key "
        f"WHERE e.type = '{type_name}'"
    ).fetchall()


#: A vet's name as the party's record shows it: the customer list's, where it holds the vet's email.
_VET_SHOWN = "COALESCE((SELECT u.name FROM src.users u WHERE u.email = v.email), v.name)"


async def test_each_visit_inquiry_and_adoption_is_one_edge(built):
    """The edges are the junction tables' rows, each between the records its row names."""
    for type_name, a, b, sql in (
        (
            "TREATED_BY",
            "pet",
            "party",
            f"SELECT p.name, {_VET_SHOWN} FROM src.pet_visits j JOIN src.pets p ON p.id = j.pet_id "
            "JOIN src.vets v ON v.id = j.vet_id",
        ),
        (
            "ASKED_ABOUT",
            "party",
            "pet",
            "SELECT u.name, p.name FROM src.inquiries j JOIN src.users u ON u.id = j.user_id "
            "JOIN src.pets p ON p.id = j.pet_id",
        ),
        (
            "ADOPTED",
            "party",
            "pet",
            "SELECT u.name, p.name FROM src.adoptions j JOIN src.users u ON u.id = j.user_id "
            "JOIN src.pets p ON p.id = j.pet_id",
        ),
        (
            "LITTERMATE",
            "pet",
            "pet",
            "SELECT p.name, q.name FROM src.pet_companions j JOIN src.pets p ON p.id = j.pet_id "
            "JOIN src.pets q ON q.id = j.companion_pet_id "
            "WHERE upper(j.relation_type) = 'LITTERMATE'",
        ),
    ):
        stated = built.con.execute(sql).fetchall()
        assert stated, type_name
        assert sorted(_named(built, type_name, a, b)) == sorted(stated), type_name


# -- who reads them ------------------------------------------------------------------------------


async def test_a_role_that_cannot_read_the_junction_table_sees_none_of_its_edges(built, demo):
    from provisa.api._entity_edges import readable
    from provisa.entities.governance import edge_inputs, with_link_rules

    unread = {"nurse": "inquiries", "clerk": "pet_visits"}
    async with demo.acquire() as conn:
        names = {
            r.id: r.table_name
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.id, registered_tables.c.table_name)
                )
            ).fetchall()
        }
    tables = [
        {
            "id": r["table_id"],
            "domain_id": r["domain_id"],
            "columns": [
                {
                    "column_name": c,
                    "visible_to": [role for role, t in unread.items() if t != r["table_name"]],
                }
                for c in r["stated_columns"]
            ],
        }
        for r in built.rows
    ]
    ids = {d: 9000 + i for i, d in enumerate(sorted({r["domain_id"] for r in built.rows}))}
    rules = with_link_rules(
        [],
        {t["id"]: t for t in tables}.values(),
        edge_inputs(built.rows, ids, {}),
        [{"id": role, "domain_access": ["*"]} for role in unread],
    )
    for role, hidden, shown in (
        ("nurse", ("ASKED_ABOUT", "party", "pet"), ("TREATED_BY", "pet", "party")),
        ("clerk", ("TREATED_BY", "pet", "party"), ("ASKED_ABOUT", "party", "pet")),
    ):
        # Each domain's edge table read under its own rule for the role.
        held = {
            r["table_id"]: r["filter_expr"].sql("duckdb") for r in rules if r["role_id"] == role
        }
        read = " UNION ALL ".join(
            f"SELECT * FROM {t} WHERE {held.get(ids[d], 'TRUE')}"
            for d, t in built.by_domain.items()
        )
        assert _named(built, *hidden, f"({read})") == []
        assert sorted(_named(built, *shown, f"({read})")) == sorted(_named(built, *shown))
        # And the map draws it no such line.
        reader = SimpleNamespace(column=lambda t, c, role=role: names[t] != unread[role])
        drawn = {r["edge_type"] for r in readable(reader, built.rows)}  # type: ignore[arg-type]
        assert shown[0] in drawn and hidden[0] not in drawn


# -- Cypher --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cypher", "pair"),
    [
        (
            "MATCH (p:Entities:Pet)-[:TREATED_BY]->(v:Entities:Party) "
            "RETURN p.displayName AS a, v.displayName AS b",
            ("TREATED_BY", "pet", "party"),
        ),
        (
            "MATCH (c:Entities:Party)-[:ASKED_ABOUT]->(p:Entities:Pet) "
            "RETURN c.displayName AS a, p.displayName AS b",
            ("ASKED_ABOUT", "party", "pet"),
        ),
        (
            "MATCH (p:Entities:Pet)-[:LITTERMATE]->(q:Entities:Pet) "
            "RETURN p.displayName AS a, q.displayName AS b",
            ("LITTERMATE", "pet", "pet"),
        ),
    ],
    ids=lambda v: v[0] if isinstance(v, tuple) else "",
)
async def test_cypher_walks_the_demos_entity_edges(built, demo, cypher, pair):
    """Compiled against the demo's served schema and answered from the built edges."""
    from provisa.cypher.parser import parse_cypher
    from provisa.entities.groundings import table_keys
    from provisa.gql.translator import cypher_to_sql
    from tests.unit.test_named_demo_tour import _surface

    config = json.loads(json.dumps(read_config_with_includes(_DEMO), default=str))
    async with demo.acquire() as conn:
        ids = {
            r.table_name: r.id
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.id, registered_tables.c.table_name)
                )
            ).fetchall()
        }
        keys = await table_keys(conn, sorted(ids.values()))
    # The key the model store infers for a table that declares none locates its rows.
    for t in config["tables"]:
        for c in t["columns"]:
            c["is_primary_key"] = c["name"] in keys.get(ids.get(t["table"]), ())
    _, _, label_map = _surface(config)
    sql = cypher_to_sql(parse_cypher(cypher, label_map), label_map, {})[0]
    for t in list(sql.find_all(exp.Table)):  # each entity view, by its stored table
        stored = built.store.table(t.db, t.name)
        stored.set("alias", t.args.get("alias"))
        t.replace(stored)
    walked = built.con.execute(sql.sql("duckdb")).fetchall()
    assert walked and sorted(walked) == sorted(_named(built, *pair))
