# Copyright (c) 2026 Kenneth Stott
# Canary: ece0d501-c072-41fa-b8dc-90c86a2baa3d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A configuration is a one-time seed (REQ-1919, amended 2026-10-06).

A configuration file seeds the model store once — at a deployment's first start, into an empty
store — and from then on the store alone owns the model. A restart, redeploy or reload never
applies the file again, nothing an admin changed is overwritten by it, and the process's model
is read from the store, never from the file. An admin can apply a configuration again as an
explicit one-time seed: it adds and updates what the file declares through the model store,
guards and versions included, and removes nothing. The model as it stands can be written as a
configuration file, whole or in part; applied to an empty store it builds the same model.

This file supersedes the 2026-10-03 behaviour (every object records its origin; a load removes
the config-origin objects its file no longer declares): each scenario that asserted a removal or
an origin now asserts what the one-time seed does instead. The scenarios run on a PostgreSQL
control plane.
"""

# Requirements: REQ-1919, REQ-1918, REQ-164

from __future__ import annotations

import contextlib
import copy
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from sqlalchemy import insert, select

# The API layer says at import whether the deployment holds many organizations, which a secret's
# read asks; run alone, nothing else here imports it.
import provisa.api.app  # noqa: F401
from provisa.core import config_loader, secrets_store, settings_registry
from provisa.core.config_loader import (
    apply_config,
    is_seeded,
    parse_config,
    parse_config_dict,
    seed_config,
    store_config,
)
from provisa.core.database import Database
from provisa.core.models import (
    Column,
    Domain,
    Role,
    Source,
    SourceType,
    Table,
    pending_profile_result_name,
)
from provisa.core.repositories import domain as domain_repo
from provisa.core.repositories import role as role_repo
from provisa.core.repositories import source as source_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import metadata
from provisa.core.store_config import (
    MODEL_SECTIONS,
    only_sections,
    store_model,
    with_store_model,
)
from tests.pg_control_plane import ControlPlane, clone

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def launched(monkeypatch, control_plane):
    """The process state a launch holds before it loads a configuration (``startup_seed`` binds
    the platform database, ``app._load_and_build`` the deployment's settings): a load writes each
    declared built-in source's code in this organisation's context (REQ-2267), which reads the
    organisation's package registries from the platform database."""
    from provisa.api.app import state
    from provisa.core.models import GraphQLRemoteConfig

    monkeypatch.setattr(state, "admin_db", control_plane.platform)
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    """The scenarios' sources carry no secret reference, so the seed needs no org vault bound."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


@pytest.fixture
def new_plane(embedded_postgres, control_plane_template):
    """A factory of further control planes, each a fresh deployment's: a test that seeds one plane
    and reads the result into another."""
    made: list[ControlPlane] = []

    async def make() -> Database:
        made.append(clone(embedded_postgres, control_plane_template))
        plane = made[-1].org()
        await seed_the_view_source(plane)
        return plane

    yield make
    for plane in made:
        plane.close()


@pytest.fixture
async def db(control_plane) -> Database:
    plane = control_plane.org()
    await seed_the_view_source(plane)
    return plane


async def seed_the_view_source(plane: Database) -> None:
    """The built-in source views are registered on, which the startup seed creates before any
    config is applied."""
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="__derived__", type="postgresql")
        )


# --- the file -------------------------------------------------------------------------------------


def _table(name: str, **extra: Any) -> dict:
    return {
        "source_id": "cfg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [{"name": "id", "data_type": "integer", "visible_to": ["seller"]}],
        **extra,
    }


def _view(name: str, sql: str) -> dict:
    return {
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema": "views",
        "table": name,
        "view_sql": sql,
        "columns": [{"name": "id", "data_type": "integer", "visible_to": ["seller"]}],
    }


_ORDERS_TO_CUSTOMERS = {
    "id": "orders-to-customers",
    "source_table_id": "orders",
    "target_table_id": "customers",
    "source_column": "id",
    "target_column": "id",
    "cardinality": "many-to-one",
}


def _raw(
    *,
    tables: list[dict] | None = None,
    roles: tuple[str, ...] = ("seller",),
    domains: tuple[str, ...] = ("sales",),
    sources: tuple[str, ...] = ("cfg",),
    host: str = "h",
    relationships: list[dict] | None = None,
    **more: Any,
) -> dict:
    """A config file, as written. ``more`` carries any other list a config declares (functions,
    metrics, rls_rules, tags, tag_assignments, glossary_terms, data_products, webhooks) and any
    setting (server, naming)."""
    return {
        "sources": [
            {"id": s, "type": "postgresql", "host": host, "port": 5432, "database": "d"}
            for s in sources
        ],
        "domains": [{"id": d} for d in domains],
        "roles": [
            {"id": r, "description": "Test role.", "capabilities": [], "domain_access": ["sales"]}
            for r in roles
        ],
        "tables": [_table("orders")] if tables is None else tables,
        "relationships": relationships or [],
        **more,
    }


def _file(**kwargs: Any):
    return parse_config_dict(_raw(**kwargs))


def _command(name: str, domain: str = "sales") -> dict:
    return {
        "name": name,
        "source_id": "cfg",
        "function_name": name,
        "returns": "cfg.public.orders",
        "domain_id": domain,
    }


def _metric(name: str) -> dict:
    return {"name": name, "expression": "SUM(orders.id)"}


async def _boot(db: Database, raw: dict) -> tuple[bool, Any]:
    """What a launch does with the deployment's file (``app._load_and_build``): seed an empty
    store from it, then read the configuration the process runs from the store."""
    async with db.acquire() as conn:
        seeded = await seed_config(parse_config_dict(raw), conn)
        return seeded, await store_config(raw, conn)


async def _apply(db: Database, config) -> None:
    async with db.acquire() as conn:
        await apply_config(config, conn)


async def _model(db: Database) -> dict:
    async with db.acquire() as conn:
        return await store_model(conn)


def _given(model: Any) -> Any:
    """``model`` without the server's record of each judgment -- who decided it, when and on what
    evidence -- which a model file carries read-only and an import records afresh (REQ-2094)."""
    from provisa.judgments.why import SERVER

    if isinstance(model, dict):
        if "profile_of" in model and "kind" in model:  # its table name carries a store's serial
            model = {
                **model,
                "table": pending_profile_result_name(model["profile_of"], model["kind"]),
            }
        return {
            k: (
                {kk: _given(vv) for kk, vv in v.items() if kk not in SERVER}
                if k in ("why", "fake_why") and isinstance(v, dict)
                else _given(v)
            )
            for k, v in model.items()
        }
    if isinstance(model, list):
        return [_given(v) for v in model]
    return model


async def _rows(db: Database, table: str, *columns: str) -> list[tuple]:
    tbl = metadata.tables[table]
    async with db.acquire() as conn:
        found = await conn.execute_core(select(*(tbl.c[c] for c in columns)))
        return sorted(tuple(r) for r in found.fetchall())


async def _ids(db: Database, table: str, key: str = "id") -> set:
    return {r[0] for r in await _rows(db, table, key)}


async def _admin_makes_its_own(db: Database) -> None:
    """A source, a domain, a role and two tables made through the admin — one of the tables on
    the source the config declares."""
    async with db.acquire() as conn:
        await source_repo.upsert(
            conn, Source(id="mine", type=SourceType.postgresql, host="h", port=5432, database="d")
        )
        await domain_repo.upsert(conn, Domain(id="lab"))
        await role_repo.upsert(
            conn,
            Role(id="tester", description="Test role.", capabilities=[], domain_access=["lab"]),
            org_id="o",
        )
        for source_id, name in (("mine", "scratch"), ("cfg", "extra")):
            await table_repo.upsert(
                conn,
                Table(
                    source_id=source_id,
                    domain_id="lab",
                    schema_name="public",
                    table_name=name,
                    columns=[Column(name="id", data_type="integer", visible_to=["tester"])],
                ),
            )


# --- the first start seeds an empty store ---------------------------------------------------------


async def test_the_first_start_seeds_an_empty_store(db):
    async with db.acquire() as conn:
        assert await is_seeded(conn) is False
    seeded, config = await _boot(db, _raw())
    assert seeded is True
    async with db.acquire() as conn:
        assert await is_seeded(conn) is True
    assert "cfg" in await _ids(db, "sources")
    assert "sales" in await _ids(db, "domains")
    assert "seller" in await _ids(db, "roles")
    assert await _ids(db, "registered_tables", "table_name") == {"orders"}
    # The process runs the store's model.
    assert [s.id for s in config.sources] == ["cfg"]
    assert [t.table_name for t in config.tables] == ["orders"]


async def test_a_second_boot_with_a_changed_config_file_changes_nothing(db):
    await _boot(db, _raw(roles=("seller", "auditor"), tables=[_table("orders")]))
    before = await _model(db)

    # The file changed: another host, a role and a table dropped, one added, a new source.
    changed = _raw(
        roles=("buyer",),
        sources=("cfg", "fresh"),
        host="elsewhere",
        tables=[_table("customers")],
    )
    seeded, config = await _boot(db, changed)

    assert seeded is False
    assert await _model(db) == before
    # The process's model is the store's, not the changed file's.
    assert {s.id for s in config.sources} == {"cfg"}
    assert config.sources[0].host == "h"
    assert {r.id for r in config.roles} >= {"seller", "auditor"}
    assert "buyer" not in {r.id for r in config.roles}
    assert [t.table_name for t in config.tables] == ["orders"]


async def test_a_file_only_source_the_store_does_not_hold_does_not_exist(db):
    from provisa.federation.registry_view import registered_sources

    await _boot(db, _raw())
    _seeded, config = await _boot(db, _raw(sources=("cfg", "only_in_file")))
    assert {s.id for s in config.sources} == {"cfg"}
    async with db.acquire() as conn:
        held = await registered_sources(SimpleNamespace(model_db=db, config=config), conn)
    assert {s.id for s in held} == {"cfg"}


async def test_an_admin_edit_survives_a_restart(db):
    await _boot(db, _raw(roles=("seller", "auditor")))
    async with db.acquire() as conn:
        # The admin edits a seeded role and a seeded table, deletes a seeded role, and makes its own.
        await role_repo.upsert(
            conn,
            Role(
                id="seller", description="Test role.", capabilities=["usage"], domain_access=["*"]
            ),
            org_id="o",
        )
        await role_repo.delete(conn, "auditor")
        await table_repo.upsert(
            conn,
            Table(
                source_id="cfg",
                domain_id="sales",
                schema_name="public",
                table_name="orders",
                description="edited by the admin",
                columns=[Column(name="id", data_type="integer", visible_to=["seller"])],
            ),
        )
    await _admin_makes_its_own(db)
    before = await _model(db)

    await _boot(db, _raw(roles=("seller", "auditor")))

    assert await _model(db) == before
    seller = next(r for r in (await _model(db))["roles"] if r["id"] == "seller")
    assert (seller["capabilities"], seller["domain_access"]) == (["usage"], ["*"])
    assert "auditor" not in await _ids(db, "roles")
    assert {"mine"} <= await _ids(db, "sources")
    assert {"lab"} <= await _ids(db, "domains")
    assert await _ids(db, "registered_tables", "table_name") == {"orders", "scratch", "extra"}


async def test_an_admin_edit_to_a_seeded_source_governs_after_a_reboot(db):
    """The maintainer's ruling: edit a seeded source's setting, reboot, and the edit governs —
    in the store, in the configuration the process runs, and in what the runtime registry reads."""
    from provisa.federation.registry_view import registered_sources

    await _boot(db, _raw(host="h"))
    async with db.acquire() as conn:
        held = await source_repo.get(conn, "cfg")
        await source_repo.upsert(
            conn,
            Source.model_validate(
                {
                    **source_repo.source_from_row(held).model_dump(),
                    "host": "edited-host",
                    "pool_max": 9,
                    "use_pgbouncer": True,
                }
            ),
        )

    _seeded, config = await _boot(db, _raw(host="h"))

    (cfg,) = config.sources
    assert (cfg.host, cfg.pool_max, cfg.use_pgbouncer) == ("edited-host", 9, True)
    async with db.acquire() as conn:
        (runtime,) = await registered_sources(SimpleNamespace(model_db=db, config=config), conn)
    assert (runtime.host, runtime.pool_max, runtime.use_pgbouncer) == ("edited-host", 9, True)


async def test_every_setting_a_file_gives_a_source_is_held_by_the_store(db):
    """REQ-1919: the store row is complete — what the file says about a source reaches the
    runtime through the store."""
    raw = _raw()
    raw["sources"][0].update(
        {
            "pool_min": 2,
            "pool_max": 7,
            "use_pgbouncer": True,
            "pgbouncer_port": 6543,
            "cache_schema": "cached",
            "cache_catalog": "cache_cat",
            "approval_hook": True,
            "allowed_domains": ["sales"],
            "gql_naming_convention": "hasura_graphql",
        }
    )
    _seeded, config = await _boot(db, raw)
    (cfg,) = config.sources
    assert (cfg.pool_min, cfg.pool_max, cfg.use_pgbouncer, cfg.pgbouncer_port) == (2, 7, True, 6543)
    assert (cfg.cache_schema, cfg.cache_catalog, cfg.approval_hook) == ("cached", "cache_cat", True)
    assert (cfg.allowed_domains, cfg.gql_naming_convention) == (["sales"], "hasura_graphql")


async def test_every_setting_a_file_gives_a_table_and_a_role_is_held_by_the_store(db):
    raw = _raw(
        tables=[
            _table(
                "orders",
                hot=True,
                relay_pagination=True,
                approval_hook=True,
                promotions=[{"source_path": "a.b", "target_column": "b", "data_type": "text"}],
                columns=[
                    {
                        "name": "id",
                        "data_type": "integer",
                        "visible_to": ["seller"],
                        "encrypted": True,
                    }
                ],
            )
        ]
    )
    raw["roles"][0]["max_rows"] = 50
    raw["roles"][0]["relationship_guard"] = False
    _seeded, config = await _boot(db, raw)
    (orders,) = config.tables
    assert (orders.hot, orders.relay_pagination, orders.approval_hook) == (True, True, True)
    assert orders.promotions == raw["tables"][0]["promotions"]
    assert orders.columns[0].encrypted is True
    seller = next(r for r in config.roles if r.id == "seller")
    assert (seller.max_rows, seller.relationship_guard) == (50, False)


async def test_two_nodes_seed_the_store_once(db, monkeypatch):
    """A second node of a cluster (``PROVISA_ROLE=secondary``) or a later launch finds the
    store seeded; whose node it is does not decide, the store does."""
    assert (await _boot(db, _raw()))[0] is True
    monkeypatch.setenv("PROVISA_ROLE", "secondary")
    assert (await _boot(db, _raw(roles=("other",))))[0] is False
    assert "other" not in await _ids(db, "roles")


async def test_the_install_configuration_seeds_once_and_admin_made_objects_survive_a_reboot(db):
    """The boot's own seed: the configuration the installer ships, then a second launch over a
    control plane that also holds objects made through the admin."""
    raw = config_loader.read_config_with_includes(_REPO / "config" / "provisa-install.yaml")
    await _boot(db, raw)
    declared = parse_config(_REPO / "config" / "provisa-install.yaml").sources[0].id
    async with db.acquire() as conn:
        await source_repo.upsert(
            conn, Source(id="mine", type=SourceType.postgresql, host="h", port=5432, database="d")
        )
        await domain_repo.upsert(conn, Domain(id="lab"))
        await role_repo.upsert(
            conn,
            Role(id="tester", description="Test role.", capabilities=[], domain_access=["lab"]),
            org_id="o",
        )
        for source_id, name in (("mine", "scratch"), (declared, "extra")):
            await table_repo.upsert(
                conn,
                Table(
                    source_id=source_id,
                    domain_id="lab",
                    schema_name="public",
                    table_name=name,
                    columns=[Column(name="id", data_type="integer", visible_to=["tester"])],
                ),
            )
    before = await _model(db)

    seeded, _config = await _boot(db, raw)

    assert seeded is False
    assert await _model(db) == before


# --- an explicit apply adds and updates, and removes nothing --------------------------------------


async def test_an_apply_adds_and_updates_what_the_file_declares(db):
    await _boot(db, _raw())
    await _apply(
        db,
        _file(
            roles=("seller", "auditor"),
            tables=[_table("orders", description="now described"), _table("customers")],
        ),
    )
    assert {"seller", "auditor"} <= await _ids(db, "roles")
    assert await _rows(db, "registered_tables", "table_name", "description") == [
        ("customers", None),
        ("orders", "now described"),
    ]


async def test_an_apply_removes_nothing_of_any_kind(db):
    """What an earlier seed declared and a later file does not mention stays: a role, a domain,
    a source with its table, a view, a relationship, a metric, a command, a webhook, a data
    product, a tag and its assignment, a row filter, a glossary term and the admin's objects."""
    full = _file(
        roles=("seller", "auditor"),
        domains=("sales", "analytics"),
        sources=("cfg", "old"),
        tables=[
            _table("orders"),
            _table("customers", domain_id="analytics"),
            _table("legacy", source_id="old"),
            _view("big_orders", "SELECT id FROM orders"),
        ],
        relationships=[_ORDERS_TO_CUSTOMERS],
        functions=[_command("enrich_orders", "analytics")],
        metrics=[_metric("order_count")],
        webhooks=[{"name": "notify", "url": "http://x", "domain_id": "sales"}],
        data_products=[{"id": "core", "domain_id": "sales", "name": "Core"}],
        tags=[{"id": "finance"}],
        tag_assignments=[
            {"tag_id": "pii", "object_type": "table", "table_ref": "cfg.public.orders"}
        ],
        rls_rules=[
            {
                "description": "Test rule.",
                "table_id": "orders",
                "role_id": "seller",
                "filter": "id > 0",
            }
        ],
        glossary_terms=[
            {"name": "Bookings", "domains": ["sales"], "edges": [{"to": "ID"}]},
            {"name": "id", "domains": ["sales"], "definition": "the row's key"},
        ],
    )
    await _apply(db, full)
    await _admin_makes_its_own(db)
    before = await _model(db)

    await _apply(db, _file(tables=[_table("orders")]))

    assert await _model(db) == before


async def test_an_apply_keeps_the_columns_the_file_no_longer_lists(db):
    """An apply removes nothing, a column included: one a later file no longer lists stays as it
    is stored, with the relationship keyed on it."""
    with_ref = {
        "columns": [
            {"name": "id", "data_type": "integer", "visible_to": ["seller"]},
            {"name": "customer_id", "data_type": "integer", "visible_to": ["seller"]},
        ]
    }
    keyed = {**_ORDERS_TO_CUSTOMERS, "source_column": "customer_id"}
    await _apply(
        db, _file(tables=[_table("orders", **with_ref), _table("customers")], relationships=[keyed])
    )
    await _apply(db, _file(tables=[_table("orders"), _table("customers")], relationships=[keyed]))
    assert ("customer_id",) in await _rows(db, "table_columns", "column_name")
    assert await _rows(db, "relationships", "source_column") == [("customer_id",)]


async def test_an_apply_goes_through_the_guards(db):
    """A view the file declares that would read itself is refused by the model store's guard
    (REQ-1918), and the whole apply is undone."""
    await _apply(db, _file())
    before = await _model(db)
    looping = [
        _table("orders"),
        _view("loop_a", "SELECT id FROM loop_b"),
        _view("loop_b", "SELECT id FROM loop_a"),
    ]
    with pytest.raises(table_repo.ViewLoopRefused):
        await _apply(db, _file(roles=("seller", "new_role"), tables=looping))
    assert await _model(db) == before


async def test_an_apply_refuses_a_reserved_role(db):
    raw = _raw()
    raw["roles"].append(
        {"id": "org_admin", "description": "Test role.", "capabilities": [], "domain_access": ["*"]}
    )
    with pytest.raises(role_repo.ReservedRoleRedefined):
        await _apply(db, parse_config_dict(raw))


async def test_an_apply_advances_versions(db):
    both = [_table("orders"), _table("customers")]
    await _apply(db, _file(tables=both, relationships=[_ORDERS_TO_CUSTOMERS]))
    ((first,),) = await _rows(db, "relationships", "version")
    await _apply(db, _file(tables=both, relationships=[{**_ORDERS_TO_CUSTOMERS, "alias": "BUYS"}]))
    ((second,),) = await _rows(db, "relationships", "version")
    assert second == first + 1


async def test_an_apply_marks_the_store_seeded(db):
    await _apply(db, _file())
    seeded, _config = await _boot(db, _raw(roles=("other",)))
    assert seeded is False
    assert "other" not in await _ids(db, "roles")


async def test_a_file_that_declares_a_standard_role_is_refused_by_name(db):
    """REQ-2155: a standard role is Provisa's; a file that declares one is refused by name and the
    role stands as Provisa defines it."""
    from provisa.core.db import STANDARD_ROLES
    from provisa.core.repositories.role import ReservedRoleRedefined

    raw = _raw(domains=("sales", "analytics"))
    raw["roles"].append(
        {
            "id": "analyst",
            "description": "Test role.",
            "capabilities": ["usage", "write"],
            "domain_access": ["analytics"],
        }
    )
    with pytest.raises(ReservedRoleRedefined, match="'analyst'"):
        await _apply(db, parse_config_dict(raw))
    async with db.acquire() as conn:
        analyst = await role_repo.get(conn, "analyst")
    assert analyst is not None
    assert analyst["capabilities"] == list(STANDARD_ROLES["analyst"].capabilities)


async def test_an_apply_that_would_publish_a_name_twice_is_refused_naming_both(db):
    """An apply removes nothing, so a table the file moved to another schema would stand beside
    the one registered under the same name in the same domain: refused, naming both, and the whole
    apply is undone."""
    both = [_table("orders"), _table("customers")]
    await _apply(db, _file(tables=both, relationships=[_ORDERS_TO_CUSTOMERS]))
    before = await _model(db)
    moved = [_table("orders", schema="sales"), _table("customers")]
    with pytest.raises(config_loader.PublishedNameClash) as err:
        await _apply(db, _file(roles=("seller", "new_role"), tables=moved))
    assert "sales.orders" in str(err.value)
    assert "cfg.public.orders" in str(err.value) and "cfg.sales.orders" in str(err.value)
    assert await _model(db) == before


async def test_a_moved_table_with_a_name_of_its_own_is_added_and_the_old_one_stays(db):
    both = [_table("orders"), _table("customers")]
    await _apply(db, _file(tables=both, relationships=[_ORDERS_TO_CUSTOMERS]))
    moved = {**_table("orders", schema="sales"), "alias": "sales_orders"}
    await _apply(db, _file(tables=[_table("customers"), moved]))
    assert await _rows(db, "registered_tables", "table_name", "schema_name") == [
        ("customers", "public"),
        ("orders", "public"),
        ("orders", "sales"),
    ]
    assert await _rows(db, "relationships", "id") == [("orders-to-customers",)]


async def test_an_apply_s_naming_rules_are_added_and_none_removed(db):
    await _apply(db, _file(naming={"rules": [{"pattern": "^tbl_", "replace": ""}]}))
    await _apply(db, _file(naming={"rules": [{"pattern": "^vw_", "replace": "v_"}]}))
    await _apply(db, _file(naming={"rules": [{"pattern": "^vw_", "replace": "view_"}]}))
    assert await _rows(db, "naming_rules", "pattern", "replacement") == [
        ("^tbl_", ""),
        ("^vw_", "view_"),
    ]


# --- the model written as a configuration ---------------------------------------------------------


def _everything() -> dict:
    raw = _raw(
        roles=("seller", "auditor"),
        domains=("sales", "analytics"),
        sources=("cfg", "old"),
        tables=[
            _table(
                "orders",
                description="all orders",
                hot=True,
                # REQ-2141: a class term, which needs the table keyed.
                class_term="Bookings",
                columns=[
                    {
                        "name": "id",
                        "data_type": "integer",
                        "visible_to": ["seller"],
                        "is_primary_key": True,
                    }
                ],
            ),
            _table("customers", domain_id="analytics", alias="clients"),
            _table("legacy", source_id="old"),
            _view("big_orders", "SELECT id FROM orders"),
        ],
        relationships=[{**_ORDERS_TO_CUSTOMERS, "target_table_id": "clients"}],
        functions=[_command("enrich_orders", "analytics")],
        metrics=[_metric("order_count")],
        webhooks=[{"name": "notify", "url": "http://x", "domain_id": "sales"}],
        data_products=[{"id": "core", "domain_id": "sales", "name": "Core"}],
        tags=[{"id": "finance", "description": "money"}],
        # REQ-2120: two versions of one calendar, a retail anchor kept as a date.
        calendars=[
            {"name": "bank", "version": "v1", "tz": "America/New_York", "day_close": "18:00"},
            {
                "name": "bank",
                "version": "v2",
                "base_system": "retail_445",
                "retail_anchor": "2026-02-02",
                "holidays": ["2026-12-25"],
            },
        ],
        tag_assignments=[
            {"tag_id": "pii", "object_type": "table", "table_ref": "cfg.public.orders"}
        ],
        rls_rules=[
            {
                "description": "Test rule.",
                "table_id": "orders",
                "role_id": "seller",
                "filter": "id > 0",
            }
        ],
        glossary_terms=[
            {
                "name": "Bookings",
                "domains": ["sales"],
                "definition": "sold",
                "edges": [{"to": "ID"}],
            },
            {"name": "id", "domains": ["sales"], "definition": "the row's key"},
        ],
        naming={"rules": [{"pattern": "^tbl_", "replace": ""}]},
        scheduled_triggers=[{"id": "nightly", "cron": "0 2 * * *", "url": "http://hook"}],
        server={"port": 8123},
    )
    raw["sources"][0]["pool_max"] = 8
    raw["roles"][1]["max_rows"] = 10
    return raw


async def test_the_export_round_trips(db, new_plane):
    """Export the model → apply it to an empty store → the same model."""
    raw = _everything()
    await _boot(db, raw)
    await _admin_makes_its_own(db)
    exported = with_store_model(raw, await _model(db))
    # Through the file format: what an admin downloads and uploads again.
    text = yaml.safe_dump(exported, sort_keys=False)

    fresh = await new_plane()
    async with fresh.acquire() as conn:
        await apply_config(parse_config_dict(yaml.safe_load(text)), conn)

    assert _given(await _model(fresh)) == _given(await _model(db))


async def test_the_export_writes_every_model_section_and_keeps_the_file_s_settings(db):
    raw = _everything()
    await _boot(db, raw)
    exported = with_store_model(raw, await _model(db))
    assert set(MODEL_SECTIONS) <= set(exported)
    assert exported["server"] == {"port": 8123}
    assert exported["naming"]["rules"] == [{"pattern": "^tbl_", "replace": ""}]
    # What the deployment seeds into every store is not part of it.
    assert "__derived__" not in {s["id"] for s in exported["sources"]}
    assert not {"org_admin", "platform_admin"} & {r["id"] for r in exported["roles"]}
    assert not {"meta", "ops", ""} & {d["id"] for d in exported["domains"]}
    # An exported configuration carries no origin.
    assert "origin" not in yaml.safe_dump(exported)


async def test_a_chosen_part_of_the_model_is_exported_and_applies_alone(db, new_plane):
    raw = _everything()
    await _boot(db, raw)
    exported = with_store_model(raw, await _model(db))
    part = only_sections(exported, ["sources", "domains"])
    assert set(part) == {"sources", "domains", "tables", "roles"}
    assert part["tables"] == [] and part["roles"] == []

    fresh = await new_plane()
    async with fresh.acquire() as conn:
        await apply_config(parse_config_dict(part), conn)
    assert (await _model(fresh))["sources"] == (await _model(db))["sources"]
    assert (await _model(fresh))["tables"] == []

    with pytest.raises(ValueError, match="not a model section"):
        only_sections(exported, ["server"])


# --- what is gone ---------------------------------------------------------------------------------


def test_nothing_removes_what_a_file_no_longer_declares():
    """The removal at the end of a load, the seed reverts, the take-over and the origin are gone
    (superseded 2026-10-06)."""
    source = Path(config_loader.__file__).read_text()
    for name in (
        "ConfigDropRefused",
        "_remove_what_the_config_dropped",
        "_revert_seeded",
        "_rekey_moved_tables",
        "is_primary_worker",
        "origin",
    ):
        assert name not in source, name
    assert not (_REPO / "provisa" / "core" / "repositories" / "origin.py").exists()
    assert not (_REPO / "provisa" / "core" / "repositories" / "seed_definitions.py").exists()
    assert "seed_redefinitions" not in metadata.tables
    assert not hasattr(table_repo, "deferring_column_drops")
    assert not hasattr(table_repo, "rekey")


def test_the_schema_seeds_its_rows_without_an_origin():
    """The PostgreSQL schema seeds roles and domains by INSERT; no statement names an origin,
    and no model table has the column."""
    sql = (_REPO / "provisa" / "core" / "schema.sql").read_text()
    statements = list(
        re.finditer(
            r"INSERT INTO (roles|domains|sources|registered_tables) \(([^)]*)\)\s*VALUES(.*?);",
            sql,
            re.S,
        )
    )
    assert statements, "no seed statements found"
    for statement in statements:
        columns = [c.strip() for c in statement.group(2).split(",")]
        assert "origin" not in columns, statement.group(0)[:80]
    assert not re.search(r"^\s*origin\s+TEXT", sql, re.M)
    assert "CREATE TABLE IF NOT EXISTS model_seed" in sql


# --- a demo organisation is its config ------------------------------------------------------------


async def test_a_demo_rebuild_replaces_only_what_its_config_declares(db):
    """DEMO ORGANISATIONS ARE THEIR CONFIG, as the maintainer ruled on 2026-11-23: every build
    replaces what a demo's configuration declares with the declaration, and keeps what the model
    store holds that the configuration does not declare -- an admin's own sources, domains, roles
    and tables, in its own domain or in one the configuration declares."""
    from provisa.core.config_loader import rebuild_from_config

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)
    await _admin_makes_its_own(db)
    async with db.acquire() as conn:
        # An admin's table in a domain the configuration declares.
        await table_repo.upsert(
            conn,
            Table(
                source_id="cfg",
                domain_id="sales",
                schema_name="public",
                table_name="admin_in_config_domain",
                columns=[Column(name="id", data_type="integer", visible_to=["seller"])],
            ),
        )
        # An admin's edits to what the configuration declares: a column added to its table and
        # its role's description changed.
        await table_repo.upsert(
            conn,
            Table(
                source_id="cfg",
                domain_id="sales",
                schema_name="public",
                table_name="customers",
                alias="clients",
                columns=[
                    Column(name="id", data_type="integer", visible_to=["seller"]),
                    Column(name="added", data_type="integer", visible_to=["seller"]),
                ],
            ),
        )
        await role_repo.upsert(
            conn,
            Role(id="seller", description="Edited.", capabilities=[], domain_access=["sales"]),
            org_id="o",
        )

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)

    # What the admin made and the configuration does not declare stays.
    assert "mine" in await _ids(db, "sources")
    assert "lab" in await _ids(db, "domains")
    assert "tester" in await _ids(db, "roles")
    assert {"scratch", "extra", "admin_in_config_domain"} <= await _ids(
        db, "registered_tables", "table_name"
    )
    # What the configuration declares is as it says.
    assert ("seller", "Test role.") in await _rows(db, "roles", "id", "description")
    async with db.acquire() as conn:
        (customers,) = [
            t["id"] for t in await table_repo.list_all(conn) if t["table_name"] == "customers"
        ]
        assert [c["column_name"] for c in await table_repo.load_columns(conn, customers)] == ["id"]
    # What the deployment seeds stays.
    assert {"analyst", "org_admin"} <= await _ids(db, "roles")
    assert "__derived__" in await _ids(db, "sources")


async def test_a_template_rebuild_drops_what_an_admin_made_and_a_demo_rebuild_keeps_it(
    db, tmp_path
):
    """REQ-1919 (amended 2026-11-23, A DEMO RESTART KEEPS ADMIN WORK): a sandbox template
    organisation (REQ-2006) keeps the full rebuild, so every sandbox starts exactly from its demo's
    bundle; a demo organisation's boot keeps what an admin made."""
    from provisa.api.demo_templates import rebuild_template
    from provisa.core.config_loader import rebuild_from_config

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)
    await _admin_makes_its_own(db)

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)
    assert "mine" in await _ids(db, "sources")
    assert {"scratch", "extra"} <= await _ids(db, "registered_tables", "table_name")

    # The bundle's directory profiles nothing and scans nothing: no setup.yaml.
    async with db.acquire() as conn:
        await rebuild_template(tmp_path, parse_config_dict(_everything()), conn, None)
    assert "mine" not in await _ids(db, "sources")
    assert "lab" not in await _ids(db, "domains")
    assert "tester" not in await _ids(db, "roles")
    tables = await _ids(db, "registered_tables", "table_name")
    assert not {"scratch", "extra"} & tables
    assert "customers" in tables


async def test_a_demo_rebuild_of_an_unchanged_config_changes_nothing(db):
    """A rebuild of what the store already holds from the same configuration is the same model."""
    from provisa.core.config_loader import rebuild_from_config

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)
    first = await _model(db)
    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(_everything()), conn)
    assert _given(await _model(db)) == _given(first)


async def test_a_demo_rebuild_replaces_its_source_s_earlier_registration_of_a_renamed_table(db):
    """REQ-1919 (DEMO ORGANISATIONS ARE THEIR CONFIG): a source's table registered before under
    one table name (an earlier release's seed, or another engine's naming, REQ-471) and declared
    now under another, publishing the same name, is the same table: the rebuild replaces the
    earlier registration in place, keeping its id, rather than refusing a clash with it."""
    from provisa.core.config_loader import rebuild_from_config

    def raw(table: str) -> dict:
        return _raw(
            tables=[_table(table, alias="animal_breed"), _table("customers")],
            relationships=[
                {**_ORDERS_TO_CUSTOMERS, "source_table_id": "animal_breed"},
            ],
        )

    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(raw("animal_breed")), conn)
    (before,) = [
        r for r in await _rows(db, "registered_tables", "id", "table_name") if r[1] != "customers"
    ]
    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(raw("animalBreed")), conn)
    assert await _rows(db, "registered_tables", "id", "table_name", "alias") == sorted(
        [(before[0], "animalBreed", "animal_breed")]
        + [
            r
            for r in await _rows(db, "registered_tables", "id", "table_name", "alias")
            if r[1] == "customers"
        ]
    )
    assert await _rows(db, "relationships", "id") == [("orders-to-customers",)]


async def test_a_demo_rebuild_still_refuses_two_sources_publishing_one_name(db):
    """A rebuild replaces only a source's own earlier registration: a table of another source
    publishing the same name in the same domain is a second table, refused by name."""
    from provisa.core.config_loader import rebuild_from_config

    async with db.acquire() as conn:
        await rebuild_from_config(
            parse_config_dict(_raw(sources=("cfg", "old"), tables=[_table("orders")])), conn
        )
    before = await _model(db)
    other = {**_table("orders"), "source_id": "old"}
    with pytest.raises(config_loader.PublishedNameClash) as err:
        async with db.acquire() as conn:
            await rebuild_from_config(
                parse_config_dict(_raw(sources=("cfg", "old"), tables=[other])), conn
            )
    assert "cfg.public.orders" in str(err.value) and "old.public.orders" in str(err.value)
    assert await _model(db) == before


# --- Kafka sources are model ----------------------------------------------------------------------


def _kafka() -> dict:
    return {
        "id": "events",
        "bootstrap_servers": "kafka:9092",
        "topics": [
            {
                "id": "clicks",
                "topic": "web.clicks",
                "domain_id": "sales",
                "default_window": "15m",
                "columns": [{"name": "id", "data_type": "integer", "visible_to": ["seller"]}],
            }
        ],
    }


async def test_kafka_sources_are_seeded_once_and_read_from_the_store(db):
    raw = _raw(kafka_sources=[_kafka()])
    seeded, config = await _boot(db, raw)
    assert seeded is True
    assert [k["id"] for k in config.kafka_sources] == ["events"]
    assert ("events", "clicks") in await _rows(db, "registered_tables", "source_id", "table_name")
    assert await _rows(db, "kafka_topics", "source_id", "topic") == [("events", "web.clicks")]

    changed = _kafka()
    changed["topics"][0]["default_window"] = "1h"
    changed["topics"].append(
        {
            "id": "views",
            "topic": "web.views",
            "domain_id": "sales",
            "columns": [{"name": "id", "data_type": "integer", "visible_to": ["seller"]}],
        }
    )
    _seeded, config = await _boot(db, _raw(kafka_sources=[changed]))
    assert config.kafka_sources == [_kafka()]
    assert ("events", "views") not in await _rows(
        db, "registered_tables", "source_id", "table_name"
    )


async def test_kafka_sources_round_trip_through_the_export(db, new_plane):
    raw = _raw(kafka_sources=[_kafka()])
    await _boot(db, raw)
    exported = with_store_model(raw, await _model(db))
    fresh = await new_plane()
    async with fresh.acquire() as conn:
        await apply_config(parse_config_dict(yaml.safe_load(yaml.safe_dump(exported))), conn)
    assert await _model(fresh) == await _model(db)


# --- the connectors block (REQ-2221) ---------------------------------------------------------------


def _connector() -> dict:
    return {
        "name": "crm",
        "git": "https://git.example/crm.git",
        "ref": "main",
        "commit": "a" * 40,
        "path": "connectors/crm",
        "build_command": "make dist",
        "language": "python",
        "image": "registry.example/data/crm",
        "digest": "sha256:" + "b" * 64,
        "code_hash": "c" * 64,
        "arch": "amd64",
        "requires": [{"name": "db_uri", "secret": True}],
    }


async def test_connectors_are_seeded_once_and_read_from_the_store(db):  # REQ-2221
    raw = _raw(connectors=[_connector()])
    seeded, config = await _boot(db, raw)
    assert seeded is True
    assert [c.name for c in config.connectors] == ["crm"]
    assert await _rows(db, "connectors", "name", "digest") == [("crm", "sha256:" + "b" * 64)]

    changed = {**_connector(), "digest": "sha256:" + "d" * 64}
    _seeded, config = await _boot(db, _raw(connectors=[changed]))
    assert config.connectors[0].digest == "sha256:" + "b" * 64


async def test_connectors_round_trip_through_the_export_whole(db, new_plane):  # REQ-2221
    raw = _raw(connectors=[_connector()])
    await _boot(db, raw)
    exported = with_store_model(raw, await _model(db))
    assert exported["connectors"] == [_connector()]
    fresh = await new_plane()
    async with fresh.acquire() as conn:
        await apply_config(parse_config_dict(yaml.safe_load(yaml.safe_dump(exported))), conn)
    assert await _model(fresh) == await _model(db)


async def test_sources_lists_a_connector_without_its_build_settings(db):  # REQ-2221
    from provisa.core.repositories import connector as connector_repo

    await _boot(db, _raw(connectors=[_connector()]))
    async with db.acquire() as conn:
        (offered,) = await connector_repo.offered(conn)
        whole = await connector_repo.get(conn, "crm")
    assert "path" not in offered and "build_command" not in offered
    assert (offered["digest"], offered["requires"]) == (
        "sha256:" + "b" * 64,
        [{"name": "db_uri", "secret": True}],
    )
    # The build settings are kept, so a promoted block reads back whole.
    assert whole is not None and whole["build_command"] == "make dist"


# --- a seeded table's names survive the export (REQ-1634) -----------------------------------------


async def _a_seeded_table(db: Database, name: str = "assignments") -> None:
    """A table the deployment seeds on its graphql-demo source, as the boot's registration leaves
    it: in the store, never in a file."""
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="graphql-demo", type="graphql_remote")
        )
        await domain_repo.upsert(conn, Domain(id="shelter", description="Shelter"))
        await table_repo.upsert(
            conn,
            Table(
                source_id="graphql-demo",
                domain_id="shelter",
                schema_name="graphql",
                table_name=name,
                columns=[Column(name="id", data_type="integer", visible_to=["seller"])],
            ),
        )


def _a_product_and_a_relationship_on_a_seeded_table() -> dict:
    return _raw(
        tables=[_table("orders", domain_id="shelter")],
        domains=("sales", "shelter"),
        relationships=[
            {
                "id": "orders-to-assignments",
                "source_table_id": "orders",
                "target_table_id": "assignments",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        data_products=[
            {
                "id": "workforce_ops",
                "domain_id": "shelter",
                "name": "Workforce Ops",
                "tables": ["assignments", "orders"],
            }
        ],
    )


async def test_the_export_keeps_a_seeded_member_and_a_relationship_to_a_seeded_table(db, new_plane):
    """A product's member that is a seeded table, and a relationship to one, are exported, and
    the export applied once the seeded table exists restores both."""
    await _a_seeded_table(db)
    await _boot(db, _a_product_and_a_relationship_on_a_seeded_table())
    exported = with_store_model(_raw(), await _model(db))
    assert exported["data_products"][0]["tables"] == ["assignments", "orders"]
    assert [r["id"] for r in exported["relationships"]] == ["orders-to-assignments"]
    # REQ-1634 EXPORT KEEPS SEEDED MEMBERS: the product lists the seeded member by name and the
    # relationship to it is exported; but the seeded table itself is NOT in config.tables (the
    # import holds the name until the seeded table exists, then set_product_members resolves it).
    assert "assignments" not in [t["table"] for t in exported["tables"]]

    fresh = await new_plane()
    await _a_seeded_table(fresh)
    async with fresh.acquire() as conn:
        await apply_config(parse_config_dict(yaml.safe_load(yaml.safe_dump(exported))), conn)
    model = await _model(fresh)
    assert model["data_products"][0]["tables"] == ["assignments", "orders"]
    assert [r["id"] for r in model["relationships"]] == ["orders-to-assignments"]


async def test_a_seed_holds_a_seeded_member_until_its_table_exists(db):
    """The boot seeds the file before the remote registration brings the seeded table: the seed
    holds the name, and the retry once the table exists sets the member."""
    raw = _a_product_and_a_relationship_on_a_seeded_table()
    seeded, _ = await _boot(db, raw)
    assert seeded is True
    assert not (await _model(db))["data_products"][0].get("tables")
    await _a_seeded_table(db)
    async with db.acquire() as conn:
        await config_loader.set_product_members(conn, parse_config_dict(raw))
    assert (await _model(db))["data_products"][0]["tables"] == ["assignments", "orders"]


async def test_a_member_no_registration_holds_is_refused_by_name(db):
    raw = _a_product_and_a_relationship_on_a_seeded_table()
    raw["relationships"] = []
    raw["data_products"][0]["tables"] = ["orders", "nowhere"]
    async with db.acquire() as conn:
        with pytest.raises(ValueError, match=r"workforce_ops.*'nowhere'"):
            await apply_config(parse_config_dict(raw), conn)
    await _boot(db, raw)
    async with db.acquire() as conn:
        with pytest.raises(ValueError, match=r"workforce_ops.*'nowhere'"):
            await config_loader.set_product_members(conn, parse_config_dict(raw))


async def _seed_like_the_boot(plane: Database, raw: dict) -> None:
    """The seeded source's tables, in the store before an export is applied to it, as a boot's
    registration leaves them (a seeded table is in every store and in no file's export). A view
    is on the derived-view source and is the model's like any table (store_config._internal_table):
    the export brings it."""
    from provisa.core.db import SEEDED_SOURCE_IDS
    from provisa.core.models import DERIVED_SOURCE_ID

    tables = [
        t
        for t in raw.get("tables", [])
        if t["source_id"] in SEEDED_SOURCE_IDS - {DERIVED_SOURCE_ID}
    ]
    classes = {t["class_term"] for t in tables if "class_term" in t}
    # Only what those tables stand on, the terms they declare as their Classes included: anything
    # more of the file would stand in for what the export must bring itself. So a Class comes with
    # no edges: they name terms no seeded table stands on (employee is a kind of party), and the
    # export brings both the terms and the edges.
    seeded = {
        **{k: v for k, v in raw.items() if k not in MODEL_SECTIONS and k != "views"},
        "sources": [s for s in raw.get("sources", []) if s["id"] in SEEDED_SOURCE_IDS],
        "stores": raw.get("stores", []),
        "regions": raw.get("regions", []),
        "domains": raw.get("domains", []),
        "roles": raw.get("roles", []),
        "glossary_terms": [
            {k: v for k, v in t.items() if k != "edges"}
            for t in raw.get("glossary_terms", [])
            if t["name"] in classes
        ],
        "tables": tables,
    }
    async with plane.acquire() as conn:
        await apply_config(parse_config_dict(seeded), conn)


# --- a named demo's whole config ------------------------------------------------------------------


#: Every model the product ships: found on disk, so a new demo is covered by being added (REQ-2222).
_SHIPPED_MODELS = sorted(
    str(path.relative_to(_REPO))
    for pattern in ("config/provisa*.yaml", "demo/named/*/config.yaml")
    for path in _REPO.glob(pattern)
)


def test_the_round_trip_finds_the_shipped_models():
    assert "config/provisa-install.yaml" in _SHIPPED_MODELS
    named = {p.parent.name for p in (_REPO / "demo" / "named").glob("*/config.yaml")}
    assert named == {Path(m).parent.name for m in _SHIPPED_MODELS if m.startswith("demo/named/")}


def _losses(declared: Any, exported: Any, at: str = "") -> list[str]:
    """Where two exports differ: lists of named things are paired by name."""
    if isinstance(declared, dict) and isinstance(exported, dict):
        out: list[str] = []
        for key in sorted(set(declared) | set(exported)):
            out += _losses(declared.get(key), exported.get(key), f"{at}.{key}")
        return out
    if isinstance(declared, list) and isinstance(exported, list):
        names = [_name_of(item) for item in [*declared, *exported]]
        if names and all(n is not None for n in names):
            return _losses(
                {_name_of(i): i for i in declared}, {_name_of(i): i for i in exported}, at
            )
    return [] if declared == exported else [f"{at}: {declared!r} -> {exported!r}"]


def _name_of(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    if "source_id" in item and {"table", "table_name", "alias"} & set(item):
        table = item.get("alias") or item.get("table") or item["table_name"]
        return f"{item['source_id']}.{table}"
    return next((str(item[k]) for k in ("id", "name") if item.get(k) is not None), None)


def _assert_same(stage: str, first: Any, second: Any) -> None:
    lost = _losses(first, second)
    assert not lost, f"{stage}:\n" + "\n".join(lost)


def _not_stated(declared: Any, exported: Any, at: str = "") -> list[str]:
    """What ``declared`` states that ``exported`` does not. What the store adds on its own (keys
    it derives, a contract it opens) is no loss, and neither is the order of a list."""
    if isinstance(declared, dict):
        if not isinstance(exported, dict):
            return [f"{at}: {declared!r} -> {exported!r}"]
        return [
            miss
            for key, value in declared.items()
            for miss in _not_stated(value, exported.get(key), f"{at}.{key}")
        ]
    if isinstance(declared, list):
        return _list_not_stated(declared, exported, at)
    return [] if declared == exported else [f"{at}: {declared!r} -> {exported!r}"]


def _list_not_stated(declared: list, exported: Any, at: str) -> list[str]:
    if not declared:
        return []
    if not isinstance(exported, list):
        return [f"{at}: {declared!r} -> {exported!r}"]
    named = {_name_of(item): item for item in exported if _name_of(item) is not None}
    out: list[str] = []
    for item in declared:
        name = _name_of(item)
        if name is not None:
            out += _not_stated(item, named.get(name), f"{at}.{name}")
        elif not any(not _not_stated(item, other) for other in exported):
            out.append(f"{at}: {item!r} is gone")
    return out


def _as_the_store_holds_it(declared: dict) -> dict:
    """A file's model with what the store deliberately holds differently put as the store holds it.
    What is left is what an export must state."""
    from provisa.core.db import SEEDED_SOURCE_IDS
    from provisa.core.numeric_type import stored_type_of
    from provisa.core.store_config import seeded_domains
    from provisa.dq.contract import CHECKERS

    checkers = {s["id"] for s in declared["sources"] if s["type"] in CHECKERS}
    out = dict(declared)
    # In every store before any configuration, and in no export (store_config).
    out["sources"] = [s for s in declared["sources"] if s["id"] not in SEEDED_SOURCE_IDS]
    out["domains"] = [d for d in declared["domains"] if d["id"] not in seeded_domains()]
    out["tables"] = []
    for table in declared["tables"]:
        if table["source_id"] in SEEDED_SOURCE_IDS:
            continue
        table = dict(table)
        if table["source_id"] in checkers:  # REQ-1443: its relation has a name of the store's
            table["alias"] = table.pop("table")
            table.pop("schema", None)
            # A checker's columns are the shipped results schema; the file's only carry visible_to.
            for column in table.get("columns", []):
                column.pop("description", None)
        for column in table.get("columns", []):
            if "data_type" in column:  # REQ-1961: a numeric in its one spelling
                column["data_type"] = stored_type_of(column["data_type"])
        out["tables"].append(table)
    # A fact-derived metric is a part of its fact table: the table brings it.
    out["metrics"] = [m for m in declared.get("metrics", []) if m.get("from_fact") is None]
    # REQ-1844: every term name in the catalog is lowercase.
    out["glossary_terms"] = [
        {
            **term,
            "name": term["name"].strip().lower(),
            "edges": [{**e, "to": e["to"].strip().lower()} for e in term.get("edges", [])],
        }
        for term in declared.get("glossary_terms", [])
    ]
    return out


def _launch_environment(monkeypatch: pytest.MonkeyPatch, raw: dict, path: Path) -> dict[str, str]:
    """What a demo's launcher provides: every variable the file names with no default of its own,
    and the value of each secret it names (returned)."""
    text = yaml.safe_dump(raw)
    for name in set(re.findall(r"\$\{env:(\w+)\}", text)):
        if name == "PROVISA_NAMED_DEMO_DIR":
            monkeypatch.setenv(name, str(path.parent))
        elif name.endswith("_URL"):
            monkeypatch.setenv(name, "postgresql://launcher:5432/launched")
        else:
            monkeypatch.setenv(name, "launched")
    return {name: "launched" for name in re.findall(r"\$\{secret:(\w+)\}", text)}


@pytest.mark.parametrize("config_file", _SHIPPED_MODELS)
async def test_a_whole_demo_config_seeds_rebuilds_and_round_trips(
    db, config_file, new_plane, monkeypatch
):
    """REQ-2222: every shipped model seeds an empty store once, a demo rebuild from it gives the
    same model, its export applied to an empty store builds that model again, and everything the
    file states is in the export."""
    raw = config_loader.read_config_with_includes(_REPO / config_file)
    secrets = _launch_environment(monkeypatch, raw, _REPO / config_file)
    # The boot names the config to the operator settings before it seeds (app_loaders): perf's
    # allows the host code its python commands are (REQ-2134).
    settings_registry.bind_config(raw)
    with secrets_store.bound_to_values("shipped-model", secrets):
        await _seed_rebuild_and_round_trip(db, raw, new_plane)


async def _seed_rebuild_and_round_trip(db: Database, raw: dict, new_plane: Any) -> None:
    from provisa.core.config_loader import rebuild_from_config, set_product_members

    seeded, _config = await _boot(db, raw)
    assert seeded is True
    async with db.acquire() as conn:
        # The boot's last step (api.app): the members held until every table was registered.
        await set_product_members(conn, parse_config_dict(copy.deepcopy(raw)))
    first = await _model(db)
    async with db.acquire() as conn:
        await rebuild_from_config(parse_config_dict(copy.deepcopy(raw)), conn)
        await set_product_members(conn, parse_config_dict(copy.deepcopy(raw)))
    _assert_same("the rebuild", _given(first), _given(await _model(db)))

    exported = with_store_model(raw, first)
    fresh = await new_plane()
    await _seed_like_the_boot(fresh, raw)
    text = yaml.safe_dump(exported)
    async with fresh.acquire() as conn:
        # Applied by someone who may act as every role its triggers run as (REQ-1003).
        await apply_config(
            parse_config_dict(yaml.safe_load(text)), conn, contract_right=lambda *_asked: None
        )
    _assert_same("the export applied", _given(first), _given(await _model(fresh)))

    declared = _as_the_store_holds_it(
        parse_config_dict(copy.deepcopy(raw)).model_dump(
            mode="json", by_alias=True, exclude_defaults=True
        )
    )
    written = parse_config_dict(yaml.safe_load(text)).model_dump(mode="json", by_alias=True)
    lost = [
        miss
        for section in MODEL_SECTIONS
        for miss in _not_stated(declared.get(section), written.get(section), f".{section}")
        if declared.get(section) is not None
    ]
    assert not lost, "the export against the file:\n" + "\n".join(lost)


def _a_view_and_its_concept_s_property(*, view_first: bool) -> dict:
    """A keyed view of the concept "country" (view_countries, keyed on its code) and a table
    holding a non-key column of that name (world_cups.country), with a curated term "country":
    the worldcup demo's view and its source columns. ``view_first``: the view is listed before
    the table, as an export lists a store's tables (the derived source sorts first)."""
    view = {
        **_view("view_countries", 'SELECT code, country FROM "sales"."world_cups"'),
        "columns": [
            {
                "name": "code",
                "data_type": "varchar",
                "is_primary_key": True,
                "visible_to": ["seller"],
            },
            {"name": "country", "data_type": "varchar", "visible_to": ["seller"]},
        ],
    }
    table = _table(
        "world_cups",
        columns=[
            {
                "name": "year",
                "data_type": "integer",
                "is_primary_key": True,
                "visible_to": ["seller"],
            },
            {"name": "country", "data_type": "varchar", "visible_to": ["seller"]},
        ],
    )
    return _raw(
        tables=[view, table] if view_first else [table, view],
        glossary_terms=[
            {"name": "country", "definition": "A nation.", "domains": ["sales"]},
        ],
    )


async def _classes(db: Database) -> dict[str, str | None]:
    """Each registered table's class term, by name."""
    terms = dict(await _rows(db, "glossary_terms", "id", "name"))
    return {
        table: terms.get(term)
        for table, term in await _rows(db, "registered_tables", "table_name", "class_term_id")
    }


async def test_a_view_s_class_is_the_same_whatever_order_a_load_lists_it_in(db, new_plane):
    """A model is the same after every load (REQ-1919, REQ-2222): a seed that lists a keyed view
    after the table holding a non-key column of its concept and a load that lists the view first
    -- an export applied to an empty store -- give the view the same class. REQ-2141: a keyed
    table whose concept is already a Property with non-key refs gets no proposal, and a view
    registered before its source is settled as if registered after it, so neither load grounds
    view_countries in "country", and world_cups.country is a ref of "country"."""
    await _boot(db, _a_view_and_its_concept_s_property(view_first=False))
    fresh = await new_plane()
    async with fresh.acquire() as conn:
        await seed_config(
            parse_config_dict(_a_view_and_its_concept_s_property(view_first=True)), conn
        )
    assert (await _classes(db))["view_countries"] is None
    assert await _classes(fresh) == await _classes(db)
    _assert_same("the view listed first", _given(await _model(db)), _given(await _model(fresh)))
