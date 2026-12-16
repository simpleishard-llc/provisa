# Copyright (c) 2026 Kenneth Stott
# Canary: 352da13b-945c-48be-a76d-6fd8604817c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1946 (amended 2026-12-12, PROSE COLUMNS ARE NATURAL LANGUAGE BY DEFAULT), REQ-2282:
registering a Salesforce object tags its prose fields ``natural_language``, whichever of the two
readers named the object: the pgwire server, which spells names as Salesforce does, or Trino,
which spells them in lower case.

The objects and their fields are the stand-in org's (tests/salesforce_double.py). The control
plane and the registration are real; the engine's column listing and the schema build are stood in
for. tests/integration/test_salesforce_prose_by_default_e2e.py runs the two real readers.
"""

# Requirements: REQ-1946, REQ-2282

from __future__ import annotations

import types
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_mutation_ops, schema_query
from provisa.api.admin.types import AvailableColumnType, ColumnInput, TableInput
from provisa.core.models import Column, Table, TagAssignment
from provisa.core.registration_tags import SOURCE, offered
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, roles, sources, table_columns, tag_assignments
from tests.salesforce_double import PROSE, SOBJECTS

TAG = "natural_language"
SCHEMA = "sf"
SPELLINGS: dict[str, Callable[[str], str]] = {"pgwire": str, "trino": str.lower}


async def _nothing(*_a: Any, **_k: Any) -> None:
    return None


@pytest.fixture(params=sorted(SPELLINGS))
async def org(request, monkeypatch, control_plane):
    """An org holding one Salesforce source; ``spell`` is how its reader spells a name."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="sf", type="salesforce", cache_ttl=300))
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(
            insert(roles).values(id="agent", capabilities=[], domain_access=["sales"])
        )

    async def _pool():
        return db

    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"sf": "salesforce"},
        "federation_engine": types.SimpleNamespace(
            name="duckdb",
            dialect="duckdb",
            engine=types.SimpleNamespace(dialect="duckdb", connectors={}, scan_connectors={}),
        ),
        "config": types.SimpleNamespace(graphql_remote=types.SimpleNamespace(max_rows=1000)),
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_get_pool", _pool)
        monkeypatch.setattr(module, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "reprovision_source_after_registration", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "_apply_mv_relationship_gate", _nothing)
    monkeypatch.setattr("provisa.dq.scan.reschedule_org_checkers", _nothing)
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)
    # What each tag asks for, the column's embedding (REQ-2282), is the mail test's to run.
    embedded: list[str] = []

    async def embedding(assignment: TagAssignment, *, assigned: bool) -> None:
        assert assigned and assignment.column_name is not None
        embedded.append(assignment.column_name)

    monkeypatch.setattr(schema_mutation, "_embedding_follows_tag", embedding)

    spell = SPELLINGS[request.param]
    fields = {spell(sobject): list(map(spell, SOBJECTS[sobject])) for sobject in SOBJECTS}

    async def listed(_source_id: str, _schema: str, table: str) -> list[AvailableColumnType]:
        return [AvailableColumnType(name=n, data_type="text", comment=None) for n in fields[table]]

    monkeypatch.setattr(schema_query, "_introspect_available_columns", listed)
    return types.SimpleNamespace(db=db, spell=spell, fields=fields, embedded=embedded)


def _info() -> Any:
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=None, active_org_id="a", role="agent")
    )
    return types.SimpleNamespace(context={"request": request})


def _prose(org: Any, sobject: str) -> set[str]:
    return {org.spell(field) for field in PROSE.get(sobject, ())}


def _model(org: Any, sobject: str) -> Table:
    table = org.spell(sobject)
    return Table(
        source_id="sf",
        domain_id="sales",
        schema_name=SCHEMA,
        table_name=table,
        columns=[Column(name=n, data_type="text", visible_to=[]) for n in org.fields[table]],
    )


async def _register(
    org: Any,
    sobject: str,
    kept: dict[str, list[str]] | None = None,
    key: str | None = None,
) -> Any:
    """``sobject`` registered by an admin, who marks ``key`` as its primary key when given."""
    table = org.spell(sobject)
    return await schema_mutation_ops.register_table(
        _info(),
        TableInput(
            source_id="sf",
            domain_id="sales",
            schema_name=SCHEMA,
            table_name=table,
            columns=[
                ColumnInput(
                    name=name,
                    data_type="text",
                    visible_to=["agent"],
                    supplied_tags=(kept or {}).get(name),
                    is_primary_key=name == key,
                )
                for name in org.fields[table]
            ],
        ),
    )


async def _tagged(org: Any, sobject: str) -> dict[str, str]:
    """Each column of the registered object tagged natural_language -> the tag's origin."""
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "sf", SCHEMA, org.spell(sobject))
        assert table_id is not None
        rows = (
            await conn.execute_core(
                select(tag_assignments.c.column_name, tag_assignments.c.tag_origin).where(
                    tag_assignments.c.base_tag_id == TAG, tag_assignments.c.table_id == table_id
                )
            )
        ).fetchall()
    return {r.column_name: r.tag_origin for r in rows}


@pytest.mark.parametrize("sobject", sorted(SOBJECTS))
async def test_registering_an_object_tags_its_prose_fields_and_no_other(org, sobject):
    result = await _register(org, sobject)
    assert result.success, result.message
    assert await _tagged(org, sobject) == dict.fromkeys(_prose(org, sobject), SOURCE)
    assert set(org.embedded) == _prose(org, sobject)


@pytest.mark.parametrize("sobject", sorted(SOBJECTS))
async def test_the_columns_offered_before_saving_show_the_tags(org, sobject):
    columns = await schema_query.resolve_available_columns_metadata(
        "sf", SCHEMA, org.spell(sobject)
    )
    assert [c.name for c in columns] == org.fields[org.spell(sobject)]
    assert {c.name: c.supplied_tags for c in columns if c.supplied_tags} == {
        name: [TAG] for name in _prose(org, sobject)
    }


async def test_a_tag_removed_before_saving_is_not_applied(org):
    subject, description = org.spell("Subject"), org.spell("Description")
    result = await _register(org, "Case", kept={subject: []})
    assert result.success, result.message
    assert await _tagged(org, "Case") == {description: SOURCE}


async def test_a_tag_removed_later_is_not_put_back_by_a_sync(org):
    assert (await _register(org, "Case")).success
    subject, description = org.spell("Subject"), org.spell("Description")
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "sf", SCHEMA, org.spell("Case"))
        key = TagAssignment(
            tag_id=TAG, object_type="column", table_id=table_id, column_name=subject
        ).object_key()
        assert await tag_repo.unassign(conn, TAG, key, "column")
        await table_repo.upsert(conn, _model(org, "Case"))
    assert await _tagged(org, "Case") == {description: SOURCE}


async def _apply(org: Any, sobject: str, key: str | None = None) -> None:
    """``sobject`` loaded from a configuration, which states ``key`` as its primary key or, with
    none given, states no key."""
    from provisa.core.config_loader import apply_config, parse_config_dict

    table = org.spell(sobject)
    config = {
        "sources": [
            {
                "id": "sf",
                "type": "salesforce",
                "base_url": "https://acme.my.salesforce.com",
                "username": "consumer-key",
                "password": "consumer-secret",
            }
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {
                "id": "agent",
                "description": "Reads the cases.",
                "capabilities": [],
                "domain_access": ["sales"],
            }
        ],
        "tables": [
            {
                "source_id": "sf",
                "domain_id": "sales",
                "schema": SCHEMA,
                "table": table,
                "columns": [
                    {
                        "name": name,
                        "data_type": "text",
                        "visible_to": ["agent"],
                        **({"is_primary_key": True} if name == key else {}),
                    }
                    for name in org.fields[table]
                ],
            }
        ],
    }

    async with org.db.acquire() as conn:
        await apply_config(parse_config_dict(config), conn)


async def test_a_configuration_tags_them_once_and_a_reapply_never_returns_a_removed_one(org):
    await _apply(org, "Case")
    subject, description = org.spell("Subject"), org.spell("Description")
    assert await _tagged(org, "Case") == {subject: SOURCE, description: SOURCE}
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "sf", SCHEMA, org.spell("Case"))
        key = TagAssignment(
            tag_id=TAG, object_type="column", table_id=table_id, column_name=subject
        ).object_key()
        assert await tag_repo.unassign(conn, TAG, key, "column")
    await _apply(org, "Case")
    assert await _tagged(org, "Case") == {description: SOURCE}


async def _key(org: Any, sobject: str) -> list[str]:
    """The registered object's primary key columns."""
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "sf", SCHEMA, org.spell(sobject))
        assert table_id is not None
        rows = await conn.execute_core(
            select(table_columns.c.column_name)
            .where(table_columns.c.table_id == table_id, table_columns.c.is_primary_key)
            .order_by(table_columns.c.id)
        )
        return [row.column_name for row in rows.fetchall()]


@pytest.mark.parametrize("sobject", sorted(SOBJECTS))
async def test_an_admin_who_marks_no_key_registers_the_object_keyed_by_its_id(org, sobject):
    result = await _register(org, sobject)
    assert result.success, result.message
    assert await _key(org, sobject) == [org.spell("Id")]


@pytest.mark.parametrize("sobject", sorted(SOBJECTS))
async def test_a_configuration_that_states_no_key_registers_the_object_keyed_by_its_id(
    org, sobject
):
    await _apply(org, sobject)
    assert await _key(org, sobject) == [org.spell("Id")]


async def test_a_key_the_registration_states_stays_the_only_one(org):
    number = org.spell("CaseNumber")
    result = await _register(org, "Case", key=number)
    assert result.success, result.message
    assert await _key(org, "Case") == [number]


async def test_a_key_the_configuration_states_stays_the_only_one(org):
    number = org.spell("CaseNumber")
    for _ in range(2):  # applied, and applied again over the registered table
        await _apply(org, "Case", key=number)
        assert await _key(org, "Case") == [number]


async def test_an_object_registered_without_its_id_has_no_key(org):
    del org.fields[org.spell("Case")][0]
    result = await _register(org, "Case")
    assert result.success, result.message
    assert await _key(org, "Case") == []


@pytest.mark.parametrize("name", ["Visit__c", "acme__Visit__c", "visit__c", "Visit__x"])
def test_the_description_of_an_object_salesforce_does_not_define_is_not_tagged(name):
    table = types.SimpleNamespace(
        table_name=name, columns=[types.SimpleNamespace(name="Description")]
    )
    assert offered("salesforce", table).columns == {}
