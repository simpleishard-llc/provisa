# Copyright (c) 2026 Kenneth Stott
# Canary: c9423427-497d-4123-9165-d5cd86546fb5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: a schema build on the ClickHouse engine with no materialization store DSN (embedded
chdb, no engine URL) registers the entity tables without asking for a store it never reads.

The startup crash (r516 B3): the startup asked whether each built-in text entity's hub stood
(``_entity_tables._built_ids``; REQ-2281 amended 2026-12-01: each entity view registered gets its
first build, ``entities.views.first_builds``), even with no entity in service, and the native
backend resolved
``engine.materialize_store()`` -- which raises ``MaterializeStoreUnconfigured`` on ClickHouse with no
URL -- only to pick the write face that every engine with a native store takes. The entity tables
on ClickHouse are its own tables (``EngineStore``: engine SQL into its views and replicas
schemas), so the engine's own catalog (``system.tables``) answers. Proven on the embedded engine, in this process."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import hub_table
from provisa.entities.text.builtin import TYPES
from provisa.federation.clickhouse_quoting import ch_ident
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.engine import MaterializeStoreUnconfigured, build_clickhouse_engine
from provisa.federation.runtime import EngineRuntime
from provisa.mv.registry import MVRegistry
from tests.bound_statements import ch_authored  # noqa: E402
from tests.helpers import KEYRING


@pytest.fixture(scope="module")
def chdb_runtime():
    rt = ClickHouseFederationRuntime.embedded()
    yield rt
    rt.close()


@pytest.fixture
def no_store(monkeypatch):
    """No store anywhere: no engine URL (so embedded chdb), no configured store, no org store."""
    monkeypatch.setattr("provisa.federation.engine.configured_engine_url", lambda: None)
    monkeypatch.setattr("provisa.federation.engine.configured_materialize_url", lambda: None)
    monkeypatch.setattr("provisa.storage.byo.org_store_dsn", lambda org_id: None)


@pytest.fixture
def clickhouse(chdb_runtime, no_store, monkeypatch):
    """The ClickHouse engine, its runtime the embedded chdb, bound to an app state."""
    engine = build_clickhouse_engine()
    monkeypatch.setattr(engine.backend, "_runtime_for", lambda state: chdb_runtime)
    monkeypatch.setattr(engine.backend, "_store_runtime", lambda: chdb_runtime)
    # The org serves no view: an engine read answers each view it names first (REQ-135).
    state = SimpleNamespace(view_sql_map={}, active_org_id="acme")
    state.federation_engine = EngineRuntime(engine, state)
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    return state


@pytest.fixture
def model(monkeypatch):
    """The org's model, as the entity reads see it: no entities, groundings, scanned text columns
    or stated relationships; ``names`` holds each built-in entity's approved names."""
    names: dict[str, list[tuple[str, str]]] = {}

    async def _none(conn, *args):
        return []

    async def _approved(conn, entity):
        return names.get(entity, [])

    monkeypatch.setattr("provisa.entities.store.list_entities", _none)
    monkeypatch.setattr("provisa.entities.groundings.entity_sources", _none)
    monkeypatch.setattr("provisa.entities.text.scope.load_targets", _none)
    monkeypatch.setattr("provisa.entities.edge_derivation.stating_relationships", _none)
    monkeypatch.setattr("provisa.entities.plans.approved_values", _approved)
    return names


def _first_builds(state) -> list[str]:
    from provisa.entities.views import first_builds

    return asyncio.run(first_builds(state))


def _stands(state, view) -> bool:
    from provisa.entities.views import entity_store

    return asyncio.run(entity_store(state, "test").exists(view))


def test_the_engine_has_no_store_dsn(clickhouse):
    with pytest.raises(MaterializeStoreUnconfigured):
        clickhouse.federation_engine.engine.materialize_store()


def test_with_no_entity_in_service_startup_asks_no_store(clickhouse, model, monkeypatch):
    def _no_store(state, reason):
        raise AssertionError(f"the store was asked for ({reason}) with no entity in service")

    monkeypatch.setattr("provisa.entities.views.entity_store", _no_store)
    clickhouse.mv_registry = MVRegistry()
    assert _first_builds(clickhouse) == []


def test_a_landed_table_is_answered_from_the_engines_own_tables(clickhouse, chdb_runtime):
    runtime = clickhouse.federation_engine
    db = "r516_b3_landed"
    chdb_runtime.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(db)}"))
    assert asyncio.run(runtime.landed_table_exists(schema=db, table="t")) is False
    chdb_runtime.run_sync(ch_authored(f"CREATE DATABASE {ch_ident(db)}"))
    chdb_runtime.run_sync(
        ch_authored(f"CREATE TABLE {ch_ident(db, 't')} (k Int64) ENGINE = Memory")
    )
    try:
        assert asyncio.run(runtime.landed_table_exists(schema=db, table="t")) is True
    finally:
        chdb_runtime.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(db)}"))


def test_a_built_in_entitys_hub_is_found_built_in_clickhouse(clickhouse, chdb_runtime, model):
    builtin = TYPES[0]
    model[builtin.entity] = [("acme", "Acme")]
    hub = hub_table(builtin.entity)
    assert _stands(clickhouse, hub) is False

    # Stored where its materialized view's build targets it: the derived source's replica
    # address of its registration, the engine's own tables (views.stored_target).
    address = clickhouse.federation_engine.replica_address(
        source_id=DERIVED_SOURCE_ID, schema_name=hub.schema_name, table_name=hub.table_name
    )
    chdb_runtime.run_sync(ch_authored(f"CREATE DATABASE IF NOT EXISTS {ch_ident(address.schema)}"))
    chdb_runtime.run_sync(
        ch_authored(
            f"CREATE TABLE {ch_ident(address.schema, address.table)} (hub_key String) ENGINE = Memory"
        )
    )
    try:
        assert _stands(clickhouse, hub) is True
    finally:
        chdb_runtime.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(address.schema)}"))


def test_an_entity_refresh_on_clickhouse_builds_its_hub(clickhouse, chdb_runtime):
    """Creating an entity on ClickHouse writes into the engine's own tables (no store DSN asked)
    and its build runs its first pass: the name weights divide by the logarithm of a double
    (GitHub #381), and each statement names the qualified columns it selects, so a stage table's
    columns are the names the next statement reads. Its second pass's veto pins are an ordered
    STRING_AGG (GitHub #384), and the hub and the links are served."""
    from provisa.entities.build import Grounding
    from provisa.entities.model import Entity
    from provisa.entities.plans import EntityPlan, GroundedColumn
    from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
    from provisa.entities.served import link_table

    db = "r516_b3_src"
    chdb_runtime.run_sync(ch_authored(f"CREATE DATABASE IF NOT EXISTS {ch_ident(db)}"))
    chdb_runtime.run_sync(
        ch_authored(
            f"CREATE TABLE IF NOT EXISTS {ch_ident(db, 'customers')} (id Int32, email String) "
            "ENGINE = Memory"
        )
    )
    chdb_runtime.run_sync(
        ch_authored(f"INSERT INTO {ch_ident(db, 'customers')} VALUES (1, 'Bob@X.com')")
    )
    grounded = GroundedColumn(
        7,
        "pg",
        "public",
        # REQ-2281 (amended 2026-12-02): the table's key locates the entity's rows.
        Grounding(
            "crm",
            "customers",
            exp.table_("customers", db=db, quoted=True),
            "email",
            "identifier",
            "email_address",
            key_columns=("id",),
        ),
    )
    plan = EntityPlan(3, Entity(name="party"), [grounded], [])
    store = EngineStore(clickhouse.federation_engine, catalog=None, reason="test")
    book = ScanBook()

    async def _no_signal(domain_id, tagged):
        return None

    try:
        asyncio.run(
            refresh_plan(
                plan,
                store,
                book=book,
                now="2026-12-02 10:00:00",
                signals=_no_signal,
                keys=KEYRING,
            )
        )
        status = book.status("party")
        assert (status.state, status.error) == ("built", None)

        def rows(columns: str, table) -> list[tuple]:
            stored = store.node(table).sql("clickhouse")
            return chdb_runtime._backend.query(f"SELECT {columns} FROM {stored}")[0]

        ((hub_key, reason),) = rows("hub_key, display_reason", hub_table("party"))
        assert reason == "no_name"
        assert rows("entity, raw_value, hub_key", link_table("crm")) == [
            ("party", "Bob@X.com", hub_key)
        ]
    finally:
        chdb_runtime.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(db)}"))
        address = clickhouse.federation_engine.replica_address(
            source_id=DERIVED_SOURCE_ID, schema_name="x", table_name="x"
        )
        chdb_runtime.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(address.schema)}"))
