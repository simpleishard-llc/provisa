# Copyright (c) 2026 Kenneth Stott
# Canary: 8f4d2a19-6c73-4b0e-91af-3d5e2c7b8a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1584, REQ-1585: the glossary and the tag graph as queryable meta-domain views.

Real PG, real catalog registration, the real view DDL the startup seed installs. The
questions the views exist to answer are asked in SQL: does the recursive `grounding` agree
with the Python admission rule it restates, does the synthesized column_key resolve a term
to its column, is a retired term returned with its flag rather than withheld, and does a
term reach the governance tags on the columns it binds.
"""

# Requirements: REQ-1584, REQ-1585

from pathlib import Path

import pytest
import pytest_asyncio

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.api.startup_seed import _adapt_view_ddl
from provisa.core import domain_policy
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.repositories import glossary as glossary_repo
from tests.helpers import ALL_DATA_CAPABILITIES

pytestmark = [pytest.mark.integration]

SCHEMA_SQL = (Path(__file__).parent.parent.parent / "provisa" / "core" / "schema.sql").read_text()

# The views under test plus the two they join to.
_VIEWS = (
    "table_columns",
    "tag_objects",
    "tag_assignments",
    # First of the glossary views: the others read each term's domains from it (REQ-1593).
    "_domains",
    "_terms",
    "_term_refs",
    "_term_edges",
    "_experts",
)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def _init_schema(tenant_db):
    async with tenant_db.acquire() as conn:
        await conn.execute(SCHEMA_SQL)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def _admin_db():
    """Binds ``state.admin_db`` for the module (mirrors `conftest.py`'s `graphql_client` fixture).

    `_upsert_sources` (REQ-1730) unconditionally binds the request org for the duration of its
    loop so a control-plane-only source's `${secret:...}` password can resolve — and that bind
    reads the org's vault out of `admin_db` even when, as here, no source in `_config` actually
    uses one. Without a real platform Database standing behind it, `_request_org_for_secrets`
    (`provisa/api/app.py`) asserts `state.admin_db is not None` before `apply_config` ever gets to
    `_setup`'s own sources.
    """
    import os

    import provisa.api.app as app_mod
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.schema_admin import init_registry_schema

    engine = create_engine_from_url(os.environ["PLATFORM_DATABASE_URL"], pool_size=2)
    db = Database(engine, name="platform")
    await init_registry_schema(db, "root")
    app_mod.state.admin_db = db
    try:
        yield db
    finally:
        app_mod.state.admin_db = None
        await db.close()


@pytest_asyncio.fixture(autouse=True)
async def _clean(tenant_db, _init_schema, _admin_db):
    domain_policy.reset()
    async with tenant_db.acquire() as conn:
        await conn.execute(
            """
            TRUNCATE tag_assignments, glossary_term_experts, glossary_term_edges,
                     glossary_term_refs, glossary_terms, rls_rules, relationships,
                     relationship_candidates, table_columns, registered_tables,
                     naming_rules, roles, domains, sources CASCADE
            """
        )
    yield
    domain_policy.reset()


def _config(tables: dict) -> dict:
    return {
        "sources": [
            {
                "id": "pg1",
                "type": "postgresql",
                "host": "localhost",
                "port": 5432,
                "database": "d",
                "username": "u",
                "password": "p",
            }
        ],
        "domains": [{"id": "sales", "description": "Sales"}],
        "tables": [
            {
                "source_id": "pg1",
                "domain_id": "sales",
                "schema": "public",
                "table": name,
                "columns": [
                    {"name": c, "data_type": "text", "visible_to": ["admin"]} for c in columns
                ],
            }
            for name, columns in tables.items()
        ],
        "roles": [
            {
                "id": "admin",
                "description": "Test role.",
                "capabilities": ALL_DATA_CAPABILITIES,
                "domain_access": ["*"],
            }
        ],
    }


async def _setup(conn, tables: dict) -> None:
    await apply_config(parse_config_dict(_config(tables)), conn)
    for tbl in _VIEWS:
        await conn.execute(_adapt_view_ddl({**_META_TABLE_VIEWS, **ONTOLOGY_TABLE_VIEWS}[tbl]))


async def _terms(conn) -> dict[str, dict]:
    return {t["name"]: t for t in await glossary_repo.list_terms(conn)}


@pytest.mark.asyncio(loop_scope="session")
async def test_grounding_agrees_with_the_python_rule(tenant_db):
    """The recursive CTEs restate term_grounding (REQ-1387); they must not approximate it."""
    async with tenant_db.acquire() as conn:
        await _setup(conn, {"orders": ["cust_id", "order_dt"]})
        terms = await _terms(conn)
        # the abstract term reaches data through the rooted one; a second one only through it.
        # A KIND_OF edge runs from the narrower term to the broader one, and grounding looks down
        # from broader to narrower (REQ-1387, DOWN IS FROM BROADER TO NARROWER).
        await glossary_repo.set_definition(conn, terms["customer"]["id"], "A buying party.")
        abstract = await glossary_repo.create_abstract_term(conn, "party", domains=set())
        await glossary_repo.set_definition(conn, abstract, "Anyone we transact with.")
        await glossary_repo.add_edge(conn, terms["customer"]["id"], abstract, "KIND_OF")
        top = await glossary_repo.create_abstract_term(
            conn, "counterparty", definition="The other side.", domains=set()
        )
        await glossary_repo.approve_term(conn, top, by=None)
        await glossary_repo.add_edge(conn, abstract, top, "KIND_OF")
        # grounded in nothing
        floating = await glossary_repo.create_abstract_term(conn, "ambition", domains=set())
        await glossary_repo.set_definition(conn, floating, "Wired to no column.")

        expected = await glossary_repo.grounding(conn)
        rows = await conn.fetch("SELECT id, name, grounding FROM _terms_ontology")

    assert {r["id"]: r["grounding"] for r in rows} == expected
    by_name = {r["name"]: r for r in rows}
    assert by_name["customer"]["grounding"] == "grounded"
    assert by_name["party"]["grounding"] == "grounded"  # nothing strictly between
    assert by_name["counterparty"]["grounding"] == "grounded_pending"  # draft party between
    assert by_name["ambition"]["grounding"] == "not_grounded"


@pytest.mark.asyncio(loop_scope="session")
async def test_column_key_resolves_a_ref_to_its_column_and_address(tenant_db):
    async with tenant_db.acquire() as conn:
        await _setup(conn, {"orders": ["cust_id"]})
        rows = await conn.fetch(
            """
            SELECT t.name AS term, r.table_name, r.schema_name, r.source_id, r.domain_id,
                   c.column_name, c.data_type
            FROM _term_refs_ontology r
            JOIN _terms_ontology t ON t.id = r.term_id
            JOIN table_columns_meta c ON c.column_key = r.column_key
            """
        )
    assert len(rows) == 1
    row = rows[0]
    assert row["term"] == "customer"
    assert (row["source_id"], row["schema_name"], row["table_name"]) == ("pg1", "public", "orders")
    assert row["column_name"] == "cust_id"
    assert row["data_type"] == "text"


@pytest.mark.asyncio(loop_scope="session")
async def test_retired_and_export_excluded_terms_are_flagged_not_withheld(tenant_db):
    async with tenant_db.acquire() as conn:
        await _setup(conn, {"orders": ["cust_id", "order_dt"]})
        terms = await _terms(conn)
        # the customer column needs a successor to go to when its term retires
        client = await glossary_repo.create_abstract_term(conn, "client", domains=set())
        await glossary_repo.retire_term(
            conn, terms["customer"]["id"], reason="Renamed.", successor=client, by=None
        )
        await glossary_repo.set_export_excluded(conn, terms["order date"]["id"], True)
        rows = {
            r["name"]: r
            for r in await conn.fetch(
                "SELECT name, retired, export_excluded, grounding FROM _terms_ontology"
            )
        }
    assert set(rows) == {"customer", "order date", "client"}
    assert rows["customer"]["retired"] is True
    assert rows["client"]["retired"] is False
    assert rows["customer"]["grounding"] == "not_grounded"  # out of service
    assert rows["order date"]["export_excluded"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_edges_and_experts_carry_their_endpoint_names(tenant_db):
    async with tenant_db.acquire() as conn:
        await _setup(conn, {"orders": ["cust_id"]})
        terms = await _terms(conn)
        abstract = await glossary_repo.create_abstract_term(conn, "party", domains=set())
        await glossary_repo.add_edge(conn, abstract, terms["customer"]["id"], "KIND_OF")
        await glossary_repo.add_expert(conn, abstract, "dana", kind="author")
        edges = await conn.fetch("SELECT from_term, to_term, rel_type FROM _term_edges_ontology")
        experts = await conn.fetch("SELECT term_name, user_id, kind FROM _experts_ontology")
    assert [(e["from_term"], e["to_term"], e["rel_type"]) for e in edges] == [
        ("party", "customer", "KIND_OF")
    ]
    assert [(x["term_name"], x["user_id"], x["kind"]) for x in experts] == [
        ("party", "dana", "author")
    ]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_term_reaches_the_tags_on_the_columns_it_binds(tenant_db):
    """REQ-1585: term -> ref -> tag_assignments in one traversal, on the shared column_key."""
    async with tenant_db.acquire() as conn:
        await _setup(conn, {"orders": ["cust_id", "order_dt"]})
        table_id = (
            await conn.fetch("SELECT id FROM registered_tables WHERE table_name = 'orders'")
        )[0]["id"]
        # object_key is passed as a parameter, not built in SQL: a ':' inside a literal
        # would be read as a bind marker by the driver.
        await conn.execute(
            """
            INSERT INTO tag_assignments
                (tag_id, base_tag_id, object_type, source_id, table_id, column_name,
                 object_key, reason)
            VALUES
                ('pii', 'pii', 'column', 'pg1', $1, 'cust_id', $2, 'identity'),
                ('deprecated', 'deprecated', 'table', 'pg1', $1, NULL, $3, 'migrating')
            """,
            table_id,
            f"column:{table_id}:cust_id",
            f"table:{table_id}",
        )
        rows = await conn.fetch(
            """
            SELECT t.name AS term, a.tag_id, a.column_name
            FROM _terms_ontology t
            JOIN _term_refs_ontology r ON r.term_id = t.id
            JOIN tag_assignments_meta a ON a.column_key = r.column_key
            ORDER BY t.name, a.tag_id
            """
        )
        # The table-level assignment is registered, and its column_key is null.
        all_tags = await conn.fetch(
            "SELECT tag_id, column_key FROM tag_assignments_meta ORDER BY tag_id"
        )

    assert [(r["term"], r["tag_id"], r["column_name"]) for r in rows] == [
        ("customer", "pii", "cust_id")
    ]
    assert [(a["tag_id"], a["column_key"] is None) for a in all_tags] == [
        ("deprecated", True),
        ("pii", False),
    ]
