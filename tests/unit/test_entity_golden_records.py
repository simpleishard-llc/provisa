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

import json
import types
from typing import Any, cast

import duckdb
import pytest
import sqlglot
from sqlalchemy import select

import provisa.api.app as appmod
from provisa.api.admin import entity_golden_router as router
from provisa.api.admin import materialize_right, schema_mutation_ops
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID, Column, GoldenRecord, Table
from provisa.core.repositories import table as table_repo
from provisa.core.request_context import acting_naming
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
        "('a', 'attribute', 'credit limit', '500'), ('c', 'identifier', 'lei', 'L2'), "
        # A source is held once per column linked, too.
        "('a', 'source', NULL, 'vendors'), ('a', 'source', NULL, 'accounts'), "
        "('a', 'source', NULL, 'accounts')"
    )
    return db.execute(sqlglot.transpile(sql, read="postgres", write="duckdb")[0]).fetchall()


def test_the_record_view_is_one_row_per_hub_row_in_service():
    columns = golden.record_columns("party", _SOURCES)
    assert golden.column_names(columns) == [
        "hub_key",
        "display_name",
        "aliases",
        "sources",
        "lei",
        "credit_limit",
    ]
    rows = _run(golden.record_sql("party", columns))
    assert sorted(rows) == [
        ("a", "Alphabet", "alphabet; google parent", "accounts, vendors", "L1", "500"),
        ("b", "No Values", None, None, None, None),
    ]


def test_a_value_of_the_name_of_the_sources_column_is_refused_by_name():
    with pytest.raises(EntityRefused) as refused:
        golden.record_columns("party", [{"role": "attribute", "key_space": "Sources"}])
    assert refused.value.params == {"entity": "party", "column": "sources"}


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
    "capabilities": ["create_view", "materialize_view"],
    "own_domain_access": ["entities", "crm"],
    "domain_access": ["entities", "crm"],
}


#: Materializes views everywhere: the adopter's other role, as billing feeds the entity too.
_RELEASER = {
    "id": "releaser",
    "capabilities": ["materialize_view"],
    "own_domain_access": ["*"],
    "domain_access": ["*"],
}

#: Authors views, and may not materialize one (REQ-2516).
_AUTHOR = {**_ADOPTER, "id": "author", "capabilities": ["create_view"]}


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
    monkeypatch.setattr(
        appmod.state,
        "roles",
        {**ROLES, "adopter": _ADOPTER, "releaser": _RELEASER, "author": _AUTHOR},
        raising=False,
    )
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


def _adopter(body: dict | None = None) -> Any:
    """The request of a person who authors views in crm and materializes them anywhere."""
    request = _request("adopter", body)
    request.state.identity.roles = request.state.identity.acting_roles = ["adopter", "releaser"]
    return request


async def _adopt(body: dict, role: str = "adopter") -> dict:
    request = _adopter(body) if role == "adopter" else _request(role, body)
    return await router.adopt_golden_records(request, "party")


async def test_a_steward_adopts_an_entitys_records_in_a_domain(adopting):
    assert await _adopt(_BODY) == {
        "entity": "party",
        "domain_id": "crm",
        "table_name": "golden_party",
        "relationships": [],  # the registration here builds no schema
        "request": None,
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
        "sources",
        "email_address",
    ]
    assert [c.name for c in given.columns if c.is_primary_key] == ["hub_key"]
    assert sqlglot.parse_one(given.view_sql, read="postgres").named_selects == [
        c.name for c in given.columns
    ]
    made = kw["golden_record"]
    assert (made.entity, made.made_by) == ("party", "u-adopter")
    assert made.made_at is not None


async def test_an_adoption_hands_on_the_tags_taken_off(adopting):
    """REQ-1375 (amended 2026-12-30): the person may leave any copied tag off before it is saved."""
    await _adopt({**_BODY, "declined_tags": [{"column": "email_address", "tag_id": "pii"}]})
    [(given, _kw)] = adopting
    assert [(d.column, d.tag_id) for d in given.declined_tags] == [("email_address", "pii")]


async def test_the_tags_of_an_adoption_are_told_before_it_is_made(adopting):
    """REQ-1375 (amended 2026-12-30): ``identifier`` is the entity's to say, and its key has none."""
    told = await router.golden_record_tags(_adopter(), "party", "crm")
    assert {(t["column"], t["tagId"]) for t in told["tags"]} == {("email_address", "identifier")}
    assert adopting == []


async def test_whoever_may_only_ask_for_the_view_is_told_its_entitys_identifiers(
    adopting, monkeypatch
):
    """REQ-1375: the caller reads the entity, which says them; no source column is told of."""
    asker = {**_ADOPTER, "id": "asker", "capabilities": ["query_development"]}
    monkeypatch.setattr(appmod.state, "roles", {**appmod.state.roles, "asker": asker})
    told = await router.golden_record_tags(_request("asker"), "party", "crm")
    assert [(t["column"], t["tagId"], t["sources"], t["hidden"]) for t in told["tags"]] == [
        ("email_address", "identifier", [], 0)
    ]


async def test_a_tag_taken_off_stays_off_an_adoption_that_is_approved(adopting, monkeypatch):
    """REQ-1375, REQ-2516: the request keeps what its author took off, for whoever approves it."""
    import json

    from provisa.api.admin.schema_mutation import materialize_view_request

    raised: list[dict] = []

    async def _raise(_conn, _kind, payload, _requester, **_kw):
        raised.append(payload)
        return 12

    monkeypatch.setattr("provisa.api.admin.request_queue.raise_request", _raise)
    declined = [{"column": "email_address", "tag_id": "identifier"}]
    await _adopt({**_BODY, "declined_tags": declined}, "author")
    assert adopting == []
    async with appmod.state.model_db.acquire() as conn:
        stored = json.loads(json.dumps(await materialize_right.noted(conn, raised[0])))
    info: Any = types.SimpleNamespace(context={"request": _adopter()})
    await materialize_view_request(info, stored)
    [(given, _kw)] = adopting
    assert [(d.column, d.tag_id) for d in given.declined_tags] == [("email_address", "identifier")]


async def test_the_tags_of_an_adoption_need_the_right_to_make_it(adopting):
    with pytest.raises(ApiError) as elsewhere:
        await router.golden_record_tags(_adopter(), "party", "billing")
    assert elsewhere.value.status_code == 403
    with pytest.raises(ApiError) as outside:
        await router.golden_record_tags(_request("outsider"), "party", "crm")
    assert outside.value.status_code == 403


async def test_without_the_right_to_materialize_an_adoption_is_a_request(adopting, monkeypatch):
    """REQ-2516: nothing is made; the request keeps the view and the record of who chose it."""
    raised: list[tuple] = []

    async def _raise(_conn, kind, payload, requester, **_kw):
        raised.append((kind, payload, requester))
        return 12

    monkeypatch.setattr("provisa.api.admin.request_queue.raise_request", _raise)
    listed = await router.golden_records(_request("author"), "party")
    assert (listed["domains"], listed["request_domains"]) == (["crm"], ["crm"])
    answer = await _adopt(_BODY, "author")
    assert answer["request"]["code"] == "schema.creation_request_queued"
    assert adopting == []
    [(kind, payload, requester)] = raised
    assert (kind, requester) == ("materialized_view", "u-author")
    assert payload["_unauthored"] is False
    assert payload["_golden_record"]["made_by"] == "u-author"
    # Approved later, the view knows what its entity offered, and so what it gains after that.
    from provisa.api.admin.schema_mutation import materialize_view_request

    async with appmod.state.model_db.acquire() as conn:
        stored = json.loads(json.dumps(await materialize_right.noted(conn, payload)))
    done = await materialize_view_request(cast(Any, None), stored)
    assert done.success
    [(given, kw)] = adopting
    assert kw["golden_record"].columns == [c.name for c in given.columns]
    assert "email_address" in kw["golden_record"].columns


async def test_the_right_is_asked_in_the_domains_that_feed_the_entity(adopting):
    """REQ-2516: its records hold billing's values, under rules that follow billing's."""
    async with appmod.state.model_db.acquire() as conn:
        behind = await materialize_right.domains_behind(conn, golden.record_sql("party", ()))
    assert behind == {"entities", "crm", "billing"}
    alone = await router.golden_records(_request("adopter"), "party")
    assert (alone["domains"], alone["request_domains"]) == (["crm"], ["crm"])
    both = await router.golden_records(_adopter(), "party")
    assert (both["domains"], both["request_domains"]) == (["crm"], [])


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
        ({"declined_tags": ["pii"]}, "entity.bad_golden_tags"),
        ({"declined_tags": [{"column": "email_address"}]}, "entity.bad_golden_tags"),
    ],
)
async def test_an_adoption_is_refused_by_name(adopting, change, code):
    with pytest.raises(ApiError) as refused:
        await _adopt({**_BODY, **change})
    assert refused.value.code == code
    assert adopting == []


async def _register_view(**kw: Any) -> None:
    async with appmod.state.model_db.acquire() as conn:
        await table_repo.upsert(conn, _view(**kw))


async def test_a_view_may_take_the_name_its_entitys_hub_is_served_under(adopting):
    """The hub is ``entities.party``, stored under a name of its own: crm holds no party."""
    hub = served.hub_table("party")
    async with appmod.state.model_db.acquire() as conn:
        held = await table_repo.get_by_name(
            conn, DERIVED_SOURCE_ID, hub.schema_name, hub.table_name
        )
    assert held is not None, "creating the entity registers its hub"
    assert (held["domain_id"], held["alias"]) == ("entities", "party")
    with acting_naming({"domain_prefix": True}):
        made = await _adopt({**_BODY, "table_name": "party"})
    assert (made["domain_id"], made["table_name"]) == ("crm", "party")


async def test_without_domain_prefixes_the_hubs_name_is_taken_everywhere(adopting):
    """GraphQL would serve both as ``Party``, which no build allows (REQ-194)."""
    with acting_naming({"domain_prefix": False}), pytest.raises(ApiError) as refused:
        await _adopt({**_BODY, "table_name": "party"})
    assert (refused.value.status_code, refused.value.code) == (409, "entity.golden_name_taken")
    assert adopting == []


@pytest.mark.parametrize(
    "held",
    [
        # Views share one store schema, whatever their domain.
        {"domain_id": "billing", "table_name": "party"},
        {"domain_id": "crm", "table_name": "stored_party", "alias": "party"},
    ],
)
async def test_a_name_stored_by_any_view_or_served_in_the_domain_is_refused(adopting, held):
    await _register_view(**held)
    with pytest.raises(ApiError) as refused:
        await _adopt({**_BODY, "table_name": "party"})
    assert refused.value.code == "entity.golden_name_taken"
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
    listed = await router.golden_records(_adopter(), "party")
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
                "kept": [],
                "kept_hidden": 0,
            }
        ],
        "hidden_count": 0,
        "domains": ["crm"],
        "request_domains": [],
        "built": True,
    }
    hidden = await router.golden_records(_request("entity_reader"), "party")
    assert hidden == {
        "views": [],
        "hidden_count": 1,
        "domains": [],
        "request_domains": [],
        "built": True,
    }


@pytest.mark.parametrize("stands", [True, False])
async def test_the_page_is_told_whether_the_stored_records_stand(adopting, monkeypatch, stands):
    """After a restart no refresh has run in this process, and the records of the last still
    stand: the page said there were none, and offered no adoption."""
    monkeypatch.setattr(
        "provisa.api._entity_tables.entity_store", lambda _state, _reason: _Built(stands)
    )
    listed = await router.golden_records(_adopter(), "party")
    assert listed["built"] is stands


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
    made = _MADE.model_copy(update={"columns": ["hub_key"]})
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _view(golden_record=made))
        model = await store_model(conn)
    (written,) = [t for t in model["tables"] if t["table"] == "golden_party"]
    assert written["golden_record"] == made.model_dump()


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


def _served(monkeypatch, served: dict) -> None:
    """The caller is served the columns ``served``, by table id, and no more."""
    from provisa.api.admin.catalog_scope import CatalogScope

    scope = CatalogScope(
        whole=False,
        reach=frozenset({"crm", "entities"}),
        served=served,
        governance=False,
        role="adopter",
        compiled=frozenset(served),
    )
    monkeypatch.setattr("provisa.api.admin.catalog_scope.catalog_scope", lambda _info: scope)


@pytest.mark.parametrize("reads_it, used_by, others", [(True, ["fax_book"], 0), (False, [], 1)])
async def test_a_column_kept_for_what_uses_it_is_named_with_its_users(
    adopting, monkeypatch, reads_it, used_by, others
):
    """Named to a caller who reads the view using it, counted to one who does not."""
    db = appmod.state.model_db
    assert db is not None
    columns = [
        Column(name=n, data_type="varchar", visible_to=["viewer"]) for n in ("hub_key", "fax")
    ]
    made = _MADE.model_copy(update={"columns": ["hub_key"]})
    async with db.acquire() as conn:
        golden_party = await table_repo.upsert(conn, _view(columns=columns, golden_record=made))
        fax_book = await table_repo.upsert(
            conn,
            _view(
                table_name="fax_book",
                view_sql="SELECT g.fax FROM crm.golden_party AS g",
                materialize=False,
                columns=[Column(name="fax", data_type="varchar", visible_to=["viewer"])],
            ),
        )
    served = {golden_party: {"hub_key", "fax"}} | ({fax_book: {"fax"}} if reads_it else {})
    _served(monkeypatch, served)
    [view] = (await router.golden_records(_request("adopter"), "party"))["views"]
    [kept] = view["kept"]
    assert kept == {"column": "fax", "used_by": used_by, "others": others}
    assert view["kept_hidden"] == 0


@pytest.mark.parametrize(
    "served, kept, hidden",
    [
        (
            {"hub_key", "ssn", "ssn_last4"},
            [{"column": "ssn", "used_by": ["ssn_last4"], "others": 0}],
            0,
        ),
        ({"hub_key", "ssn"}, [{"column": "ssn", "used_by": [], "others": 1}], 0),
        ({"hub_key"}, [], 1),
    ],
)
async def test_a_kept_column_is_named_only_to_a_caller_served_it(
    adopting, monkeypatch, served, kept, hidden
):
    """REQ-2152: and so is a computed column that reads it. What is not named is counted."""
    db = appmod.state.model_db
    assert db is not None
    columns = [
        Column(name=n, data_type="varchar", visible_to=["viewer"]) for n in ("hub_key", "ssn")
    ]
    made = _MADE.model_copy(update={"columns": ["hub_key"]})
    async with db.acquire() as conn:
        view_id = await table_repo.upsert(conn, _view(columns=columns, golden_record=made))
        await conn.execute_core(
            registered_tables.update()
            .where(registered_tables.c.id == view_id)
            .values(computed_columns=[{"name": "ssn_last4", "expression": "right(ssn, 4)"}])
        )
    _served(monkeypatch, {view_id: served})
    [view] = (await router.golden_records(_request("adopter"), "party"))["views"]
    assert (view["kept"], view["kept_hidden"]) == (kept, hidden)


@pytest.mark.parametrize("built_before", [False, True])
async def test_a_refresh_builds_a_golden_record_view_never_built_though_its_hub_was(
    adopting, monkeypatch, built_before
):
    """The event loop built the hub before the refresh did: the view is built if it never was."""
    from provisa.api import _entity_tables
    from provisa.mv import view_rebuild

    built: list[str] = []

    async def _activate(schema_name: str, table_name: str) -> None:
        built.append(f"{schema_name}.{table_name}")

    asked: list[str] = []

    async def _never(_state, mv_id: str) -> bool:
        asked.append(mv_id)
        return not built_before

    monkeypatch.setattr("provisa.api.admin.schema_common.activate_view_mv", _activate)
    monkeypatch.setattr(view_rebuild, "built_here_never", _never)
    db = appmod.state.model_db
    assert db is not None
    async with db.acquire() as conn:
        await table_repo.upsert(conn, _view(golden_record=_MADE))
    await _entity_tables.build_golden_records(set(), refreshed={"animal"})
    assert (asked, built) == ([], [])
    await _entity_tables.build_golden_records(set(), refreshed={"party"})
    assert asked == ["view-views.golden_party"]
    assert built == ([] if built_before else ["views.golden_party"])
