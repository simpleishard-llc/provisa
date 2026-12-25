# Copyright (c) 2026 Kenneth Stott
# Canary: 8bafcfb7-c559-437d-8d40-dbbade96c278
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, GOLDEN RECORDS ARE A CHOSEN MATERIALIZED VIEW): a domain adopts an
entity's records by materializing the entity's record view in that domain.

* the record view holds one row per hub row in service: its key, display name, aliases,
  identifiers and surviving attributes;
* the materialized view is registered in the adopting domain and carries the evidence of the
  choice: the entity, who made it, when, and its refresh interval;
* adopting takes reaching the Entities domain and the right to author a view in the adopting
  domain; nothing is taken over, and an entity with no records yet is refused by name."""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any

import duckdb
import pytest
import sqlglot
from sqlalchemy import select

import provisa.api.app as appmod
from provisa.api.admin import entity_golden_router as router
from provisa.api.admin import schema_mutation_ops
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID, Column, GoldenRecord, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables
from provisa.core.store_config import store_model
from provisa.entities import golden, served
from provisa.entities.model import EntityRefused
from tests.unit.test_entities_router import ROLES, _create, _request, plane  # noqa: F401

_SOURCES = [
    {"role": "identifier", "key_space": "lei"},
    {"role": "identifier", "key_space": "lei"},
    {"role": "name", "key_space": None},
    {"role": "attribute", "key_space": "credit limit"},
    {"role": "locator", "key_space": "x"},
]


def _run(sql: str) -> list[tuple]:
    db = duckdb.connect()
    db.execute("CREATE SCHEMA entities")
    db.execute(
        "CREATE TABLE entities.party (hub_key TEXT, display_name TEXT, retired BOOLEAN, "
        "excluded BOOLEAN)"
    )
    db.execute(
        "INSERT INTO entities.party VALUES ('a', 'Alphabet', false, false), "
        "('b', 'No Values', false, false), ('c', 'Gone', true, false), ('d', 'Out', false, true)"
    )
    db.execute(
        "CREATE TABLE entities.party__values (hub_key TEXT, role TEXT, key_space TEXT, value TEXT)"
    )
    db.execute(
        "INSERT INTO entities.party__values VALUES ('a', 'name', NULL, 'google parent'), "
        # REQ-2281 (amended 2026-12-14): a name is held once per column it was read from.
        "('a', 'name', NULL, 'alphabet'), ('a', 'name', NULL, 'alphabet'), "
        "('a', 'identifier', 'lei', 'L1'), "
        "('a', 'attribute', 'credit limit', '500'), ('c', 'identifier', 'lei', 'L2')"
    )
    return db.execute(sqlglot.transpile(sql, read="postgres", write="duckdb")[0]).fetchall()


def test_the_record_view_is_one_row_per_hub_row_in_service():
    columns = golden.record_columns("party", _SOURCES)
    assert golden.column_names(columns) == [
        "hub_key",
        "display_name",
        "aliases",
        "lei",
        "credit_limit",
    ]
    rows = _run(golden.record_sql("party", columns))
    assert sorted(rows) == [
        ("a", "Alphabet", "alphabet; google parent", "L1", "500"),
        ("b", "No Values", None, None, None),
    ]


def test_a_keyed_entitys_records_carry_their_authoritative_key():
    columns = golden.record_columns("animal", [{"role": "key", "key_space": "pets"}])
    assert golden.column_names(columns)[-1] == "authoritative_key"


def test_two_values_of_one_column_name_are_refused_by_name():
    with pytest.raises(EntityRefused) as refused:
        golden.record_columns(
            "party",
            [
                {"role": "identifier", "key_space": "lei"},
                {"role": "attribute", "key_space": "LEI"},
            ],
        )
    assert refused.value.code == "entity.golden_column_taken"
    assert refused.value.params == {"entity": "party", "column": "lei"}


_BODY = {"domain_id": "crm", "table_name": "golden_party", "refresh_interval": 900}

_ADOPTER = {
    "id": "adopter",
    "capabilities": ["create_view"],
    "own_domain_access": ["entities", "crm"],
    "domain_access": ["entities", "crm"],
}


class _Built:
    """The entity store, whose views stand built or not."""

    def __init__(self, stands: bool) -> None:
        self._stands = stands

    async def exists(self, _table) -> bool:
        return self._stands


def _view_row(view: Any, table_id: int) -> dict:
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "domain_id": view.domain_id,
        "columns": [],
    }


@pytest.fixture
async def adopting(plane, monkeypatch):  # noqa: F811
    """Entity party, its hub and values table served; a registration records what it is given."""
    term_id, _ids = plane
    await _create(term_id)
    monkeypatch.setattr(appmod.state, "roles", {**ROLES, "adopter": _ADOPTER}, raising=False)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    monkeypatch.setattr("provisa.core.request_context.active_env", lambda: "prod")
    # REQ-2281 (amended 2026-12-01): its hub and values views registered and built.
    monkeypatch.setattr(
        appmod.state,
        "tables",
        [
            _view_row(served.hub_table("party"), 9001),
            _view_row(served.values_table("party"), 9002),
        ],
        raising=False,
    )
    monkeypatch.setattr(
        "provisa.api._entity_tables.entity_store", lambda _state, _reason: _Built(True)
    )
    registered: list[tuple[Any, dict]] = []

    async def _register(_info, given, **kw):
        registered.append((given, kw))
        async with appmod.state.model_db.acquire() as conn:
            await table_repo.upsert(
                conn,
                _view(
                    schema_name="org_acme_mv",  # the store places it
                    table_name=given.table_name,
                    golden_record=kw["golden_record"],
                ),
            )
        return types.SimpleNamespace(success=True, code=None, message="", params=None)

    monkeypatch.setattr(schema_mutation_ops, "register_table", _register)
    return registered


async def _adopt(body: dict, role: str = "adopter") -> dict:
    return await router.adopt_golden_records(_request(role, body), "party")


async def test_a_steward_adopts_an_entitys_records_in_a_domain(adopting):
    assert await _adopt(_BODY) == {
        "entity": "party",
        "domain_id": "crm",
        "table_name": "golden_party",
        "relationships": [],  # the registration here builds no schema
    }
    [(given, kw)] = adopting
    assert (given.source_id, given.domain_id, given.table_name) == (
        DERIVED_SOURCE_ID,
        "crm",
        "golden_party",
    )
    assert (given.materialize, given.mv_refresh_interval) == (True, 900)
    assert [c.name for c in given.columns] == [
        "hub_key",
        "display_name",
        "aliases",
        "email_address",
    ]
    assert [c.name for c in given.columns if c.is_primary_key] == ["hub_key"]
    assert sqlglot.parse_one(given.view_sql, read="postgres").named_selects == [
        c.name for c in given.columns
    ]
    made = kw["golden_record"]
    assert (made.entity, made.made_by) == ("party", "u-adopter")
    assert made.made_at is not None


async def test_adopting_needs_the_view_right_in_the_adopting_domain(adopting):
    with pytest.raises(ApiError) as no_right:
        await _adopt(_BODY, "entity_reader")
    assert no_right.value.status_code == 403
    with pytest.raises(ApiError) as elsewhere:
        await _adopt({**_BODY, "domain_id": "billing"})
    assert elsewhere.value.status_code == 403
    assert adopting == []


async def test_adopting_needs_the_entities_domain(adopting):
    with pytest.raises(ApiError) as refused:
        await _adopt(_BODY, "outsider")
    assert refused.value.status_code == 403
    assert adopting == []


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"table_name": "customers"}, "entity.golden_name_taken"),
        ({"table_name": "golden party"}, "entity.bad_golden_name"),
        ({"refresh_interval": 0}, "entity.bad_golden_refresh"),
        ({"refresh_interval": None}, "entity.bad_golden_refresh"),
    ],
)
async def test_an_adoption_is_refused_by_name(adopting, change, code):
    with pytest.raises(ApiError) as refused:
        await _adopt({**_BODY, **change})
    assert refused.value.code == code
    assert adopting == []


async def test_an_entity_with_no_records_yet_is_refused_by_name(adopting, monkeypatch):
    monkeypatch.setattr(
        "provisa.api._entity_tables.entity_store", lambda _state, _reason: _Built(False)
    )
    with pytest.raises(ApiError) as refused:
        await _adopt(_BODY)
    assert (refused.value.status_code, refused.value.code) == (409, "entity.not_built")
    assert adopting == []


def _view(**kw: Any) -> Table:
    return Table(
        **{
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": "crm",
            "schema_name": "views",
            "table_name": "golden_party",
            "view_sql": "SELECT h.hub_key FROM entities.party AS h",
            "materialize": True,
            "mv_refresh_interval": 900,
            "columns": [Column(name="hub_key", data_type="varchar", visible_to=["viewer"])],
            **kw,
        }
    )


_MADE = GoldenRecord(entity="party", made_by="ann", made_at="2026-12-12T10:00:00+00:00")


async def test_the_view_is_the_evidence_of_the_choice(adopting):
    """The entity's page lists each view made from it, and counts one in a domain the caller
    cannot reach without naming it."""
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        table_id = await table_repo.upsert(conn, _view(golden_record=_MADE))
    listed = await router.golden_records(_request("adopter"), "party")
    assert listed == {
        "views": [
            {
                "table_id": table_id,
                "domain_id": "crm",
                "table_name": "golden_party",
                "made_by": "ann",
                "made_at": "2026-12-12T10:00:00+00:00",
                "refresh_interval": 900,
                "relationships": [],
            }
        ],
        "hidden_count": 0,
        "domains": ["crm"],
    }
    hidden = await router.golden_records(_request("entity_reader"), "party")
    assert hidden == {"views": [], "hidden_count": 1, "domains": []}


async def test_a_form_edit_keeps_the_evidence_while_the_view_is_materialized(adopting):
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _view(golden_record=_MADE))
        kept = await table_repo.keep_unedited(conn, _view(description="edited"))
        assert kept.golden_record == _MADE
        plain = await table_repo.keep_unedited(conn, _view(materialize=False))
        assert plain.golden_record is None
        await table_repo.upsert(conn, plain)
        stored = (
            await conn.execute_core(
                select(registered_tables.c.golden_record).where(
                    registered_tables.c.table_name == "golden_party"
                )
            )
        ).scalar_one()
    assert stored is None


async def test_the_configuration_states_the_evidence(adopting):
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _view(golden_record=_MADE))
        model = await store_model(conn)
    (written,) = [t for t in model["tables"] if t["table"] == "golden_party"]
    assert written["golden_record"] == _MADE.model_dump()


def test_golden_records_are_a_materialized_view():
    with pytest.raises(ValueError, match="golden_record states a materialized view"):
        _view(golden_record=_MADE, materialize=False)


def test_a_declared_golden_record_view_waits_for_its_entitys_first_build():
    """A configuration loads before the entity's first refresh builds the hub the view reads."""
    from provisa.mv.readable_inputs import config_table_views

    raw = {
        "schema": "views",
        "table": "golden_party",
        "view_sql": "SELECT h.hub_key FROM entities.party AS h",
        "materialize": True,
        "golden_record": {"entity": "party"},
    }
    state = types.SimpleNamespace(
        mv_registry=types.SimpleNamespace(get=lambda _id: object()), view_registration_failure=None
    )
    assert config_table_views(state, {"tables": [raw]}) == []
    del raw["golden_record"]
    assert len(config_table_views(state, {"tables": [raw]})) == 1


async def test_the_refresh_that_first_builds_the_hub_builds_its_golden_records(
    adopting, monkeypatch
):
    from provisa.api import _entity_tables

    built: list[str] = []

    async def _activate(schema_name: str, table_name: str) -> None:
        built.append(f"{schema_name}.{table_name}")

    monkeypatch.setattr("provisa.api.admin.schema_common.activate_view_mv", _activate)
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _view(golden_record=_MADE))
    await _entity_tables.build_golden_records({"animal"})
    assert built == []
    await _entity_tables.build_golden_records({"party"})
    assert built == ["views.golden_party"]
