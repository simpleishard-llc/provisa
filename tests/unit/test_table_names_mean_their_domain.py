# Copyright (c) 2026 Kenneth Stott
# Canary: 3d0f6a8e-2c41-4b9a-8e57-91c4b2d7e6a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-014, REQ-018, REQ-1634: table names are per domain (REQ-433), so a second table may take a
name a configuration already uses. Every reference to a table -- a relationship's end, a row rule,
a tag on a row rule, an entity's grounding -- may name it ``source.schema.table``. A reference
already stored keeps meaning its table when a second one takes its name, so a configuration that
loaded before loads again; a written model names a table in full where its bare name reads as two,
and loads into an empty store as the same model. A bare name that reads as two with nothing
stored to say which is refused, naming each."""

# Requirements: REQ-014, REQ-018, REQ-1634

from __future__ import annotations

import contextlib
import copy
from contextlib import asynccontextmanager
from typing import Any

import pytest
import yaml
from sqlalchemy import insert, select

# The API layer says at import whether the deployment holds many organizations, which a secret's
# read asks; run alone, nothing else here imports it.
import provisa.api.app  # noqa: F401
from provisa.core import secrets_store
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.database import Database
from provisa.core.models import Column, EntityBlockConfig, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import rls as rls_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    sources,
    table_columns,
)
from provisa.core.store_config import store_model, with_store_model
from provisa.entities import declared, groundings, store
from provisa.entities.model import ENTITIES_DOMAIN_ID
from provisa.ossie.convert import build_ossie_model
from tests.pg_control_plane import ControlPlane, clone


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    """The sources carry no secret reference, so the load needs no org vault bound."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


@pytest.fixture
async def db(control_plane) -> Database:
    return control_plane.org()


@pytest.fixture
async def empty_db(embedded_postgres, control_plane_template):
    """A second deployment's store, which the first one's export is loaded into."""
    plane: ControlPlane = clone(embedded_postgres, control_plane_template)
    yield plane.org()
    plane.close()


def _columns(*names: str) -> list[dict[str, Any]]:
    return [{"name": n, "data_type": "integer", "visible_to": ["keeper"]} for n in names]


def _raw(**extra: Any) -> dict[str, Any]:
    """The pet store's pets and vets, a relationship from one to the other, a row rule on pets and
    a tag on that rule: each names pets by its bare name."""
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
            "tables": [
                {
                    "source_id": "shop",
                    "domain_id": "pet-store",
                    "schema": "public",
                    "table": "pets",
                    "columns": _columns("id", "vet_id"),
                },
                {
                    "source_id": "shop",
                    "domain_id": "pet-store",
                    "schema": "public",
                    "table": "vets",
                    "columns": _columns("id"),
                },
            ],
            "relationships": [
                {
                    "id": "pets-to-vets",
                    "source_table_id": "pets",
                    "target_table_id": "vets",
                    "source_column": "vet_id",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                }
            ],
            "rls_rules": [
                {
                    "table_id": "pets",
                    "role_id": "keeper",
                    "filter": "id > 0",
                    "description": "Pets with an id.",
                }
            ],
            "tags": [{"id": "reviewed", "applies_to": ["rls_rule"]}],
            "tag_assignments": [
                {
                    "tag_id": "reviewed",
                    "object_type": "rls_rule",
                    "rls_rule": {"role_id": "keeper", "table_id": "pets", "rights": ["R"]},
                }
            ],
            **extra,
        }
    )


async def _load(db: Database, raw: dict[str, Any]) -> None:
    async with db.acquire() as conn:
        await apply_config(parse_config_dict(raw), conn)


async def _clinic_pets(db: Database) -> None:
    """A second pets, in the clinic's lake: what a steward registers through the admin API."""
    async with db.acquire() as conn:
        await table_repo.upsert(
            conn,
            Table(
                source_id="lake",
                domain_id="clinic",
                schema_name="public",
                table_name="pets",
                columns=[
                    Column(name="id", data_type="integer", visible_to=["keeper"]),
                    Column(name="vet_id", data_type="integer", visible_to=["keeper"]),
                ],
            ),
        )


async def _exported(db: Database, raw: dict[str, Any]) -> dict[str, Any]:
    """The model written out as a configuration file, and read back as YAML."""
    async with db.acquire() as conn:
        model = await store_model(conn)
    return yaml.safe_load(yaml.safe_dump(with_store_model(raw, model)))


async def _references(db: Database) -> dict[str, str]:
    """What each reference is stored against, by its table's ``source.schema.table``."""
    async with db.acquire() as conn:
        full = {
            int(t["id"]): f"{t['source_id']}.{t['schema_name']}.{t['table_name']}"
            for t in await table_repo.list_all(conn)
        }
        (rel,) = await rel_repo.list_all(conn)
        (rule,) = [r for r in await rls_repo.list_all(conn) if r["role_id"] == "keeper"]
        (tag,) = [a for a in await tag_repo.list_assignments(conn) if a["tag_id"] == "reviewed"]
    return {
        "relationship source": full[int(rel["source_table_id"])],
        "relationship target": full[int(rel["target_table_id"])],
        "row rule": full[int(rule["table_id"])],
        "tagged rule": "same" if tag["rls_rule_id"] == rule["id"] else "another",
    }


def _undated(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in item.items() if k != "why"} for item in items]


_STORED = {
    "relationship source": "shop.public.pets",
    "relationship target": "shop.public.vets",
    "row rule": "shop.public.pets",
    "tagged rule": "same",
}


async def test_a_configuration_that_loaded_loads_again_once_a_second_table_takes_a_name(db):
    raw = _raw()
    await _load(db, raw)
    await _clinic_pets(db)
    await _load(db, raw)
    assert await _references(db) == _STORED


async def test_the_written_model_names_the_table_in_full_and_loads_into_an_empty_store(
    db, empty_db
):
    raw = _raw()
    await _load(db, raw)
    await _clinic_pets(db)
    exported = await _exported(db, raw)
    (rel,) = exported["relationships"]
    assert (rel["source_table_id"], rel["target_table_id"]) == ("shop.public.pets", "vets")
    (rule,) = [r for r in exported["rls_rules"] if r["role_id"] == "keeper"]
    assert rule["table_id"] == "shop.public.pets"
    (tag,) = [a for a in exported["tag_assignments"] if a["tag_id"] == "reviewed"]
    assert tag["rls_rule"]["table_id"] == "shop.public.pets"

    await _load(empty_db, exported)
    assert await _references(empty_db) == _STORED
    again = await _exported(empty_db, raw)
    assert again["relationships"] == exported["relationships"]
    # Who decided a rule or a tag, and when, is the load's own.
    for section in ("rls_rules", "tag_assignments"):
        assert _undated(again[section]) == _undated(exported[section])


async def test_a_new_reference_by_a_name_two_tables_answer_is_refused_naming_each(db):
    await _load(db, _raw())
    await _clinic_pets(db)
    raw = _raw()
    raw["relationships"][0]["id"] = "pets-to-their-vets"
    with pytest.raises(
        ValueError, match=r"'pets-to-their-vets'.*shop\.public\.pets, lake\.public\.pets"
    ):
        await _load(db, raw)
    raw = _raw()
    raw["rls_rules"][0]["rights"] = ["R", "U"]
    raw["tag_assignments"] = []
    with pytest.raises(
        ValueError, match=r"'pets' reads as 2 tables: shop\.public\.pets, lake\.public\.pets"
    ):
        await _load(db, raw)


async def test_a_reference_named_in_full_takes_that_table(db):
    await _load(db, _raw())
    await _clinic_pets(db)
    raw = _raw()
    raw["relationships"][0].update(id="clinic-pets-to-vets", source_table_id="lake.public.pets")
    await _load(db, raw)
    async with db.acquire() as conn:
        held = await rel_repo.get(conn, "clinic-pets-to-vets")
        found = await table_repo.find_by_table_name(conn, "lake.public.pets")
    assert held is not None and found is not None
    assert held["source_table_id"] == found["id"] and found["domain_id"] == "clinic"


def test_the_bare_name_is_kept_where_it_is_unique():
    from provisa.core.store_config import table_namer

    rows = [
        {"id": 1, "source_id": "shop", "schema_name": "public", "table_name": "pets"},
        {"id": 2, "source_id": "lake", "schema_name": "public", "table_name": "pets"},
        {"id": 3, "source_id": "lake", "schema_name": "public", "table_name": "pets_v2"},
        {"id": 4, "source_id": "shop", "schema_name": "public", "table_name": "vets"},
    ]
    rows[2]["alias"] = "animals"
    assert table_namer(rows) == {
        1: "shop.public.pets",
        2: "lake.public.pets",
        3: "animals",
        4: "vets",
    }


def test_an_ossie_document_names_each_of_two_datasets_of_one_name_in_full():
    raw = _raw()
    raw["tables"].append({**raw["tables"][0], "source_id": "lake", "domain_id": "clinic"})
    raw["relationships"][0]["source_table_id"] = "shop.public.pets"
    raw["rls_rules"][0]["table_id"] = "shop.public.pets"
    raw["tag_assignments"][0]["rls_rule"]["table_id"] = "shop.public.pets"
    doc = build_ossie_model(parse_config_dict(raw))
    assert sorted(d["name"] for d in doc["datasets"]) == [
        "lake.public.pets",
        "shop.public.pets",
        "vets",
    ]
    (rel,) = doc["relationships"]
    assert (rel["from"], rel["to"]) == ("shop.public.pets", "vets")


# --- an entity's groundings -----------------------------------------------------------------------


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


async def _customers(conn, source: str, domain: str) -> int:
    """A registered table customers, keyed by customer_ref, with a customer_name."""
    for table, key in ((sources, source), (domains, domain)):
        if (await conn.execute_core(select(table.c.id).where(table.c.id == key))).first() is None:
            values = {"id": key, "type": "postgresql"} if table is sources else {"id": key}
            await conn.execute_core(insert(table).values(**values))
    table_id = await conn.insert_returning(
        registered_tables,
        {
            "source_id": source,
            "domain_id": domain,
            "schema_name": "public",
            "table_name": "customers",
        },
        returning="id",
    )
    for name in ("customer_ref", "customer_name"):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                column_name=name,
                data_type="varchar",
                is_primary_key=name == "customer_ref",
            )
        )
    return table_id


async def _customer_entity(conn) -> tuple[int, int]:
    """The customer entity, its name grounded on crm's customers."""
    term = await glossary_repo.create_abstract_term(
        conn, "customer", definition="A customer", domains={ENTITIES_DOMAIN_ID}
    )
    table_id = await _customers(conn, "pg", "crm")
    await conn.execute_core(
        insert(glossary_term_refs).values(
            term_id=term, table_id=table_id, column_name="customer_name"
        )
    )
    await groundings.confirm_role(
        conn, table_id, "customer_name", role="name", key_space=None, by="steward"
    )
    await store.create_entity(conn, term, normalization={}, by="steward")
    return term, table_id


_DECLARED = EntityBlockConfig.model_validate(
    {"groundings": [{"table": "customers", "column": "customer_name", "role": "name"}]}
)


async def test_an_entitys_grounding_keeps_its_table_once_a_second_takes_its_name(control_plane):
    async with _conn(control_plane) as conn:
        term, crm = await _customer_entity(conn)
        await _customers(conn, "lake", "sales")
        assert await declared.declare(conn, "customer", _DECLARED) == "customer"
        from provisa.core.store_config import table_namer

        tables = await table_repo.list_all(conn)
        block = (await declared.declared(conn, table_namer(tables)))[term]
    assert [(g["table"], g["column"]) for g in block["groundings"]] == [
        ("pg.public.customers", "customer_name")
    ]


async def test_an_entity_grounding_a_name_two_tables_answer_is_refused_naming_each(
    control_plane,
):
    async with _conn(control_plane) as conn:
        await _customers(conn, "pg", "crm")
        await _customers(conn, "lake", "sales")
        await glossary_repo.create_abstract_term(
            conn, "client", definition="A client", domains={ENTITIES_DOMAIN_ID}
        )
        with pytest.raises(
            declared.EntityDeclarationRefused,
            match=r"'customers' reads as 2 tables: pg\.public\.customers, lake\.public\.customers",
        ):
            await declared.declare(conn, "client", _DECLARED)
