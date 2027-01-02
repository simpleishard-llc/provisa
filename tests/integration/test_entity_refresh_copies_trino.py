# Copyright (c) 2026 Kenneth Stott
# Canary: 7f0c3a52-6b1e-4d0f-9c41-2a8d5be97c13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An entity fed by a SQLite table is refreshed on Trino over its PostgreSQL store (REQ-2281).
Trino cannot read the file, so the refresh reads the store's copy of the table (REQ-1915): the
orphan sweep (REQ-234) leaves every registered table's copy alone, and a refresh asks for a copy
the store no longer holds, as any other read does. Removed, the entity's own tables are dropped and
the copy stays; its source removed too, the server starts (run 53090296329)."""

# Requirements: REQ-2281, REQ-1915, REQ-234

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio

from tests.conftest import as_deployment_org
from tests.entity_removal_checks import retirement, successor_term, views_reading
from tests.helpers import registered_id
from tests.integration.connector_source_harness import (
    _gql,
    connector_client,  # noqa: F401 — imported for pytest fixture discovery
    create_domain,
    create_source,
    query_semantic,
    rebuild_schemas,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_trino,
    pytest.mark.asyncio(loop_scope="session"),
]

NAMES = ["Biscuit", "Clover"]


async def _sent(client, method: str, path: str, body: dict | None = None):
    answer = await client.request(method, path, json=body)
    assert answer.status_code == 200, f"{method} {path}: {answer.status_code}: {answer.text}"
    return answer.json()


@pytest_asyncio.fixture(loop_scope="session")
async def copied(connector_client, tmp_path, request) -> AsyncIterator[SimpleNamespace]:  # noqa: F811
    """An entity over a registered SQLite table, refreshed once, with the PostgreSQL store read
    and written directly."""
    import provisa.api.app as app_mod
    from provisa.core.database import create_engine_from_url

    # Each test's own, and left standing as every connector test's source is: both tests are of
    # one control plane, where a domain, a source and an entity keep their names.
    source, table = (f"refreshcopies_{kind}_{request.param}" for kind in ("files", "animals"))
    domain = f"refreshcopies_{request.param}"
    key = (source, "main", table)
    path = tmp_path / "animals.sqlite"
    with sqlite3.connect(path) as file:
        file.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, name TEXT)")
        file.executemany(f"INSERT INTO {table} VALUES (?, ?)", list(enumerate(NAMES, 1)))
    client = connector_client
    with as_deployment_org():
        runtime = app_mod.state.federation_engine
        assert runtime.engine.name == "trino"
        address = runtime.replica_address(source_id=key[0], schema_name=key[1], table_name=key[2])
        catalog, views = runtime.engine.backend.materialize_store_target(
            app_mod.state, app_mod.state.org_id
        )
    direct = create_engine_from_url(runtime.engine.materialize_store()).execution_options(
        isolation_level="AUTOCOMMIT"
    )

    def sql(text: str) -> list[tuple]:
        with direct.connect() as conn:
            done = conn.exec_driver_sql(text)
            return [tuple(r) for r in done] if done.returns_rows else []

    def standing(schema: str) -> set[str]:
        return {n for (n,) in sql(f"SELECT tablename FROM pg_tables WHERE schemaname = '{schema}'")}

    await create_source(
        client,
        source_id=source,
        source_type="sqlite",
        host="",
        port=0,
        path=str(path),
        cache_ttl=300,
    )
    await create_domain(client, domain)
    before = {t["id"] for t in await _sent(client, "GET", "/admin/glossary/terms")}
    registered = await _gql(
        client,
        f"""
        mutation {{
            registerTable(input: {{
                sourceId: "{source}", domainId: "{domain}", schemaName: "{key[1]}",
                tableName: "{table}", alias: "{table}", columns: [
                    {{name: "id", visibleTo: ["org_admin"], dataType: "integer",
                      isPrimaryKey: true}},
                    {{name: "name", visibleTo: ["org_admin"], dataType: "varchar"}}
                ]
            }}) {{ success message }}
        }}
        """,
        "registerTable",
    )
    table_id = registered_id(registered["message"])
    await rebuild_schemas(client)

    async def read() -> list[str]:
        """What a reader's own query of the table answers."""
        rows = await query_semantic(client, f'SELECT "name" FROM "{domain}"."{table}"')
        return sorted(r["name"] for r in rows)

    assert await read() == NAMES  # landed by the first read, where nothing had landed it yet
    # The table's own Class is the entity.
    terms = await _sent(client, "GET", "/admin/glossary/terms")
    grounded = []
    for term in terms:
        if term["id"] in before:
            continue
        listed = await _sent(client, "GET", f"/admin/entities/terms/{term['id']}/groundings")
        if {(g["table_name"], g["column_name"]) for g in listed["groundings"]} >= {(table, "name")}:
            grounded.append(term["id"])
    assert grounded, [t["name"] for t in terms if t["id"] not in before]
    made = await _sent(
        client,
        "POST",
        "/admin/entities",
        {
            "term_id": grounded[0],
            "sources": [{"table_id": table_id, "column_name": "name", "role": "name"}],
        },
    )

    async def refresh() -> tuple[str, str | None]:
        """One refresh of the entity, as its steward asks for it: its state, and its error."""
        answer = await client.post(f"/admin/entities/{made['name']}/refresh")
        if answer.status_code != 200:
            return "failed", answer.text
        scan = answer.json()["scan"]
        return scan["state"], scan.get("error")

    try:
        yield SimpleNamespace(
            sql=sql,
            standing=standing,
            read=read,
            refresh=refresh,
            address=address,
            key=key,
            catalog=catalog,
            views=views,
            client=client,
            table_id=table_id,
            term_id=grounded[0],
            entity=made["name"],
            domain=domain,
        )
    finally:
        direct.dispose()


async def _sweep(catalog: str, views: str) -> None:
    """One orphan sweep of the deployment org's store, with no grace period. A view of the views'
    schema is registered with the org's own, so that schema is swept too."""
    import provisa.api.app as app_mod
    from provisa.mv.models import MVDefinition
    from provisa.mv.refresh import reclamation_loop
    from provisa.mv.registry import MVRegistry

    swept = MVRegistry()
    with as_deployment_org():
        registered = list(app_mod.state.mv_registry.all())
        runtime = app_mod.state.federation_engine
        for mv in registered:
            swept.register(dataclasses.replace(mv, orphan_grace_period=0))
        swept.register(
            MVDefinition(
                id="refreshcopies-view",
                source_tables=[],
                target_catalog=catalog,
                target_schema=views,
                target_table="refreshcopies_view",
                orphan_grace_period=0,
            )
        )
        passes = iter([True])

        def once() -> bool:
            if next(passes, None) is None:
                raise asyncio.CancelledError
            return True

        with pytest.raises(asyncio.CancelledError):
            await reclamation_loop(lambda: [(runtime, swept)], check_interval=0, should_run=once)


@pytest.mark.parametrize("copied", ["swept"], indirect=True)
async def test_a_refresh_after_the_sweep_finds_the_copies_it_reads(copied):
    copied.sql(f'CREATE SCHEMA IF NOT EXISTS "{copied.views}"')
    copied.sql(f'CREATE TABLE IF NOT EXISTS "{copied.views}".refreshcopies_orphan (id INTEGER)')
    assert await copied.refresh() == ("built", None)
    kept = copied.standing(copied.address.schema)
    assert copied.address.table in kept

    await _sweep(copied.catalog, copied.views)

    assert kept - copied.standing(copied.address.schema) == set()
    assert "refreshcopies_orphan" not in copied.standing(copied.views)
    assert await copied.read() == NAMES
    assert await copied.refresh() == ("built", None)


@pytest.mark.parametrize("copied", ["gone"], indirect=True)
async def test_a_refresh_asks_for_a_copy_the_store_no_longer_holds(copied, monkeypatch):
    import provisa.api.app as app_mod
    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str
    from provisa.entities import views
    from provisa.federation import replica_converge, replica_state
    from provisa.federation.replica_locks import BuildLocks

    assert await copied.refresh() == ("built", None)
    # Retired and dropped, as a table no longer declared is.
    monkeypatch.setattr(replica_converge, "drop_grace_seconds", lambda: -60.0)
    platform = load_control_plane(config_path_str()).resolved_platform_url()
    with as_deployment_org():
        async with app_mod.state.tenant_db.acquire() as conn:
            assert await replica_state.retire(conn, copied.key, now=datetime.now(UTC))
        # By this drop, or by the one of the app's own build pass.
        for _ in range(60):
            await replica_converge.drop_retired(
                app_mod.state, BuildLocks(platform), app_mod.state.org_id
            )
            if copied.address.table not in copied.standing(copied.address.schema):
                break
            await asyncio.sleep(0.5)
    assert copied.address.table not in copied.standing(copied.address.schema)

    # A build that does not ask for the copy fails on it, and nothing else brings it back.
    async def asks_for_none(_state, _signalled) -> None:
        return None

    with monkeypatch.context() as unasked:
        unasked.setattr(views, "_have_copies", asks_for_none)
        state, error = await copied.refresh()
        assert state == "failed", error
    assert copied.address.table not in copied.standing(copied.address.schema)

    assert await copied.refresh() == ("built", None)
    assert copied.address.table in copied.standing(copied.address.schema)
    assert await copied.read() == NAMES


def _entity_tables(copied) -> set[str]:
    """The stored names of everything a build of the entity and of its domain's links may leave."""
    import provisa.api.app as app_mod
    from provisa.entities import removal, served, views

    with as_deployment_org():
        store = views.entity_store(app_mod.state, "test")
        return {
            store.node(table).name
            for stored in (
                removal.Stored(served.HUB, copied.entity),
                removal.Stored(served.LINKS, copied.domain),
            )
            for table in stored.tables()
        }


@pytest.mark.parametrize("copied", ["removed"], indirect=True)
async def test_a_removed_entitys_tables_go_and_its_sources_copy_stays(copied, monkeypatch, caplog):
    import provisa.api.app as app_mod
    from provisa.entities import removal
    from provisa.entities.removal import RemovedTables
    from provisa.federation import replica_converge

    assert await copied.refresh() == ("built", None)
    own = _entity_tables(copied)
    before = copied.standing(copied.address.schema)
    assert len(own & before) >= 5  # the hub, its values and keys, the links, the observations
    monkeypatch.setattr(replica_converge, "drop_grace_seconds", lambda: -1.0)

    await RemovedTables(app_mod.state).sweep()
    assert own & copied.standing(copied.address.schema) == own & before

    successor = await _sent(
        copied.client,
        "POST",
        "/admin/glossary/terms",
        successor_term(copied.entity, copied.domain),
    )
    await _sent(
        copied.client,
        "POST",
        f"/admin/glossary/terms/{copied.term_id}/retire",
        retirement(successor["id"]),
    )
    await rebuild_schemas(copied.client)
    await RemovedTables(app_mod.state).sweep()
    # A sweep that fails logs why and leaves the tables for the next one.
    failed = [r for r in caplog.records if r.name == removal.__name__ and r.levelname == "ERROR"]
    assert not failed, [(r.getMessage(), r.exc_info) for r in failed]
    left = copied.standing(copied.address.schema)
    assert own & left == set()
    assert copied.address.table in left
    assert await copied.read() == NAMES


@pytest.mark.parametrize("copied", ["start"], indirect=True)
async def test_a_server_starts_after_an_entitys_only_source_is_removed(copied):
    import provisa.api.app as app_mod
    from provisa.core import model_change
    from provisa.entities import served, views
    from provisa.mv.view_inputs import table_refs

    assert await copied.refresh() == ("built", None)
    for mutation, argument in (
        ("deleteTable", f"id: {copied.table_id}"),
        ("deleteSource", f'id: "{copied.key[0]}"'),
    ):
        done = await _gql(
            copied.client, f"mutation {{ {mutation}({argument}) {{ success message }} }}", mutation
        )
        assert done["success"], done["message"]
    with as_deployment_org():
        # A start's own load: the store read, the schemas built, the views checked.
        async with model_change.scope("boot"):
            await app_mod._load_and_build(apply=False)
        async with app_mod.state.model_db.acquire() as conn:
            held = await views.registered(conn)
    assert views_reading(held, copied.key[2]) == []
    # The entity is in service still, with no source: its hub stands, and reads nothing.
    hub = served.hub_table(copied.entity).table_name
    assert {hub, served.values_table(copied.entity).table_name} <= set(held)
    assert table_refs(held[hub]["view_sql"]) == []
