# Copyright (c) 2026 Kenneth Stott
# Canary: a74178b1-91a4-4586-be71-3404d86018d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1954 (amended 2026-12-12, PROSE COLUMNS ARE NATURAL LANGUAGE BY DEFAULT), REQ-2282:
registering a ServiceNow table tags its prose columns ``natural_language``, so its records are
found by meaning with no further step.

The connector runs against its test double: the adapter's column list, answered as the source's
server answers it. The control plane is a real one, and so are the registration, the embedding
store (an embedded DuckDB file) and the refresh. Stood in for: the embedding model, the schema
build and the source's server.
"""

# Requirements: REQ-1954, REQ-2282, REQ-427

from __future__ import annotations

import contextlib
import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import introspect, schema_mutation, schema_mutation_ops
from provisa.api.admin.types import ColumnInput, TableInput
from provisa.core.models import Column, Source, SourceType, Table, TagAssignment
from provisa.core.registration_tags import SOURCE, offered
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, roles, sources, table_columns
from provisa.federation import pgwire_replica as pr
from provisa.federation.servicenow import PROSE as PROSE_LIST
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_mail_prose_by_default import Engine, _companions, _info, _nothing, _prose

PROSE = "natural_language"
SCHEMA = "snow_ops"
TEXT = "character varying"

#: The adapter's column list: ``(column_name, data_type)`` of each table, each type as the adapter
#: names it (``ListingTables``: a string, html or journal field is ``character varying``).
COLUMNS: dict[str, list[tuple[str, str]]] = {
    "incident": [
        ("sys_id", TEXT),
        ("number", TEXT),
        ("short_description", TEXT),
        ("description", TEXT),
        ("close_notes", TEXT),
        ("category", TEXT),
        ("priority", "integer"),
        ("active", "boolean"),
        ("opened_at", "timestamp without time zone"),
    ],
    "kb_knowledge": [
        ("sys_id", TEXT),
        ("number", TEXT),
        ("short_description", TEXT),
        ("text", TEXT),
        ("topic", TEXT),
    ],
    "sys_journal_field": [
        ("sys_id", TEXT),
        ("element", TEXT),
        ("element_id", TEXT),
        ("name", TEXT),
        ("value", TEXT),
    ],
    # Names the list gives to another table, and a listed name on a column that holds no text.
    "u_reading": [
        ("sys_id", TEXT),
        ("text", TEXT),
        ("value", TEXT),
        ("u_notes", TEXT),
        ("description", "integer"),
    ],
    "sys_user_grmember": [("sys_id", TEXT), ("user", TEXT), ("group", TEXT)],
}

TAGGED: dict[str, set[str]] = {
    "incident": {"short_description", "description", "close_notes"},
    "kb_knowledge": {"short_description", "text"},
    "sys_journal_field": {"value"},
    "u_reading": set(),
    "sys_user_grmember": set(),
}


def _supplied(table: str) -> dict[tuple[str, str], str]:
    return {(column, PROSE): SOURCE for column in TAGGED[table]}


@pytest.fixture
async def org(monkeypatch, control_plane, tmp_path):
    """An org holding one ServiceNow source, its admin mutations bound to it."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(id="snow-ops", type="servicenow", cache_ttl=300)
        )
        await conn.execute_core(insert(domains).values(id="support"))
        await conn.execute_core(
            insert(roles).values(id="agent", capabilities=[], domain_access=["support"])
        )

    async def _pool():
        return db

    engine = Engine(str(tmp_path / "store.duckdb"))
    config = types.SimpleNamespace(graphql_remote=types.SimpleNamespace(max_rows=1000))
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"snow-ops": "servicenow"},
        "federation_engine": engine,
        "config": config,
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_get_pool", _pool)
        monkeypatch.setattr(module, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "reprovision_source_after_registration", _nothing)
    monkeypatch.setattr("provisa.dq.scan.reschedule_org_checkers", _nothing)
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)
    monkeypatch.setattr(schema_mutation_ops, "_apply_mv_relationship_gate", _nothing)
    monkeypatch.setattr("provisa.vector.text_runtime.start", lambda _state, _table: None)
    serve_every_column(monkeypatch)

    async def stored(_source_id):
        return Source(
            id="snow-ops",
            type=SourceType.servicenow,
            base_url="https://acme.service-now.com",
            username="admin",
            password="pw",
        )

    async def answered(_source, statement):
        (table,) = [t for t in COLUMNS if f"table_name = '{t}'" in statement]
        assert "_servicenow_columns" in statement
        return list(COLUMNS[table])

    monkeypatch.setattr(introspect, "_adapter_source", stored)
    monkeypatch.setattr(introspect, "_adapter_bound", contextlib.nullcontext)
    monkeypatch.setattr(pr, "_read_information_schema", answered)
    return types.SimpleNamespace(db=db, engine=engine)


async def _register(
    table: str, kept: dict[str, list[str]] | None = None, key: str | None = None
) -> Any:
    """``table`` registered with every column the adapter lists, each type left for the
    registration to read from the source, ``key`` marked as its primary key when given."""
    result = await schema_mutation_ops.register_table(
        _info(),
        TableInput(
            source_id="snow-ops",
            domain_id="support",
            schema_name=SCHEMA,
            table_name=table,
            columns=[
                ColumnInput(
                    name=name,
                    visible_to=["agent"],
                    supplied_tags=(kept or {}).get(name),
                    is_primary_key=name == key,
                )
                for name, _ in COLUMNS[table]
            ],
        ),
    )
    assert result.success, result.message
    return result


def _model(table: str) -> Table:
    return Table(
        source_id="snow-ops",
        domain_id="support",
        schema_name=SCHEMA,
        table_name=table,
        columns=[
            Column(name=name, data_type=data_type, visible_to=[])
            for name, data_type in COLUMNS[table]
        ],
    )


async def _table_id(conn, table: str) -> int:
    table_id = await tag_repo.resolve_table_id(conn, "snow-ops", SCHEMA, table)
    assert table_id is not None
    return table_id


@pytest.mark.parametrize("table", list(COLUMNS))
async def test_registering_a_table_tags_the_prose_columns_it_has_and_no_other(org, table):
    await _register(table)
    assert await _prose(org.db) == _supplied(table)
    assert await _companions() == sorted(TAGGED[table])


@pytest.mark.parametrize("table", list(COLUMNS))
async def test_the_columns_offered_before_saving_show_the_tags(org, table):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    columns = await resolve_available_columns_metadata("snow-ops", SCHEMA, table)
    assert [c.name for c in columns] == [name for name, _ in COLUMNS[table]]
    assert {c.name: c.supplied_tags for c in columns if c.supplied_tags} == {
        column: [PROSE] for column in TAGGED[table]
    }


async def test_a_tag_removed_before_saving_is_not_applied_and_does_not_return(org):
    left = {("short_description", PROSE): SOURCE, ("description", PROSE): SOURCE}
    await _register("incident", kept={"close_notes": []})
    assert await _prose(org.db) == left
    async with org.db.acquire() as conn:  # saved again, as a sync does
        await table_repo.upsert(conn, _model("incident"))
    assert await _prose(org.db) == left


def _config(table: str, *, typed: bool, key: str | None) -> dict:
    columns = [
        {
            "name": name,
            "visible_to": ["agent"],
            **({"data_type": kind} if typed else {}),
            **({"is_primary_key": True} if name == key else {}),
        }
        for name, kind in COLUMNS[table]
    ]
    return {
        "sources": [
            {
                "id": "snow-ops",
                "type": "servicenow",
                "base_url": "https://acme.service-now.com",
                "username": "admin",
                "password": "${env:SNOW_TEST_SECRET}",
            }
        ],
        "domains": [{"id": "support"}],
        "roles": [
            {
                "id": "agent",
                "description": "Reads the incidents.",
                "capabilities": [],
                "domain_access": ["support"],
            }
        ],
        "tables": [
            {
                "source_id": "snow-ops",
                "domain_id": "support",
                "schema": SCHEMA,
                "table": table,
                "cache_ttl": 300,
                "columns": columns,
            }
        ],
    }


async def _apply(
    db, monkeypatch, table: str, *, typed: bool = True, key: str | None = None
) -> None:
    """``table`` loaded from a configuration, which states ``key`` as its primary key or, with
    none given, states no key."""
    from provisa.core.config_loader import apply_config, parse_config_dict

    monkeypatch.setenv("SNOW_TEST_SECRET", "pw")
    async with db.acquire() as conn:
        await apply_config(parse_config_dict(_config(table, typed=typed, key=key)), conn)


async def _key(db, table: str) -> list[str]:
    """The registered table's primary key columns."""
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(table_columns.c.column_name).where(
                table_columns.c.table_id == await _table_id(conn, table),
                table_columns.c.is_primary_key,
            )
        )
        return [row.column_name for row in rows.fetchall()]


@pytest.mark.parametrize("table", list(COLUMNS))
async def test_a_configuration_that_states_no_key_registers_the_record_key(org, monkeypatch, table):
    await _apply(org.db, monkeypatch, table)
    assert await _key(org.db, table) == ["sys_id"]


async def test_a_key_the_registration_states_stays_the_only_one(org):
    await _register("incident", key="number")
    assert await _key(org.db, "incident") == ["number"]


async def test_a_key_the_configuration_states_stays_the_only_one(org, monkeypatch):
    for _ in range(2):  # applied, and applied again over the registered table
        await _apply(org.db, monkeypatch, "incident", key="number")
        assert await _key(org.db, "incident") == ["number"]


async def test_a_configuration_tags_them_once_and_a_reapply_never_returns_a_removed_one(
    org, monkeypatch
):
    await _apply(org.db, monkeypatch, "incident")
    assert await _prose(org.db) == _supplied("incident")
    async with org.db.acquire() as conn:
        key = TagAssignment(
            tag_id=PROSE,
            object_type="column",
            table_id=await _table_id(conn, "incident"),
            column_name="description",
        ).object_key()
        assert await tag_repo.unassign(conn, PROSE, key, "column")
    for typed in (True, False):  # a registered column keeps its type when the file leaves it out
        await _apply(org.db, monkeypatch, "incident", typed=typed)
        assert await _prose(org.db) == {
            ("short_description", PROSE): SOURCE,
            ("close_notes", PROSE): SOURCE,
        }


def test_the_columns_are_named_in_one_list():
    assert {table: set(names) for table, names in PROSE_LIST.items()} == {
        "*": {"short_description", "description", "close_notes"},
        "kb_knowledge": {"text"},
        "sys_journal_field": {"value"},
    }
    for table in COLUMNS:
        assert set(offered("servicenow", _model(table)).columns) == TAGGED[table], table


@pytest.mark.parametrize("by", ["admin", "configuration"])
async def test_a_registered_tables_prose_is_embedded_with_no_further_step(org, monkeypatch, by):
    """Its rows are told apart by the key every ServiceNow record has, which no one marked,
    whether an admin registered the table or a configuration did."""
    from provisa.api.mcp import tools
    from provisa.vector import providers, text_runtime
    from provisa.vector.registry import VectorModel

    async def model(_state):
        return VectorModel(id="stub-2d", provider="openai", dimensions=2)

    class Provider:
        async def embed(self, texts, _model):
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(tools, "enabled_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda _name: Provider())

    if by == "admin":
        await _register("sys_journal_field")
    else:
        await _apply(org.db, monkeypatch, "sys_journal_field")
    assert await _key(org.db, "sys_journal_field") == ["sys_id"]

    run = org.engine.broker.execute
    run(f'CREATE SCHEMA IF NOT EXISTS mat_store."{SCHEMA}"')
    run(
        f'CREATE TABLE mat_store."{SCHEMA}"."sys_journal_field" '
        '("sys_id" TEXT, "element" TEXT, "element_id" TEXT, "name" TEXT, "value" TEXT)'
    )
    run(
        f'INSERT INTO mat_store."{SCHEMA}"."sys_journal_field" VALUES '
        "('j1', 'comments', 'i1', 'incident', 'The courier never came'), "
        "('j2', 'work_notes', 'i1', 'incident', 'Called the depot, parcel found')"
    )
    counts = await text_runtime.refresh_all(appmod.state)
    assert (counts["columns"], counts["keyless"], counts["embedded"]) == (1, 0, 2)
