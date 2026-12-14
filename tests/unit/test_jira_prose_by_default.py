# Copyright (c) 2026 Kenneth Stott
# Canary: 257025ff-ad9f-4887-b6f8-82d95c3c2b8f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2069 (amended 2026-12-12, PROSE COLUMNS ARE NATURAL LANGUAGE BY DEFAULT), REQ-2282:
registering a Jira form tags the columns that read Jira's own summary, description and environment
fields ``natural_language``, known by their field id and not by the column's name.

The Jira site is the adapter's form and field lists, answered by a stand-in for its server: a site
in German, where the description field is not named description and a custom field is. The control
plane, the registration and the embedding store (an embedded DuckDB file) are real; the schema
build and the org's vault are stood in for.
"""

# Requirements: REQ-2069, REQ-2282

from __future__ import annotations

import contextlib
import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.api.admin.types import ColumnInput, TableInput
from provisa.core.models import Column, Source, SourceType, Table, TagAssignment
from provisa.core.registration_tags import SOURCE, TagNotSupplied, offered
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    registered_tables,
    roles,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.federation import jira
from provisa.federation import pgwire_replica as pr
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_mail_prose_by_default import Engine

PROSE = "natural_language"
TEXT = "character varying"

#: The form's fields as the adapter lists them: field id, field name, column, type, required,
#: read only.
FIELDS = [
    ("summary", "Zusammenfassung", "summary", TEXT, 1, 0),
    ("description", "Beschreibung", "beschreibung", TEXT, 0, 0),
    ("environment", "Umgebung", "umgebung", TEXT, 0, 0),
    ("customfield_10050", "Description", "description", TEXT, 0, 0),
    ("priority", "Priorit\u00e4t", "priorit_t", TEXT, 0, 0),
]
COLUMNS = [*jira.FIXED_COLUMNS, "beschreibung", "umgebung", "description", "priorit_t"]
TAGGED = {"summary": SOURCE, "beschreibung": SOURCE, "umgebung": SOURCE}


async def _nothing(*_a, **_k):
    return None


@pytest.fixture
async def org(monkeypatch, control_plane, tmp_path):
    """An org holding one Jira source, its admin mutations bound to it."""
    source = Source(
        id="tickets",
        type=SourceType.jira,
        base_url="https://acme.atlassian.net",
        username="ada@acme.example",
        password="atl-token",
    )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="tickets", type="jira", cache_ttl=300))
        await conn.execute_core(insert(domains).values(id="support"))
        await conn.execute_core(
            insert(roles).values(id="agent", capabilities=[], domain_access=["support"])
        )

    async def _pool():
        return db

    async def _served(_source, statement):
        if "_jira_forms" in statement:
            return [("KAN", "Incident", "incident")]
        assert "project_key = 'KAN' AND issue_type = 'Incident'" in statement
        return FIELDS

    monkeypatch.setattr(pr, "_read_information_schema", _served)
    monkeypatch.setattr("provisa.api.admin.introspect._adapter_bound", contextlib.nullcontext)
    config = types.SimpleNamespace(
        graphql_remote=types.SimpleNamespace(max_rows=1000), sources=[source]
    )
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"tickets": "jira"},
        "federation_engine": Engine(str(tmp_path / "store.duckdb")),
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
    return types.SimpleNamespace(db=db)


def _info() -> Any:
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=None, active_org_id="a", role="agent")
    )
    return types.SimpleNamespace(context={"request": request})


async def _register(
    names: list[str] = COLUMNS,
    kept: dict[str, list[str]] | None = None,
    key: str | None = None,
    **settings,
) -> Any:
    """Registered as an agent's tool does it: the form and its columns by name alone, ``key``
    marked as its primary key when given."""
    return await schema_mutation_ops.register_table(
        _info(),
        TableInput(
            source_id="tickets",
            domain_id="support",
            schema_name="tickets",
            table_name="incident",
            columns=[
                ColumnInput(
                    name=name,
                    data_type="timestamp" if name in ("created", "updated") else "varchar",
                    visible_to=["agent"],
                    supplied_tags=(kept or {}).get(name),
                    is_primary_key=name == key,
                )
                for name in names
            ],
            **settings,
        ),
    )


def _form(columns: dict[str, str | None], table: str = "incident") -> Table:
    """A form of ``columns``: each name and the field its path names."""
    return Table(
        source_id="tickets",
        domain_id="support",
        schema_name="tickets",
        table_name=table,
        arguments={"project": "KAN", "issue_type": "Incident"},
        columns=[
            Column(name=name, data_type="varchar", visible_to=[], path=path)
            for name, path in columns.items()
        ],
    )


async def _prose(db) -> dict[str, str]:
    """Each column tagged natural_language -> the tag's origin."""
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(tag_assignments.c.column_name, tag_assignments.c.tag_origin).where(
                    tag_assignments.c.base_tag_id == PROSE
                )
            )
        ).fetchall()
    return {r.column_name: r.tag_origin for r in rows}


async def _key(db) -> list[str]:
    """The registered form's primary key columns."""
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(table_columns.c.column_name).where(table_columns.c.is_primary_key)
        )
        return [row.column_name for row in rows.fetchall()]


async def _untag(db, column: str) -> None:
    async with db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "tickets", "tickets", "incident")
        key = TagAssignment(
            tag_id=PROSE, object_type="column", table_id=table_id, column_name=column
        ).object_key()
        assert await tag_repo.unassign(conn, PROSE, key, "column")


def test_the_columns_that_read_a_prose_field_are_supplied_the_tag_by_field_not_by_name():
    form = _form(
        {
            "key": None,
            "summary": None,
            "title": "summary",  # the summary again, under a name of its own
            "what_happened": "description",
            "environment": None,  # no path: it reads the field of its own name
            "description": "customfield_10050",  # a custom field that is only named so
            "notes": "customfield_10060",
            "status": None,
        }
    )
    assert offered("jira", form).columns == {
        "summary": (PROSE,),
        "title": (PROSE,),
        "what_happened": (PROSE,),
        "environment": (PROSE,),
    }


def test_a_fixed_column_reads_its_own_field_whatever_its_path_says():
    assert offered("jira", _form({"status": "description"})).columns == {}


def test_the_links_table_takes_no_tag():
    links = _form(
        {"link_id": None, "link_type": None, "outward_key": None, "inward_key": None},
        jira.LINKS_TABLE,
    )
    assert offered("jira", links).columns == {}


async def test_registering_a_form_tags_its_prose_and_declares_it_for_search(org):
    from provisa.vector.text_embedding import declared
    from provisa.vector.text_runtime import companion_store

    result = await _register()
    assert result.success, result.message
    assert await _prose(org.db) == TAGGED
    companions = await declared(companion_store(appmod.state))
    assert {c.column_name for c in companions} == set(TAGGED)
    async with org.db.acquire() as conn:
        table = (await conn.execute_core(select(registered_tables.c.arguments))).scalar_one()
        stored = (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.path,
                    table_columns.c.is_primary_key,
                )
            )
        ).fetchall()
    # What the adapter serves the form by, and the key its rows are embedded by.
    assert table == {"project": "KAN", "issue_type": "Incident"}
    assert {r.column_name: r.path for r in stored if r.path} == {
        "beschreibung": "description",
        "umgebung": "environment",
        "description": "customfield_10050",
        "priorit_t": "priority",
    }
    assert [r.column_name for r in stored if r.is_primary_key] == ["key"]


async def test_the_columns_offered_before_saving_show_the_tags(org):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    columns = await resolve_available_columns_metadata("tickets", "tickets", "incident")
    assert [c.name for c in columns] == COLUMNS
    assert {c.name: c.supplied_tags for c in columns if c.supplied_tags} == {
        name: [PROSE] for name in TAGGED
    }
    assert [c.name for c in columns if c.is_primary_key] == ["key"]
    # The field each reads is said, so that registering them sends it back.
    assert {c.name: c.path for c in columns if c.path}["beschreibung"] == "description"


async def test_a_tag_removed_before_saving_or_later_never_returns(org):
    result = await _register(kept={"beschreibung": []})
    assert result.success, result.message
    left = {"summary": SOURCE, "umgebung": SOURCE}
    assert await _prose(org.db) == left
    await _untag(org.db, "summary")
    del left["summary"]
    # Saved again, as a sync and a restart do.
    async with org.db.acquire() as conn:
        await table_repo.upsert(
            conn,
            _form(
                {
                    "key": None,
                    "summary": None,
                    "beschreibung": "description",
                    "umgebung": "environment",
                }
            ),
        )
    assert await _prose(org.db) == left
    again = await _register()
    assert again.success, again.message
    assert await _prose(org.db) == left


async def test_a_tag_is_not_kept_on_a_custom_field(org):
    result = await _register(kept={"description": [PROSE]})
    assert (result.success, result.code) == (False, TagNotSupplied.code)
    assert await _prose(org.db) == {}


async def test_only_the_columns_registered_are_tagged(org):
    result = await _register(["key", "status", "beschreibung"])
    assert result.success, result.message
    assert await _prose(org.db) == {"beschreibung": SOURCE}


@pytest.mark.parametrize(
    ("names", "settings", "code"),
    [
        (["key", "nothing"], {}, "schema.jira_form_unresolved"),
        (["key"], {"arguments": {"project": "KAN"}}, "schema.jira_table_not_a_form"),
    ],
)
async def test_a_registration_that_names_no_form_or_field_is_refused(org, names, settings, code):
    result = await _register(names, **settings)
    assert (result.success, result.code) == (False, code)
    async with org.db.acquire() as conn:
        assert await tag_repo.resolve_table_id(conn, "tickets", "tickets", "incident") is None


async def test_a_key_the_registration_states_stays_the_only_one(org):
    result = await _register(key="summary")
    assert result.success, result.message
    assert await _key(org.db) == ["summary"]


async def test_a_key_the_configuration_states_stays_the_only_one(org):
    for _ in range(2):  # applied, and applied again over the registered form
        await _apply(org.db, key="summary")
        assert await _key(org.db) == ["summary"]


async def _apply(db, key: str | None = None) -> None:
    """The form loaded from a configuration, which states ``key`` as its primary key or, with
    none given, states no key."""
    from provisa.core.config_loader import apply_config, parse_config_dict

    config = {
        "sources": [
            {
                "id": "tickets",
                "type": "jira",
                "base_url": "https://acme.atlassian.net",
                "username": "ada@acme.example",
                "password": "atl-token",
            }
        ],
        "domains": [{"id": "support"}],
        "roles": [
            {
                "id": "agent",
                "description": "Reads the tickets.",
                "capabilities": [],
                "domain_access": ["support"],
            }
        ],
        "tables": [
            {
                "source_id": "tickets",
                "domain_id": "support",
                "schema": "tickets",
                "table": "incident",
                "arguments": {"project": "KAN", "issue_type": "Incident"},
                "columns": [
                    {"name": "key", "data_type": "varchar", "visible_to": ["agent"]},
                    {"name": "summary", "data_type": "varchar", "visible_to": ["agent"]},
                    {
                        "name": "what_happened",
                        "path": "description",
                        "data_type": "varchar",
                        "visible_to": ["agent"],
                    },
                    {
                        "name": "description",
                        "path": "customfield_10050",
                        "data_type": "varchar",
                        "visible_to": ["agent"],
                    },
                ],
            }
        ],
    }

    for column in config["tables"][0]["columns"]:
        if column["name"] == key:
            column["is_primary_key"] = True
    async with db.acquire() as conn:
        await apply_config(parse_config_dict(config), conn)


async def test_a_configuration_tags_them_once_and_a_reapply_never_returns_a_removed_one(org):
    """The file states no key: the form's rows are told apart by the key every form has, which
    search by meaning needs, as an admin's registration records it."""
    await _apply(org.db)
    assert await _key(org.db) == ["key"]
    assert await _prose(org.db) == {"summary": SOURCE, "what_happened": SOURCE}
    await _untag(org.db, "summary")
    await _apply(org.db)
    assert await _key(org.db) == ["key"]
    assert await _prose(org.db) == {"what_happened": SOURCE}
