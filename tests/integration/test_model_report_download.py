# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0d92a4-8e51-4c37-a9f2-3d84c1e70b56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1592: ``GET /admin/report.xlsx`` end to end, on a real registration plane.

Real PG, the real config loader, the real live-config assembly and the real glossary derivation:
the workbook is asserted to carry what the DB actually holds, because the point of sourcing the
sheets from the metadata-export projection is that a reviewer sees what the platform serves rather
than what a YAML file said at boot.

The two rules under test are the ones a unit test cannot reach: a sheet the caller holds no right
to read is OMITTED rather than the download being refused, and the ``domains`` parameter narrows
the workbook the way it narrows the surfaces the sheets mirror.
"""

# Requirements: REQ-1592

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import openpyxl
import pytest
import pytest_asyncio
from fastapi import Request

from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.api.admin import report_router
from provisa.api.startup_seed import _seed_view
from provisa.api.metadata_export import workbook as wb
from provisa.core import domain_policy, pgvector
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.security.inheritance import with_own_domains

pytestmark = [pytest.mark.integration]

SCHEMA_SQL = (Path(__file__).parent.parent.parent / "provisa" / "core" / "schema.sql").read_text()

ORG_ID = "acme"

# Every role below holds full domain reach except where the test is about domains; what varies is
# the RIGHTS, because omission-instead-of-refusal is the rule under test.
_ALL_RIGHTS = [
    "source_registration",
    "table_registration",
    "create_relationship",
    "create_view",
    "glossary_read",
    "data_product_read",
    "dq_read",
]
_ROLES = {
    "steward": {"capabilities": _ALL_RIGHTS, "domain_access": ["*"]},
    # Holds the Tables surface and nothing else: four sheets must simply not be in the file.
    "table_only": {"capabilities": ["table_registration"], "domain_access": ["*"]},
    "sales_only": {"capabilities": _ALL_RIGHTS, "domain_access": ["sales"]},
}


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def _init_schema(tenant_db):
    async with tenant_db.acquire() as conn:
        # REQ-2185: schema.sql declares the library's pgvector columns; a node creates the
        # extension before it lays an org's schema out (core.db), as it is here.
        await pgvector.require(conn)
        await conn.execute(SCHEMA_SQL)


@pytest_asyncio.fixture(autouse=True)
async def _clean(tenant_db, _init_schema):
    domain_policy.reset()
    async with tenant_db.acquire() as conn:
        await conn.execute(
            """
            TRUNCATE glossary_term_domains, glossary_term_experts, glossary_term_edges,
                     glossary_term_refs, glossary_terms, rls_rules, relationships,
                     relationship_candidates, metrics, table_columns, registered_tables,
                     naming_rules, roles, domains, sources CASCADE
            """
        )
    yield
    domain_policy.reset()


# Every role the test acts as reads the model's columns: a grant names its roles (REQ-2153).
_READERS = list(_ROLES)


def _config() -> dict:
    """Two domains, a base table in each, a view and a materialized view, and one metric.

    ``staging`` is the control: registered, but not a Data Product. The report covers it anyway
    and prints the flag as a column, because the report is a steward's review of the whole model
    rather than a catalog publish.
    """
    src = {
        "id": "pg1",
        "type": "postgresql",
        "host": "localhost",
        "port": 5432,
        "database": "d",
        "username": "u",
        "password": "p",
    }
    return {
        "sources": [src],
        "domains": [{"id": "sales"}, {"id": "petstore"}],
        # REQ-1634: each product lists its members.
        "data_products": [
            {
                "id": "prod-sales",
                "domain_id": "sales",
                "name": "Sales",
                "tables": ["orders", "order_totals"],
            },
            {
                "id": "prod-petstore",
                "domain_id": "petstore",
                "name": "Pets",
                "tables": ["pets", "pet_rollup"],
            },
        ],
        "tables": [
            {
                "source_id": "pg1",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": _READERS},
                    {"name": "amount", "data_type": "numeric", "visible_to": _READERS},
                ],
            },
            {
                "source_id": "pg1",
                "domain_id": "petstore",
                "schema": "public",
                "table": "pets",
                "columns": [{"name": "order_id", "data_type": "integer", "visible_to": _READERS}],
            },
            {
                "source_id": "pg1",
                "domain_id": "sales",
                "schema": "public",
                "table": "staging",
                "columns": [{"name": "id", "data_type": "integer", "visible_to": _READERS}],
            },
            {
                "source_id": "pg1",
                "domain_id": "sales",
                "schema": "public",
                "table": "order_totals",
                "view_sql": "SELECT id FROM orders",
                "columns": [{"name": "id", "data_type": "integer", "visible_to": _READERS}],
            },
            {
                "source_id": "pg1",
                "domain_id": "petstore",
                "schema": "public",
                "table": "pet_rollup",
                "view_sql": "SELECT order_id FROM pets",
                "materialize": True,
                "mv_refresh_interval": 900,
                # REQ-1907: a table that lands on a TTL signal names its refresh clock.
                "cache_ttl": 900,
                "columns": [{"name": "order_id", "data_type": "integer", "visible_to": _READERS}],
            },
        ],
        "metrics": [
            # A metric is read by the roles it names (REQ-2153), as a column is.
            {"name": "revenue", "expression": "SUM(orders.amount)", "visible_to": _READERS},
            {"name": "held", "expression": "SUM(staging.id)", "visible_to": _READERS},
        ],
        "roles": [
            {
                "id": rid,
                "description": "Test role.",
                "capabilities": spec["capabilities"],
                "domain_access": spec["domain_access"],
            }
            for rid, spec in _ROLES.items()
        ],
    }


def _request(role_id: str) -> Request:
    """A caller holding exactly one role, carrying the two attributes the endpoint reads."""
    identity = SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    return cast(
        Request,
        # The acting role, as the auth middleware sets it on every request (REQ-2152 reads it).
        SimpleNamespace(
            state=SimpleNamespace(identity=identity, active_org_id=ORG_ID, role=role_id)
        ),
    )


@pytest_asyncio.fixture
async def served(
    tenant_db, monkeypatch, platform_admin_db
):  # apply_config binds the org vault (REQ-1730)
    """The registration plane the report reads, wired to the app state the endpoint resolves."""
    from provisa.api import app as app_module
    from provisa.api.admin import config_export

    from provisa.core.models import DataProduct, Domain
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import domain as domain_repo
    from provisa.core.repositories import glossary as glossary_repo

    from provisa.core.env_store import ensure_prod

    raw = _config()
    # Org provisioning gives acme its prod environment (REQ-1487, orgs_router); the report states
    # the stage of the environment it is served from (REQ-2261), so the registry row must exist.
    from provisa.core.schema_admin import orgs

    async with platform_admin_db.acquire() as conn:
        await conn.upsert(
            orgs,
            {"id": ORG_ID, "name": ORG_ID},
            index_elements=["id"],
            update_columns=[],
        )
    await ensure_prod(platform_admin_db, ORG_ID)
    async with tenant_db.acquire() as conn:
        # The DataProduct FK/domain check in table_repo.upsert requires the domain to already
        # exist, but apply_config only creates domains as part of the same run — so the domains
        # and products must be seeded ahead of it, not derived from raw["domains"].
        await domain_repo.upsert(conn, Domain(id="sales"))
        await domain_repo.upsert(conn, Domain(id="petstore"))
        await data_product_repo.upsert(
            conn,
            DataProduct(id="prod-sales", domain_id="sales", name="Sales Product"),
        )
        await data_product_repo.upsert(
            conn,
            DataProduct(id="prod-petstore", domain_id="petstore", name="Petstore Product"),
        )
        await apply_config(parse_config_dict(raw), conn)
        # A derived term publishes only once a steward has defined and approved it (REQ-1387,
        # REQ-2144), so the curation step is part of the fixture: without it the Ontology sheet
        # is empty for a reason that has nothing to do with the report.
        for term in await glossary_repo.list_terms(conn):
            await glossary_repo.set_definition(conn, term["id"], f"The {term['name']}.")
            await glossary_repo.approve_term(conn, term["id"], by=None)
        # Each term's axioms are read from the ontology schema's _axioms view (REQ-2163), which
        # startup seeds beside the glossary tables; no startup runs here.
        for ddl in ONTOLOGY_TABLE_VIEWS.values():
            await _seed_view(conn, ddl)
    # The report is acme's request, served by acme's runtime (REQ-1266), built as
    # ensure_org_runtime builds it: the fixture's one plane holds its tenant data and its model
    # (REQ-1922), and its roles are the ones the requests act as.
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    acme = OrgRuntime(org_id=ORG_ID)
    acme.tenant_db = tenant_db
    acme.model_db = tenant_db
    # A served runtime keeps each role's own domain access beside the flattened one (REQ-2153,
    # app._rebuild_schemas_impl); these domains have no parents, so the tree changes nothing else.
    acme.roles = {
        r["id"]: r for r in with_own_domains({"id": rid, **spec} for rid, spec in _ROLES.items())
    }
    # No schema build runs here: no draft table is compiled aside (catalog_scope reads the list).
    acme.role_build_inputs = {"withdrawn_tables": []}
    registry = OrgRegistry()
    for key in app_module.state.org_registry.all_org_ids():
        rt = app_module.state.org_registry.get(key)
        assert rt is not None
        registry.set(key, rt)
    registry.set(ORG_ID, acme)
    monkeypatch.setattr(app_module.state, "org_registry", registry)
    monkeypatch.setattr(app_module.state, "config", None, raising=False)
    # The file base build_live_config starts from: the DB-backed sections it rebuilds are the ones
    # this test is about, and pointing at the repo's own config file would make the assertions
    # depend on whatever ships there.
    monkeypatch.setattr(config_export, "deployment_file", lambda: dict(raw))
    return raw


async def _book(role: str, domains: "list[str] | None" = None):
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(ORG_ID)  # acme's request, as the org-routing middleware binds it
    try:
        response = await report_router.model_report(_request(role), domains=domains)
    finally:
        reset_current_org(token)
    assert response.media_type == report_router.XLSX_MEDIA_TYPE
    return response, openpyxl.load_workbook(io.BytesIO(response.body))


def _values(sheet, column: int) -> list:
    return [row[column] for row in sheet.iter_rows(min_row=2, values_only=True)]


@pytest.mark.asyncio(loop_scope="session")
async def test_the_download_is_a_workbook_of_the_governed_model(served):
    response, book = await _book("steward")
    assert response.headers["content-disposition"] == (
        f'attachment; filename="provisa-model-{ORG_ID}.xlsx"'
    )
    assert book.sheetnames == [wb.REPORT, *wb.OBJECT_SHEETS]
    names = set(_values(book[wb.TABLES], 1))
    # Everything registered, Data Product or not — the report is a review of the model, and the
    # flag rides along as a filterable column rather than deciding what a reviewer may see.
    assert {"orders", "pets", "staging"} <= names
    flag = wb.HEADERS[wb.TABLES].index("data_product")
    marked = dict(zip(_values(book[wb.TABLES], 1), _values(book[wb.TABLES], flag), strict=True))
    assert marked["staging"] is False
    assert marked["orders"] is True
    assert set(_values(book[wb.METRICS], 1)) == {"revenue", "held"}
    assert _values(book[wb.VIEWS], 1) == ["order_totals"]
    assert _values(book[wb.MATERIALIZED_VIEWS], 1) == ["pet_rollup"]


@pytest.mark.asyncio(loop_scope="session")
async def test_every_sheet_is_reviewable_frozen_filtered_and_id_led(served):
    _, book = await _book("steward")
    for name in wb.OBJECT_SHEETS:
        sheet = book[name]
        assert sheet.freeze_panes == "A2", name
        assert sheet.auto_filter.ref is not None, name
        assert tuple(cell.value for cell in sheet[1]) == wb.HEADERS[name], name
        # A reviewer's comment traces back to the object through this column, so no row may
        # reach the file without one.
        assert all(value for value in _values(sheet, 0)), name


@pytest.mark.asyncio(loop_scope="session")
async def test_a_sheet_the_caller_cannot_read_is_omitted_not_refused(served):
    """NARROWED, NOT REFUSED — the whole download must not 403 over one out-of-reach sheet."""
    _, book = await _book("table_only")
    assert book.sheetnames == [wb.REPORT, wb.TABLES, wb.COLUMNS]
    stated = {row[0]: row[1] for row in book[wb.REPORT].iter_rows(min_row=2, values_only=True)}
    # A partial workbook says on its face what is missing from it.
    for name in (
        wb.SOURCES,
        wb.RELATIONSHIPS,
        wb.VIEWS,
        wb.METRICS,
        wb.ONTOLOGY,
        wb.DATA_PRODUCTS,
        wb.DATA_CONTRACTS,
        wb.DATA_QUALITY,
        wb.DATA_PROFILING,
    ):
        assert name in stated["Sheets omitted"]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_domain_scoped_role_receives_its_domain_rather_than_a_403(served):
    _, book = await _book("sales_only")
    assert set(_values(book[wb.TABLES], 1)) == {"orders", "order_totals", "staging"}
    assert _values(book[wb.MATERIALIZED_VIEWS], 1) == []
    stated = {row[0]: row[1] for row in book[wb.REPORT].iter_rows(min_row=2, values_only=True)}
    assert stated["Domains covered"] == "sales"
    assert stated["Organization"] == ORG_ID


@pytest.mark.asyncio(loop_scope="session")
async def test_the_domains_parameter_narrows_but_never_widens(served):
    _, narrowed = await _book("steward", domains=["petstore"])
    assert set(_values(narrowed[wb.TABLES], 1)) == {"pets", "pet_rollup"}

    # A scoped role naming a domain it does not hold does not acquire it.
    _, widened = await _book("sales_only", domains=["sales", "petstore"])
    assert set(_values(widened[wb.TABLES], 1)) == {"orders", "order_totals", "staging"}


@pytest.mark.asyncio(loop_scope="session")
async def test_narrowing_carries_the_glossary_and_the_source_list_with_it(served):
    """Every sheet follows the tables it addresses — a narrowed workbook leaks no wider shape."""
    _, book = await _book("steward", domains=["petstore"])
    refs = _values(book[wb.ONTOLOGY], wb.HEADERS[wb.ONTOLOGY].index("columns"))
    assert refs, "the derivation produced no terms; the narrowing assertion would be vacuous"
    assert not [ref for ref in refs if "orders" in (ref or "")]
    assert set(_values(book[wb.SOURCES], 1)) == {"pg1"}


@pytest.mark.asyncio(loop_scope="session")
async def test_there_is_no_upload_counterpart(served):
    """ONE WAY ONLY: the report route accepts GET and nothing else."""
    methods = {
        (route.path, method)
        for route in report_router.router.routes
        for method in getattr(route, "methods", set())
    }
    assert methods == {("/admin/report.xlsx", "GET")}
