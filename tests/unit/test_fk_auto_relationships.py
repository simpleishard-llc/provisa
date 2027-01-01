# Copyright (c) 2026 Kenneth Stott
# Canary: 067e93a0-5f51-4d70-b1c8-d24e0c66c693
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2400 (4): relationships are created from declared foreign keys as soon as the tables on
both sides are registered, with the cardinality the key implies (many-to-one from the key's side,
one-to-many back) and no step to accept them -- whichever of the two tables is registered second,
for every source kind whose keys are read (``declared_keys``), and for the tables a configuration
declares as for those registered in the admin UI. A key a relationship already joins is left as
it is. On a real model store (SQLite)."""

# Requirements: REQ-2400

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, insert, select

from provisa.api import startup_seed
from provisa.core import schema_org as so
from provisa.core.database import Database, create_engine_from_url
from provisa.discovery import fk_introspect
from provisa.discovery.declared_keys import DeclaredKeys, ForeignKey
from tests.unit.test_relationship_name_disambiguation import _TABLES
from tests.bound_statements import Handed

_ORDERS, _USERS = 1, 2


async def _store(
    tmp_path, source_type: str, *, buyer_unique: bool = False, users_domain: str = "shop"
) -> Database:
    db = Database(create_engine_from_url(f"sqlite+pysqlite:///{tmp_path / 'store.db'}"), name="fk")
    with db.engine.begin() as conn:
        so.metadata.create_all(conn, tables=[so.metadata.tables[n] for n in _TABLES])
    async with db.acquire() as conn:
        await conn.execute_core(insert(so.sources).values(id="src", type=source_type))
        for domain in sorted({"shop", users_domain}):
            await conn.execute_core(insert(so.domains).values(id=domain))
        for tid, name, domain, columns in (
            (_ORDERS, "orders", "shop", ("id", "buyer_id")),
            (_USERS, "users", users_domain, ("id", "name")),
        ):
            await conn.execute_core(
                insert(so.registered_tables).values(
                    id=tid, source_id="src", domain_id=domain, schema_name="s", table_name=name
                )
            )
            for col in columns:
                await conn.execute_core(
                    insert(so.table_columns).values(
                        table_id=tid,
                        domain_id=domain,
                        column_name=col,
                        data_type="integer",
                        is_primary_key=col == "id",
                        # The source declares a unique key on orders.buyer_id: one order a buyer.
                        is_alternate_key=buyer_unique and col == "buyer_id",
                    )
                )
    return db


class _Pools(Handed):
    def has(self, source_id: str) -> bool:
        return source_id == "src"


def _keys_declared_on_orders(monkeypatch) -> list[str]:
    """The source declares one key, orders.buyer_id -> users.id; the tables read are recorded."""
    read: list[str] = []

    async def _declared(_pool, _kind, _source_id, _schema, table):
        read.append(table)
        if table == "orders":
            return DeclaredKeys(foreign=(ForeignKey(("buyer_id",), "users", ("id",)),))
        return DeclaredKeys()

    monkeypatch.setattr(fk_introspect, "declared_keys", _declared)
    return read


async def _relationships(db: Database) -> list[dict]:
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(so.relationships))).fetchall()
    return [dict(r._mapping) for r in rows]


def _shape(rows: list[dict]) -> set[tuple]:
    return {
        (
            r["source_table_id"],
            r["source_column"],
            r["target_table_id"],
            r["target_column"],
            r["cardinality"],
        )
        for r in rows
    }


_BOTH_WAYS = {
    (_ORDERS, "buyer_id", _USERS, "id", "many-to-one"),
    (_USERS, "id", _ORDERS, "buyer_id", "one-to-many"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mysql", "sqlserver", "sqlite", "duckdb"])
@pytest.mark.parametrize("registered", ["orders", "users"])
async def test_a_key_is_tracked_both_ways_whichever_table_is_registered_second(
    tmp_path, monkeypatch, kind, registered
):
    db = await _store(tmp_path, kind)
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), kind, "src", "s", registered, conn
        )
    assert created == 2
    assert _shape(await _relationships(db)) == _BOTH_WAYS


@pytest.mark.asyncio
async def test_a_key_that_is_not_unique_is_many_to_one_and_one_to_many_back(tmp_path, monkeypatch):
    db = await _store(tmp_path, "mysql")
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", "orders", conn
        )
    rows = await _relationships(db)
    assert _shape(rows) == _BOTH_WAYS
    by_card = {r["cardinality"]: r for r in rows}
    assert by_card["one-to-many"]["alias"] == "orders"  # an array
    for r in rows:
        assert r["relation_kind"] is not None and r["relation_kind_confirmed"] is False


@pytest.mark.asyncio
async def test_a_key_covered_by_a_unique_key_is_one_to_one_both_ways(tmp_path, monkeypatch):
    db = await _store(tmp_path, "mysql", buyer_unique=True)
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        assert (
            await fk_introspect.auto_register_fk_relationships(
                _Pools(), "mysql", "src", "s", "users", conn
            )
            == 2
        )
    rows = await _relationships(db)
    assert _shape(rows) == {
        (_ORDERS, "buyer_id", _USERS, "id", "one-to-one"),
        (_USERS, "id", _ORDERS, "buyer_id", "one-to-one"),
    }
    for r in rows:
        assert r["relation_kind"] == "identity" and r["relation_kind_confirmed"] is False


@pytest.mark.asyncio
async def test_a_key_a_relationship_already_joins_is_left_as_it_is(tmp_path, monkeypatch):
    db = await _store(tmp_path, "mysql")
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        # Declared the other way round, under a name of its own.
        await conn.execute_core(
            insert(so.relationships).values(
                id="customer-orders",
                source_table_id=_USERS,
                target_table_id=_ORDERS,
                source_column="id",
                target_column="buyer_id",
                cardinality="one-to-many",
                relation_kind="related",
            )
        )
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", "orders", conn
        )
    assert created == 0
    assert [r["id"] for r in await _relationships(db)] == ["customer-orders"]


@pytest.mark.asyncio
async def test_a_key_a_junction_relationship_joins_is_left_as_it_is(tmp_path, monkeypatch):
    """orders is the junction of a declared users-to-users relationship whose start key is
    orders.buyer_id: the source's key on that column is the junction's, so no relationship of its
    own is tracked (a Cypher DETACH DELETE of a user would otherwise meet a foreign-key
    relationship it must refuse, REQ-2176)."""
    db = await _store(tmp_path, "mysql")
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(so.relationships).values(
                id="users-orders-users",
                alias="BUYS_FROM",
                source_table_id=_USERS,
                target_table_id=_USERS,
                source_column="id",
                target_column="id",
                cardinality="one-to-many",
                relation_kind="related",
                via_table_id=_ORDERS,
                via_source_column="buyer_id",
                via_target_column="seller_id",
                via_label_source="fixed",
            )
        )
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", "orders", conn
        )
    assert created == 0
    assert [r["id"] for r in await _relationships(db)] == ["users-orders-users"]


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", ["orders", "users"])
@pytest.mark.parametrize("table_id, column", [(_ORDERS, "buyer_id"), (_USERS, "id")])
async def test_a_key_on_a_column_the_model_does_not_have_waits_for_the_column(
    tmp_path, monkeypatch, registered, table_id, column
):
    """A table may be registered with some of its source's columns. A relationship on a column
    the model does not have joins on one no read of the table serves, so every traversal of it
    failed at the source ("column a.product_id does not exist"). The key is tracked when its
    table is saved with the column."""
    db = await _store(tmp_path, "mysql")
    _keys_declared_on_orders(monkeypatch)
    missing = (so.table_columns.c.table_id == table_id) & (so.table_columns.c.column_name == column)
    async with db.acquire() as conn:
        await conn.execute_core(delete(so.table_columns).where(missing))
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", registered, conn
        )
    assert created == 0
    assert await _relationships(db) == []

    async with db.acquire() as conn:
        await conn.execute_core(
            insert(so.table_columns).values(
                table_id=table_id,
                domain_id="shop",
                column_name=column,
                data_type="integer",
                is_primary_key=column == "id",
            )
        )
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", registered, conn
        )
    assert created == 2
    assert _shape(await _relationships(db)) == _BOTH_WAYS


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", ["orders", "users"])
async def test_a_key_between_two_domains_is_not_tracked(tmp_path, monkeypatch, registered):
    """REQ-440, REQ-444: a registered relationship is what lets a role out of its domains, so the
    source's key into another domain registers none by itself: a person does."""
    db = await _store(tmp_path, "mysql", users_domain="people")
    _keys_declared_on_orders(monkeypatch)
    async with db.acquire() as conn:
        created = await fk_introspect.auto_register_fk_relationships(
            _Pools(), "mysql", "src", "s", registered, conn
        )
    assert created == 0
    assert await _relationships(db) == []


def _config(*tables: str) -> Any:
    return SimpleNamespace(
        sources=[SimpleNamespace(id="src", type=SimpleNamespace(value="mysql"))],
        tables=[SimpleNamespace(source_id="src", schema_name="s", table_name=t) for t in tables],
        naming=SimpleNamespace(hasura_v2_relationship_style=False),
    )


@pytest.mark.asyncio
async def test_the_tables_a_configuration_declares_get_their_keys_relationships(
    tmp_path, monkeypatch
):
    db = await _store(tmp_path, "mysql")
    _keys_declared_on_orders(monkeypatch)
    monkeypatch.setattr(startup_seed, "state", SimpleNamespace(model_db=db, source_pools=_Pools()))
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: True)

    assert await startup_seed._track_config_foreign_keys(_config("orders", "users")) == 2
    assert _shape(await _relationships(db)) == _BOTH_WAYS
    # Applied again, the configuration adds nothing.
    assert await startup_seed._track_config_foreign_keys(_config("orders", "users")) == 0


@pytest.mark.asyncio
async def test_a_configuration_tracks_no_key_between_two_domains(tmp_path, monkeypatch):
    db = await _store(tmp_path, "mysql", users_domain="people")
    _keys_declared_on_orders(monkeypatch)
    monkeypatch.setattr(startup_seed, "state", SimpleNamespace(model_db=db, source_pools=_Pools()))
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: True)

    assert await startup_seed._track_config_foreign_keys(_config("orders", "users")) == 0
    assert await _relationships(db) == []


@pytest.mark.asyncio
async def test_a_configuration_tracks_no_keys_with_the_setting_off(tmp_path, monkeypatch):
    db = await _store(tmp_path, "mysql")
    read = _keys_declared_on_orders(monkeypatch)
    monkeypatch.setattr(startup_seed, "state", SimpleNamespace(model_db=db, source_pools=_Pools()))
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)

    assert await startup_seed._track_config_foreign_keys(_config("orders", "users")) == 0
    assert read == [] and await _relationships(db) == []


def test_keys_are_tracked_by_default():
    from provisa.core.settings_catalog import DECLARED

    (setting,) = [s for s in DECLARED if s.key == "relationships.auto_track_fk"]
    assert setting.default is True


@pytest.mark.asyncio
async def test_a_start_reads_each_tables_keys_once(tmp_path, monkeypatch):
    """Issue #428: a start over a few hundred tables of one source reads each table's declared
    keys once, not every other table's keys again for each table (300 tables made ~90,000
    catalog reads, and the start took minutes)."""
    db = await _store(tmp_path, "sqlite")
    extra = [f"t{i:03d}" for i in range(298)]
    async with db.acquire() as conn:
        for offset, name in enumerate(extra, start=_USERS + 1):
            await conn.execute_core(
                insert(so.registered_tables).values(
                    id=offset, source_id="src", domain_id="shop", schema_name="s", table_name=name
                )
            )
    read = _keys_declared_on_orders(monkeypatch)
    monkeypatch.setattr(startup_seed, "state", SimpleNamespace(model_db=db, source_pools=_Pools()))
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: True)

    tables = ["orders", "users", *extra]
    assert await startup_seed._track_config_foreign_keys(_config(*tables)) == 2
    assert _shape(await _relationships(db)) == _BOTH_WAYS
    assert sorted(read) == sorted(tables)
