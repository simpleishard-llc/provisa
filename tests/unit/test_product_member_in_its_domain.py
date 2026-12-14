# Copyright (c) 2026 Kenneth Stott
# Canary: b7a8fb66-51cc-4090-aa83-2d709db1bbc8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1634: a data product's member is a table of the product's own domain, named as its domain
names it. Table names are per domain (REQ-433), so another domain may hold a table of the same
name: the product means its own domain's, when the configuration is read, when it is loaded, when
the catalogs are sent it and when the model is written out. A name only another domain holds is
refused. Where the bare name would be read as another table, the model written out names the
member ``source.schema.table``."""

# Requirements: REQ-1634

from __future__ import annotations

import contextlib
import copy
from typing import Any

import pytest
import yaml
from sqlalchemy import insert

# The API layer says at import whether the deployment holds many organizations, which a secret's
# read asks; run alone, nothing else here imports it.
import provisa.api.app  # noqa: F401
from provisa.api.admin.config_export import address_config
from provisa.api.metadata_export.builder import product_memberships
from provisa.core import secrets_store
from provisa.core.config_loader import (
    apply_config,
    parse_config_dict,
    parse_store_raw,
    set_product_members,
)
from provisa.core.database import Database
from provisa.core.models import Column, Table
from provisa.core.repositories import data_product as data_product_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import metadata
from provisa.core.store_config import runtime_model, store_model, with_store_model
from tests.pg_control_plane import ControlPlane, clone


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    """The sources carry no secret reference, so the load needs no org vault bound."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


async def _with_the_view_source(plane: Database) -> Database:
    """The built-in source views are registered on, which the startup seed creates."""
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="__derived__", type="postgresql")
        )
    return plane


@pytest.fixture
async def db(control_plane) -> Database:
    return await _with_the_view_source(control_plane.org())


@pytest.fixture
async def another_db(embedded_postgres, control_plane_template):
    """A second deployment's store, which the first one's export is loaded into."""
    plane: ControlPlane = clone(embedded_postgres, control_plane_template)
    yield await _with_the_view_source(plane.org())
    plane.close()


def _table(source: str, domain: str, name: str = "pets", **extra: Any) -> dict[str, Any]:
    return {
        "source_id": source,
        "domain_id": domain,
        "schema": "public",
        "table": name,
        "columns": [{"name": "id", "data_type": "integer", "visible_to": ["keeper"]}],
        **extra,
    }


def _view(domain: str, schema: str) -> dict[str, Any]:
    return _table("__derived__", domain, "pets_sample", view_sql="SELECT 1 AS id", schema=schema)


_STORE_PETS = _table("shop", "pet-store")
_CLINIC_PETS = _table("lake", "clinic")


def _raw(*tables: dict[str, Any], members: list[str], **product: Any) -> dict[str, Any]:
    return copy.deepcopy(
        {
            "sources": [
                {"id": s, "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
                for s in ("shop", "lake")
            ],
            "domains": [{"id": "pet-store"}, {"id": "clinic"}],
            "roles": [
                {
                    "id": "keeper",
                    "description": "Keeps.",
                    "capabilities": [],
                    "domain_access": ["pet-store", "clinic"],
                }
            ],
            "tables": list(tables),
            "relationships": [],
            "data_products": [
                {
                    "id": "pet_health",
                    "domain_id": "pet-store",
                    "name": "Pet Health",
                    "tables": members,
                    **product,
                }
            ],
        }
    )


async def _load(db: Database, raw: dict[str, Any]) -> None:
    async with db.acquire() as conn:
        await apply_config(parse_config_dict(raw), conn)


async def _members(db: Database) -> list[str]:
    """The product's members in the store, each by its ``source.schema.table``."""
    async with db.acquire() as conn:
        held = await data_product_repo.member_table_ids(conn, "pet_health")
        return sorted(
            f"{t['source_id']}.{t['schema_name']}.{t['table_name']}"
            for t in await table_repo.list_all(conn)
            if int(t["id"]) in held
        )


async def _exported(db: Database, raw: dict[str, Any]) -> dict[str, Any]:
    """The model written out as a configuration file, and read back as YAML."""
    async with db.acquire() as conn:
        model = await store_model(conn)
    return yaml.safe_load(yaml.safe_dump(with_store_model(raw, model)))


def _listed(cfg: dict[str, Any]) -> list[str]:
    return cfg["data_products"][0]["tables"]


# --- the configuration as it is read --------------------------------------------------------------


@pytest.mark.parametrize("order", [1, -1])
def test_another_domain_may_declare_a_table_of_a_members_name(order):
    tables = [_STORE_PETS, _CLINIC_PETS][::order]
    config = parse_config_dict(_raw(*tables, members=["pets"]))
    assert product_memberships(config) == {("shop", "public", "pets"): ("pet_health",)}


def test_a_name_only_another_domain_declares_is_refused():
    with pytest.raises(ValueError, match="'pet_health' lists table 'pets'.*'clinic'"):
        parse_config_dict(_raw(_CLINIC_PETS, members=["pets"]))


def test_another_domains_table_named_in_full_is_refused():
    with pytest.raises(ValueError, match="lists table 'lake.public.pets'.*'clinic'"):
        parse_config_dict(_raw(_STORE_PETS, _CLINIC_PETS, members=["lake.public.pets"]))


def test_a_command_of_another_domain_is_still_refused():
    """Functions and webhooks share one address space (REQ-1385), so a command's name is one
    command's wherever its domain is."""
    raw = _raw(_STORE_PETS, _CLINIC_PETS, members=["pets"], commands=["add_pet"])
    raw["functions"] = [
        {
            "name": "add_pet",
            "source_id": "lake",
            "function_name": "add_pet",
            "returns": "lake.public.pets",
            "domain_id": "clinic",
        }
    ]
    with pytest.raises(ValueError, match="'pet_health' lists command 'add_pet'.*'clinic'"):
        parse_config_dict(raw)


def test_the_addressed_export_points_at_the_member_in_the_products_domain():
    doc = address_config(_raw(_STORE_PETS, _CLINIC_PETS, members=["pets"]))
    (pointer,) = doc["data_products"][0]["$refs"]["tables"]
    assert doc["tables"][int(pointer.rsplit("/", 1)[1])]["domain_id"] == "pet-store"


# --- loaded, written out, loaded again ------------------------------------------------------------


async def test_both_are_loaded_exported_and_loaded_again(db, another_db):
    raw = _raw(_STORE_PETS, _CLINIC_PETS, members=["pets"])
    await _load(db, raw)
    assert await _members(db) == ["shop.public.pets"]

    exported = await _exported(db, raw)
    assert _listed(exported) == ["pets"]
    assert len(exported["tables"]) == 2

    await _load(another_db, exported)
    assert await _members(another_db) == ["shop.public.pets"]
    assert await _exported(another_db, raw) == exported


async def test_a_store_holding_only_another_domains_table_refuses_the_member(db):
    """The store is held to the same rule as the file: here the file declares neither."""
    await _load(db, _raw(_CLINIC_PETS, members=[]))
    async with db.acquire() as conn:
        with pytest.raises(ValueError, match="pet_health.*clinic"):
            await set_product_members(conn, parse_config_dict(_raw(members=["pets"])))


async def test_a_samples_view_is_the_one_in_the_products_domain(db, another_db):
    offer = {
        "name": "taste",
        "role_id": "keeper",
        "data_level": "sample",
        "sample_views": ["pets_sample"],
    }
    raw = _raw(
        _STORE_PETS,
        _view("clinic", "clinic_views"),
        _view("pet-store", "store_views"),
        members=["pets"],
        offers=[offer],
    )
    await _load(db, raw)
    exported = await _exported(db, raw)
    (taste,) = [o for o in exported["data_products"][0]["offers"] if o["name"] == "taste"]
    assert taste["sample_views"] == ["pets_sample"]
    await _load(another_db, exported)
    assert await _exported(another_db, raw) == exported


# --- a member the written model leaves out --------------------------------------------------------


async def _seeded_pets(db: Database) -> None:
    """A table the deployment seeds in pet-store, as the boot's registration leaves it: in the
    store, never in a file."""
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="graphql-demo", type="graphql_remote")
        )
        await table_repo.upsert(
            conn,
            Table(
                source_id="graphql-demo",
                domain_id="pet-store",
                schema_name="graphql",
                table_name="pets",
                columns=[Column(name="id", data_type="integer", visible_to=["keeper"])],
            ),
        )


async def test_a_seeded_member_whose_name_another_domain_takes_is_written_in_full(db):
    """The file leaves the seeded table out, so its bare name would read as the other domain's."""
    raw = _raw(members=[])
    await _load(db, raw)
    await _seeded_pets(db)
    await _load(db, _raw(members=["pets"]))
    assert _listed(await _exported(db, raw)) == ["pets"]

    await _load(db, _raw(_CLINIC_PETS, members=["graphql-demo.graphql.pets"]))
    exported = await _exported(db, raw)
    assert _listed(exported) == ["graphql-demo.graphql.pets"]
    await _load(db, exported)
    assert await _members(db) == ["graphql-demo.graphql.pets"]


async def test_a_seed_holds_a_seeded_member_while_another_domain_has_its_name(db):
    """The boot seeds the file before the seeded table is registered: the product waits for its
    own domain's table and never takes the other domain's."""
    await _load(db, _raw(_CLINIC_PETS, members=[]))
    waiting = parse_config_dict(_raw(members=["pets"]))
    async with db.acquire() as conn:
        await set_product_members(conn, waiting, defer_unregistered=True)
    assert await _members(db) == []
    await _seeded_pets(db)
    async with db.acquire() as conn:
        await set_product_members(conn, waiting)
    assert await _members(db) == ["graphql-demo.graphql.pets"]


@pytest.mark.parametrize("what", ["table", "source"])
async def test_a_withdrawn_member_does_not_read_as_the_other_domains_table(db, what):
    """REQ-1921: the model the process runs leaves a withdrawn table out."""
    raw = _raw(_STORE_PETS, _CLINIC_PETS, members=["pets"])
    (raw["tables"] if what == "table" else raw["sources"])[0]["withdrawn"] = True
    await _load(db, raw)
    async with db.acquire() as conn:
        running = parse_store_raw(with_store_model(raw, await runtime_model(conn), stored=True))
    assert [t.domain_id for t in running.tables] == ["clinic"]
    assert running.data_products[0].tables == ["shop.public.pets"]


def test_a_member_is_written_in_full_where_its_name_would_be_read_as_another_table():
    """No registration makes a second address in one domain (REQ-1933); a store that holds two is
    still written so that each is read back as itself."""
    from provisa.core.store_config import product_member_namer

    def row(table_id: int, source: str, domain: str, alias: str | None = None) -> dict[str, Any]:
        return {
            "id": table_id,
            "source_id": source,
            "schema_name": "public",
            "table_name": "pets",
            "alias": alias,
            "domain_id": domain,
        }

    rows = [
        row(1, "shop", "pet-store"),
        row(2, "erp", "pet-store"),
        row(3, "lake", "clinic"),
        row(4, "crm", "pet-store", alias="animals"),
    ]
    named = product_member_namer(rows, left_out=frozenset())
    assert [named(i, "pet-store") for i in (1, 2, 4)] == [
        "shop.public.pets",
        "erp.public.pets",
        "animals",
    ]
    assert named(3, "clinic") == "pets"
    # A sample's view of another domain than its product's.
    assert named(3, "pet-store") == "lake.public.pets"
    assert product_member_namer(rows, left_out=frozenset({3}))(3, "clinic") == "lake.public.pets"
