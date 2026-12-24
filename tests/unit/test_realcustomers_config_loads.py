# Copyright (c) 2026 Kenneth Stott
# Canary: 4eae8b8c-68f8-46e7-a370-b72006e7a39d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's config (REQ-2281, REQ-2141) loaded as a deployment loads it, into a
control plane of the test's own: its entity blocks are declared without refusal. A term is either a
Class, grounding tables, or a Property, owning column refs (REQ-2141), so each grounding of the
customer entity lands on the customer term, on a Property term of the customer's table or of a
reference table related to it, or on a reference table's own Class. None is a kind of customer:
the entity owns them (REQ-2281, amended 2026-12-04) and its sources span them all."""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

import contextlib
import re
from pathlib import Path

import duckdb
import pytest
import yaml
from sqlalchemy import insert
from sqlglot import exp

from provisa.core import secrets_store
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import sources
from provisa.entities import groundings
from tests.helpers import KEYRING

CONFIG = Path(__file__).resolve().parents[2] / "demo" / "named" / "realcustomers" / "config.yaml"


@pytest.fixture
async def loaded(monkeypatch, control_plane):
    """The demo's config applied to an empty control plane: the customer entity's groundings, as
    (table, column, role, key space)."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    from provisa.core import secrets_providers

    # A deployment of one organisation, as the API layer says at import (provisa.api.app).
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    from provisa.core.demo_bundles import store_namespaces

    for name, value in store_namespaces(CONFIG.parent).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(CONFIG.parent))
    plane = control_plane.org()
    async with plane.acquire() as conn:
        # The virtual views' sentinel source, which the boot seeds and the config's views register
        # against.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
        await apply_config(parse_config_dict(read_config_with_includes(CONFIG)), conn)
        held = await groundings.entity_sources(conn, "customer")
    return {(g["table_name"], g["column_name"], g["role"], g["key_space"]) for g in held}


async def test_the_customer_entity_spans_crm_billing_and_gleif(loaded):
    assert {
        ("customers", "customer_name", "name", None),
        ("customers", "lei", "identifier", "lei"),
        ("accounts", "customer_id", "locator", None),
        ("gleif_entities", "lei", "identifier", "lei"),
        ("gleif_entities", "legal_name", "name", None),
        ("gleif_parents", "child_lei", "identifier", "lei"),
    } <= loaded


def test_no_term_of_the_customers_groundings_is_a_kind_of_customer():
    terms = {t["name"]: t for t in yaml.safe_load(CONFIG.read_text())["glossary_terms"]}
    named = {g["term"] for g in terms["customer"]["entity"]["groundings"] if g.get("term")}
    assert named == {"customer lei", "gleif entity", "gleif parent"}
    for name in named:
        assert not [e for e in terms[name].get("edges", []) if e["rel_type"] == "KIND_OF"], name


def _apply_env(monkeypatch) -> None:
    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    from provisa.core.demo_bundles import store_namespaces

    for name, value in store_namespaces(CONFIG.parent).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(CONFIG.parent))


def _demo_sources() -> duckdb.DuckDBPyConnection:
    """The demo's three databases and GLEIF extract, as tables of schema ``src`` in DuckDB."""
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    con.execute("SET schema = 'src'")
    for f in sorted((CONFIG.parent / "db").glob("[123]0-*.sql")):
        text = "\n".join(
            line for line in f.read_text().splitlines() if not line.startswith(("\\", "--"))
        )
        # A self reference (accounts.parent_account_id) is inserted in one statement, out of order.
        con.execute(re.sub(r"REFERENCES \w+ \(\w+\)", "", text))
    for t in ("gleif_entities", "gleif_parents"):
        csv = CONFIG.parent / "gleif" / f"{t}.csv"
        con.execute(f"CREATE TABLE src.{t} AS SELECT * FROM read_csv('{csv}', all_varchar=true)")
    con.execute("SET schema = 'main'")
    return con


async def test_the_crm_relates_to_the_customer_through_its_name_not_its_lei(
    monkeypatch, control_plane
):
    """REQ-2281 (amended 2026-12-04): crm.customers grounds the customer term by its name and owns
    the LEI sales recorded on two records only, so its table relates to the customer hub through
    customer_name, reaching every record."""
    from provisa.entities import served, store

    _apply_env(monkeypatch)
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
        await apply_config(parse_config_dict(read_config_with_includes(CONFIG)), conn)
        held = await groundings.entity_sources(conn)
        listed = await store.list_entities(conn)
    # REQ-2281 (amended 2026-12-01): each hub and link table a registered view, by its id.
    views = [served.hub_table(e["name"]) for e in listed]
    views += [served.link_table(d) for d in sorted({c["domain_id"] for c in held})]
    ids = {(v.kind, v.key): 1000 + i for i, v in enumerate(views)}
    rels = served.relationships(listed, held, registered=[], naming_rules=[], ids=ids, tables={})
    by_table = {
        r["via_type_value"].split(".")[0]: r["via_type_value"]
        for r in rels
        if r["via_type_column"] == "source_ref"
    }
    assert by_table["customers"] == "customers.customer_name"
    assert by_table["gleif_entities"] == "gleif_entities.lei"


async def test_gleifs_parents_walk_hsbc_bank_usa_up_its_chain(monkeypatch, control_plane):
    """The demo built as a deployment builds it (its entities, then the entity graph), on DuckDB:
    HSBC Bank USA, matched to GLEIF by its LEI, walks CHILD_OF up to HSBC Holdings."""
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_edges, refresh_plan
    from provisa.entities.served import edge_table, hub_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    _apply_env(monkeypatch)
    con = _demo_sources()

    async def table_ref(row: dict) -> exp.Table:
        # REQ-913: the serving engine names a source table as a node (runtime.read_table).
        return exp.table_(row["table_name"], db="src")

    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
        await apply_config(parse_config_dict(read_config_with_includes(CONFIG)), conn)
        plans = await load_plans(conn, table_ref)
        edge_plan = await load_edge_plan(conn, table_ref)
    store = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    book = ScanBook()
    for plan in plans:
        await refresh_plan(
            plan, store, book=book, now="2026-12-05 10:00:00", signals=Signals(), keys=KEYRING
        )
    await refresh_edges(edge_plan, store, book=book, now="2026-12-05 11:00:00", signals=Signals())
    [customer] = [p for p in plans if p.entity.name == "customer"]

    def stored(served) -> str:
        # REQ-913: the store names its table as a node; DuckDB reads it as its text.
        return store.table(served.schema_name, served.table_name).sql("duckdb")

    hub = stored(hub_table("customer"))
    name = dict(con.execute(f"SELECT hub_key, display_name FROM {hub}").fetchall())
    parent = {
        a: b
        for a, t, b in con.execute(
            f"SELECT from_key, type, to_key FROM {stored(edge_table('reference'))}"
        ).fetchall()
        if t == "CHILD_OF"
    }
    [at] = [k for k, v in name.items() if v == "HSBC BANK USA, NATIONAL ASSOCIATION"]
    chain = []
    while at in parent:
        at = parent[at]
        chain.append(name[at])
    assert chain == [
        "HSBC USA INC.",
        "HSBC NORTH AMERICA HOLDINGS INC.",
        "HSBC OVERSEAS HOLDINGS (UK) LIMITED",
        "HSBC HOLDINGS PLC",
    ]


async def _first_start(conn, con: duckdb.DuckDBPyConnection) -> None:
    """The demo's config as a server's first start leaves it (provisa.api.app): applied, then
    each table's keys as its source declares them recorded (startup_seed._resolve_pk_from_sources:
    accounts.customer_id is UNIQUE in db/20-billing.sql, an alternate key), then the seed's
    relationships saved again."""
    from sqlalchemy import select, update

    from provisa.core.repositories import relationship as relationship_repo
    from provisa.core.schema_org import registered_tables, table_columns

    config = parse_config_dict(read_config_with_includes(CONFIG))
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
    await apply_config(config, conn)
    declared = con.execute(
        "SELECT table_name, constraint_type, constraint_column_names FROM duckdb_constraints() "
        "WHERE schema_name = 'src' AND constraint_type IN ('PRIMARY KEY', 'UNIQUE')"
    ).fetchall()
    for table_name, kind, columns in declared:
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == table_name)
            )
        ).scalar_one()
        mark = "is_primary_key" if kind == "PRIMARY KEY" else "is_alternate_key"
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == table_id, table_columns.c.column_name.in_(columns))
            .values({mark: True})
        )
    for rel in config.relationships:
        await relationship_repo.upsert(conn, rel)


async def test_each_crm_record_stays_its_own_customer_after_a_first_start(
    monkeypatch, control_plane
):
    """REQ-2281 (A HIGHER-CONFIDENCE MATCH IS FINAL) after the first start's order: billing's
    customer_id, an alternate key of accounts and the source of IS_CUSTOMER, is a ref to the
    customer class (REQ-2141 amended 2026-12-07), so it still feeds the customer entity; each CRM
    record resolves with its account at rung 1, and Northwind Traders and Northwind Traders Inc.
    stay two customers. The integration test (tests/integration/test_realcustomers_demo.py) asks
    the same of a real server."""
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
    from provisa.entities.served import link_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    _apply_env(monkeypatch)
    con = _demo_sources()

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    async with control_plane.org().acquire() as conn:
        await _first_start(conn, con)
        held = await groundings.entity_sources(conn, "customer")
        plans = await load_plans(conn, table_ref)
    assert ("accounts", "customer_id", "locator") in {
        (g["table_name"], g["column_name"], g["role"]) for g in held
    }
    store = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    book = ScanBook()
    for plan in plans:
        await refresh_plan(
            plan, store, book=book, now="2026-12-05 10:00:00", signals=Signals(), keys=KEYRING
        )

    def links(domain: str, source_ref: str) -> dict[str, str]:
        served = link_table(domain)
        table = store.table(served.schema_name, served.table_name).sql("duckdb")
        return dict(
            con.execute(
                f"SELECT raw_value, hub_key FROM {table} WHERE source_ref = '{source_ref}'"
            ).fetchall()
        )

    by_name = links("crm", "customers.customer_name")
    assert len(set(by_name.values())) == 16
    assert by_name["Northwind Traders"] != by_name["Northwind Traders Inc."]
    assert by_name["Contoso Ltd"] != by_name["Contoso Limited"]
    record = dict(
        con.execute("SELECT customer_id::VARCHAR, customer_name FROM src.customers").fetchall()
    )
    assert links("billing", "accounts.customer_id") == {
        cid: by_name[name] for cid, name in record.items()
    }
