# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0f6a7e-3c19-4d52-9a84-e1d7c4028b63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement reads of a materialized view, from its registration to its governed SQL: by its
own rules once each of its columns was given its sources', by its sources' until then
(REQ-1922)."""

# Requirements: REQ-1531, REQ-1922, REQ-2163

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables, sources
from provisa.federation import native_backend
from tests.unit.test_rebuild_overtaken import _ask, state  # noqa: F401
from tests.unit.test_view_source_rules import _column, _load, _masked, _table, _view
from tests.unit.test_view_source_rules import _raw as _roles_reading_nothing

pytestmark = pytest.mark.unit

GONE = {"type": "constant", "value": "GONE"}
READ = "SELECT x FROM sales.view_mail"


def _raw(tables: list[dict], views: list[dict], **more: Any) -> dict[str, Any]:
    raw = _roles_reading_nothing(tables, views, **more)
    for role in raw["roles"]:
        role["capabilities"] = ["usage"]
    raw["domains"].append({"id": "hr"})
    return raw


def _mail(sql: str, *more: dict, **kind: Any) -> dict:
    return _view("mail", sql, _column("x"), *more, **kind)


SOURCE = _table(
    "customers", _column("id"), _column("region"), _column("email", _masked(GONE)),
    _column("ssn", readers=["steward"]),
)  # fmt: skip


def _attach_nothing(_backend: Any, _state: Any) -> None:
    return None


@pytest.fixture
async def org(state, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("PROVISA_MATERIALIZE_URL", f"duckdb:///{tmp_path}/store.duckdb")
    # Nothing is run on the engine: it names the store's tables, and attaches no source.
    monkeypatch.setattr(native_backend.NativeEngineBackend, "_attach_registered", _attach_nothing)
    async with state.model_db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    return _Org(state)


class _Org:
    """An org whose model is loaded from a file, or saved a view at a time, and then built."""

    def __init__(self, made: Any) -> None:
        self.state = made

    async def load(self, raw: dict[str, Any]) -> None:
        from provisa.core.config_loader import parse_config_dict

        self.state.config = parse_config_dict(raw)
        async with self.state.model_db.acquire() as conn:
            await _load(conn, raw)
        await self.build(raw)

    async def build(self, raw: dict[str, Any]) -> None:
        from provisa.api.app import _rebuild_schemas

        await _rebuild_schemas(raw, converge=False)

    async def save(
        self,
        raw: dict[str, Any],
        name: str = "view_mail",
        *,
        copied=True,
    ) -> None:
        """The table ``name`` of ``raw`` saved by itself, as the admin API stores it; not ``copied``:
        as it was stored before a view's columns were given rules."""
        from provisa.core import model_change
        from provisa.core.config_loader import parse_config_dict
        from provisa.core.repositories import table as table_repo
        from provisa.mv.source_rules import copy_source_rules, stored_rules

        model = next(t for t in parse_config_dict(raw).tables if t.table_name == name)
        async with self.state.model_db.acquire() as conn, model_change.scope("test"):
            async with conn.transaction():
                before = await stored_rules(conn)
                table_id = await table_repo.upsert(conn, model)
                assert table_id is not None
                if copied:
                    await copy_source_rules(conn, before, only=table_id)
        await self.build(raw)

    async def owner_sets(self, raw: dict[str, Any], **values: Any) -> None:
        from provisa.core import model_change
        from provisa.core.repositories import table as table_repo

        async with self.state.model_db.acquire() as conn, model_change.scope("test"):
            found = select(registered_tables.c.id).where(
                registered_tables.c.table_name == "view_mail"
            )
            table_id = (await conn.execute_core(found)).scalar_one()
            await table_repo.update_column_values(conn, table_id, "x", values)
        await self.build(raw)

    def alone(self) -> bool:
        return any(v.endswith(".view_mail") for v in self.state.own_rules_views)


def _withheld(answer: str) -> bool:
    return "is not visible to this role" in answer or "GONE" in answer or "****" in answer


async def _withheld_from_reader_alone(sql: str = READ) -> None:
    told = await _ask("reader", sql)
    assert _withheld(told), told
    steward = await _ask("steward", sql)
    assert not _withheld(steward) and not steward.startswith("refused"), steward


PLAIN = _mail("SELECT region AS x FROM sales.customers")


async def test_a_view_declared_in_a_file_is_read_by_its_own_rules(org):
    raw = _raw([SOURCE], [PLAIN])
    await org.load(raw)
    assert org.alone()
    assert not _withheld(await _ask("reader", READ))


async def test_a_mask_the_owner_set_outlives_a_change_of_source(org):
    raw = _raw([SOURCE], [PLAIN])
    await org.load(raw)
    own = [{"mask": GONE}]
    await org.owner_sets(raw, masks=own)
    moved = _mail("SELECT id AS x FROM sales.customers")
    moved["columns"][0]["masks"] = own
    await org.save(_raw([SOURCE], [moved]))
    assert "GONE" in await _ask("steward", READ)


@pytest.mark.parametrize("how", ["save", "load"])
async def test_what_the_owner_changed_on_an_unchanged_column_stays(org, how):
    raw = _raw([SOURCE], [_mail("SELECT email AS x FROM sales.customers")])
    await org.load(raw)
    await org.owner_sets(raw, masks=[])
    wider = _mail("SELECT email AS x, region AS y FROM sales.customers", _column("y"))
    raw = _raw([SOURCE], [wider])
    await (org.save(raw) if how == "save" else org.load(raw))
    assert org.alone()
    assert not _withheld(await _ask("reader", READ))


@pytest.mark.parametrize("column", ["email", "ssn"])
async def test_what_the_owner_tightened_stays_when_its_file_is_loaded_again(org, column):
    raw = _raw([SOURCE], [_mail(f"SELECT {column} AS x FROM sales.customers")])
    await org.load(raw)
    own = {"type": "constant", "value": "MINE"}
    await org.owner_sets(raw, masks=[{"mask": own}], visible_to=["steward"])
    for _again in range(2):
        await org.load(raw)
        assert "MINE" in await _ask("steward", READ)
        assert "is not visible to this role" in await _ask("reader", READ)


async def test_a_view_that_starts_to_have_its_own_rules_is_due_every_column(org):
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.schema_org import tracked_functions

    await org.load(_raw([SOURCE], []))
    async with org.state.model_db.acquire() as conn:
        await conn.execute_core(
            insert(tracked_functions).values(
                name="tidy", impl_kind=COLUMN_TRANSFORM, function_name="tidy",
                arguments=[{"name": "v", "type": "varchar"}],
                output_columns=[{"name": "tidy", "type": "varchar"}],
            )
        )  # fmt: skip
    applied = "SELECT email AS x, tidy(region) AS t FROM sales.customers"
    from provisa.core import model_change
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_rules import copy_source_rules, stored_rules

    def raw(sql: str) -> dict:
        return _raw([SOURCE], [_mail(sql, _column("t"))])

    async with org.state.model_db.acquire() as conn, model_change.scope("test"):
        before = await stored_rules(conn)
        model = next(t for t in parse_config_dict(raw(applied)).tables if t.view_sql)
        await copy_source_rules(conn, before, only=await table_repo.upsert(conn, model))
    await org.save(raw("SELECT email AS x, region AS t FROM sales.customers"))
    assert org.alone()
    await _withheld_from_reader_alone()


async def test_a_plain_view_made_materialized_is_due_every_column(org):
    sql = "SELECT email AS x FROM sales.customers"
    await org.load(_raw([SOURCE], [_mail(sql, materialize=False)]))
    await org.save(_raw([SOURCE], [_mail(sql)]))
    assert org.alone()
    await _withheld_from_reader_alone()


@pytest.mark.parametrize("column", ["email", "ssn"])
async def test_a_view_made_before_its_columns_were_given_rules_is_judged_by_its_sources(
    org, column
):
    """An ordinary save of it changes nothing of that: only making it again does."""
    raw = _raw([SOURCE], [_mail(f"SELECT {column} AS x FROM sales.customers")])
    await org.load(_raw([SOURCE], []))
    await org.save(raw, copied=False)
    assert not org.alone()
    await _withheld_from_reader_alone()
    again = _mail(f"SELECT {column} AS x, region AS y FROM sales.customers", _column("y"))
    again["description"] = "Saved again."
    await org.save(_raw([SOURCE], [again]))
    assert not org.alone()
    await _withheld_from_reader_alone()


async def test_one_made_again_is_read_by_its_own_rules(org):
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo

    raw = _raw([SOURCE], [_mail("SELECT email AS x FROM sales.customers")])
    await org.load(_raw([SOURCE], []))
    await org.save(raw, copied=False)
    async with org.state.model_db.acquire() as conn, model_change.scope("test"):
        found = select(registered_tables.c.id).where(registered_tables.c.table_name == "view_mail")
        await table_repo.delete(conn, (await conn.execute_core(found)).scalar_one())
    from provisa.core.config_loader import parse_config_dict
    from provisa.mv.source_rules import copy_source_rules, stored_rules

    model = next(t for t in parse_config_dict(raw).tables if t.view_sql)
    async with org.state.model_db.acquire() as conn, model_change.scope("test"):
        async with conn.transaction():  # as registerTable restores a view removed
            before = await stored_rules(conn)
            await table_repo.restore_registered(conn, model)
            await copy_source_rules(conn, before, only=await table_repo.upsert(conn, model))
    await org.build(raw)
    assert org.alone()
    await _withheld_from_reader_alone()


async def test_a_view_over_one_made_before_is_copied_from_that_ones_sources(org):
    old = _view("mid", "SELECT email AS m FROM sales.customers", _column("m"))
    await org.load(_raw([SOURCE], []))
    await org.save(_raw([SOURCE], [old]), "view_mid", copied=False)
    await org.save(_raw([SOURCE], [old, _mail("SELECT m AS x FROM sales.view_mid")]))
    assert org.alone()
    await _withheld_from_reader_alone()


async def test_a_table_hidden_whole_from_a_role_its_domain_reaches_is_hidden(org):
    source = _table("customers", _column("email", readers=["steward"]))
    await org.load(_raw([source], [_mail("SELECT email AS x FROM sales.customers")]))
    assert org.alone()
    await _withheld_from_reader_alone()


async def test_a_table_only_its_domain_keeps_from_a_role_hides_nothing(org):
    source = {**_table("customers", _column("email", readers=["steward"])), "domain_id": "hr"}
    await org.load(_raw([source], [_mail("SELECT email AS x FROM hr.customers")]))
    assert not (await _ask("reader", READ)).startswith("refused")


async def test_a_column_hidden_in_a_domain_under_the_readers_is_hidden(org):
    source = {**_table("customers", _column("email", readers=["steward"])), "domain_id": "eu"}
    raw = _raw([source], [_mail("SELECT email AS x FROM eu.customers")])
    raw["domains"].append({"id": "eu", "parent_domain_id": "sales"})
    await org.load(raw)
    assert org.alone()
    await _withheld_from_reader_alone()


@pytest.mark.parametrize("how", ["load", "save"])
async def test_a_source_column_of_its_own_domains_roles_is_hidden_from_the_others(org, how):
    source = _table(
        "customers", _column("id"), _column("email", readers=["steward"], scope="own-domain")
    )
    raw = _raw([source], [_mail("SELECT email AS x FROM sales.customers")])
    if how == "load":
        await org.load(raw)
    else:
        await org.load(_raw([source], []))
        await org.save(raw)
    assert org.alone()
    await _withheld_from_reader_alone()


COMPUTED = [
    "SELECT EXISTS (SELECT 1 FROM sales.customers i JOIN sales.customers j ON i.email = j.region) AS x",
    "SELECT CASE WHEN email LIKE 'a%' THEN 1 ELSE 0 END AS x FROM sales.customers",
    "SELECT (SELECT max(email) FROM sales.customers) AS x",
    "WITH c AS (SELECT * FROM sales.customers) SELECT c.email AS x FROM c",
    "SELECT email AS x FROM crm.public.customers",
    "SELECT region AS x FROM sales.customers UNION SELECT email FROM sales.customers",
    "SELECT string_agg(id, ',' ORDER BY email) AS x FROM sales.customers",
    "SELECT email AS x FROM sales.customers(as_of => '2026-01-15')",
    "SELECT c.email AS x FROM sales.customers(as_of => '2026-01-15') c",
]


@pytest.mark.parametrize("sql", COMPUTED)
async def test_a_column_that_tells_of_a_masked_one_is_masked(org, sql):
    await org.load(_raw([SOURCE], [_mail(sql)]))
    assert org.alone()
    await _withheld_from_reader_alone()


OPEN = [
    "SELECT region AS x FROM sales.customers WHERE id LIKE 'a%'",
    "SELECT region AS x, EXISTS (SELECT 1 FROM sales.customers i WHERE i.email = c.region) AS y FROM sales.customers c",
    "SELECT region AS x FROM sales.customers ORDER BY email",
    "WITH p AS (SELECT id FROM sales.customers WHERE email = 'a') SELECT region AS x FROM sales.customers",
]


@pytest.mark.parametrize("sql", OPEN)
async def test_what_tells_nothing_of_a_masked_column_stays_open(org, sql):
    await org.load(_raw([SOURCE], [_mail(sql)]))
    assert org.alone()
    assert not _withheld(await _ask("reader", READ))


async def test_a_column_joined_to_a_masked_one_by_a_relationships_key_stays_open(org):
    guessed = {
        "id": "guessed",
        "source_table_id": "guesses",
        "target_table_id": "customers",
        "source_column": "guess",
        "target_column": "email",
        "cardinality": "many-to-one",
    }
    joined = "SELECT g.guess AS x FROM sales.customers c JOIN sales.guesses g ON g.guess = c.email"
    guesses = _table("guesses", _column("guess"))
    await org.load(_raw([SOURCE, guesses], [_mail(joined)], relationships=[guessed]))
    assert org.alone()
    assert not _withheld(await _ask("reader", READ))


async def test_two_tables_of_one_name_are_told_apart_by_their_domain(org):
    ours = _table("people", _column("name"))
    theirs = {**_table("people", _column("name", _masked(GONE))), "domain_id": "hr",
              "schema": "staff", "alias": "hr_people"}  # fmt: skip
    views = [
        _view("ours", "SELECT name AS x FROM sales.people", _column("x")),
        _view("theirs", "SELECT name AS x FROM hr.people", _column("x")),
    ]
    await org.load(_raw([ours, theirs], views))
    assert not _withheld(await _ask("reader", "SELECT x FROM sales.view_ours"))
    await _withheld_from_reader_alone("SELECT x FROM sales.view_theirs")


@pytest.mark.parametrize("data_type", ["integer", "timestamp", "varchar"])
@pytest.mark.parametrize("key", [True, False])
async def test_a_mask_is_given_a_column_of_another_type_or_a_key(org, data_type, key):
    """A key is never NULL, so one whose complete mask would be is hidden instead."""
    view = _mail("SELECT email AS x FROM sales.customers")
    view["columns"][0].update(data_type=data_type, is_primary_key=key)
    await org.load(_raw([SOURCE], [view]))
    assert org.alone()
    read = await _ask("reader", READ)
    assert _withheld(read) or "NULL" in read, read
    assert not _withheld(await _ask("steward", READ))


async def test_a_view_over_an_ontology_class_starts_with_its_tables_rules(org):
    from sqlalchemy import delete

    from provisa.core.schema_org import glossary_term_refs
    from tests.unit.test_entity_attributes_from_term import _ref, _term

    await org.load(_raw([SOURCE], []))
    async with org.state.model_db.acquire() as conn:
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "customers")
            )
        ).scalar_one()
        person, mail = await _term(conn, "person"), await _term(conn, "mail address")
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(class_term_id=person)
        )
        await conn.execute_core(
            delete(glossary_term_refs).where(
                glossary_term_refs.c.table_id == table_id,
                glossary_term_refs.c.column_name == "email",
            )
        )
        await _ref(conn, mail, table_id, "email")
    await org.save(_raw([SOURCE], [_mail("SELECT mail_address AS x FROM ontology.person")]))
    assert org.alone()
    await _withheld_from_reader_alone()


@pytest.mark.parametrize("masked", ["reader", "steward", None])
@pytest.mark.parametrize("data_type", ["integer", "timestamp", "boolean"])
async def test_a_file_that_gives_a_column_another_type_keeps_whom_its_owner_masked_it_for(
    org, data_type, masked
):
    """Copied for the reader; its owner has masked it for the steward since, or for no one."""
    regex = {"type": "regex", "pattern": "^(.).*$", "replace": "$1****"}
    source = _table("customers", _column("id"), _column("email", _masked(regex)))

    def raw(kind: str) -> dict[str, Any]:
        view = _mail("SELECT email AS x FROM sales.customers")
        view["columns"][0]["data_type"] = kind
        return _raw([source], [view])

    await org.load(raw("varchar"))
    if masked != "reader":
        await org.owner_sets(raw("varchar"), masks=_masked(regex, masked) if masked else [])
    await org.load(raw(data_type))
    assert org.alone()
    for role in ("reader", "steward"):
        told = await _ask(role, READ)
        assert not told.startswith("refused"), told
        assert ("NULL" in told) is (role == masked), told


async def test_a_file_first_loaded_over_a_saved_view_keeps_what_its_owner_made_of_it(org):
    """Its rules were copied as it was saved, and are not again as a file comes to declare it."""
    raw = _raw([SOURCE], [_mail("SELECT email AS x FROM sales.customers")])
    await org.load(_raw([SOURCE], []))
    await org.save(raw)
    await _withheld_from_reader_alone()
    await org.owner_sets(raw, masks=[])
    await org.load(raw)
    assert org.alone()
    assert not _withheld(await _ask("reader", READ))


async def test_a_mask_a_file_newly_states_stands_over_the_copy(org):
    view = _mail("SELECT email AS x FROM sales.customers")
    await org.load(_raw([SOURCE], [view]))
    view["columns"][0]["masks"] = [{"mask": {"type": "constant", "value": "MINE"}}]
    await org.load(_raw([SOURCE], [view]))
    assert "MINE" in await _ask("steward", READ)


# --- a column a changed definition feeds from another source column too ---

INITIAL = {"type": "regex", "pattern": "^(.).*$", "replace": "$1***"}
PEOPLE = _table(
    "customers", _column("id"), _column("region"), _column("email", _masked(GONE)),
    _column("nick", _masked(INITIAL)), _column("ssn", readers=["steward"]),
)  # fmt: skip


def _fed(*columns: str, where: str = "") -> dict:
    """view_mail, its x fed by each of ``columns`` as it is."""
    parts = [f"SELECT {c} AS x FROM sales.customers{where}" for c in columns]
    return _mail(" UNION ALL ".join(parts))


async def _change(org, how: str, raw: dict[str, Any]) -> None:
    await (org.save(raw) if how == "save" else org.load(raw))
    assert org.alone()


@pytest.mark.parametrize("how", ["save", "load"])
@pytest.mark.parametrize("column", ["email", "ssn"])
async def test_a_column_that_gains_a_source_is_given_its_rules(org, how, column):
    await org.load(_raw([PEOPLE], [_fed("region")]))
    assert not _withheld(await _ask("reader", READ))
    await _change(org, how, _raw([PEOPLE], [_fed("region", column)]))
    await _withheld_from_reader_alone()


@pytest.mark.parametrize("how", ["save", "load"])
async def test_the_masks_of_a_source_gained_are_joined_to_those_the_column_has(org, how):
    """REQ-1922: masked completely where two differ, as one made of both sources is."""
    await org.load(_raw([PEOPLE], [_fed("nick")]))
    assert "$1***" in (told := await _ask("reader", READ)) or r"\1***" in told, told
    view = _fed("nick", "email")
    if how == "save":  # which sends the masks the column has
        view["columns"][0]["masks"] = _masked(INITIAL)
    await _change(org, how, _raw([PEOPLE], [view]))
    told = await _ask("reader", READ)
    assert "****" in told and "1***" not in told, told
    assert not _withheld(await _ask("steward", READ))


@pytest.mark.parametrize("how", ["save", "load"])
async def test_what_the_owner_opens_after_a_source_is_gained_stays_open(org, how):
    await org.load(_raw([PEOPLE], [_fed("region")]))
    raw = _raw([PEOPLE], [_fed("region", "email")])
    await _change(org, how, raw)
    await _withheld_from_reader_alone()
    await org.owner_sets(raw, masks=[])
    again = _raw([PEOPLE], [_fed("region", "email", where=" WHERE id <> 'z'")])
    for changed in (raw, again, again):
        # A save sends the column's masks as they are stored: none.
        await _change(org, how, changed)
        assert not _withheld(await _ask("reader", READ))


@pytest.mark.parametrize("how", ["save", "load"])
async def test_a_source_gained_does_not_bring_back_what_the_owner_opened(org, how):
    raw = _raw([PEOPLE], [_fed("email")])
    await org.load(raw)
    await org.owner_sets(raw, masks=[])
    await _change(org, how, _raw([PEOPLE], [_fed("email", "region")]))
    assert not _withheld(await _ask("reader", READ))


@pytest.mark.parametrize("how", ["save", "load"])
async def test_a_source_gained_brings_no_later_change_of_another_source(org, how):
    await org.load(_raw([PEOPLE], [_fed("region")]))
    changed = _table(
        "customers", _column("id"), _column("region", _masked(GONE)), _column("nick"),
    )  # fmt: skip
    await _change(org, "load", _raw([changed], [_fed("region")]))
    await _change(org, how, _raw([changed], [_fed("region", "nick")]))
    assert not _withheld(await _ask("reader", READ))


async def test_a_source_lost_leaves_its_rules_and_is_not_copied_again_as_it_returns(org):
    both, one = (_raw([PEOPLE], [_fed(*c)]) for c in (("region", "email"), ("region",)))
    await org.load(both)
    await org.load(one)
    await _withheld_from_reader_alone()
    await org.owner_sets(one, masks=[])
    await org.load(both)
    assert not _withheld(await _ask("reader", READ))


@pytest.mark.parametrize("how", ["save", "load"])
async def test_a_view_whose_definition_did_not_change_is_given_nothing(org, how):
    """The plain view it reads was given another column: no later change below it is followed."""

    def raw(column: str, said: str) -> dict[str, Any]:
        mid = _view("mid", f"SELECT {column} AS m FROM sales.customers", _column("m"),
                    materialize=False)  # fmt: skip
        mail = {**_mail("SELECT m AS x FROM sales.view_mid"), "description": said}
        return _raw([PEOPLE], [mid, mail])

    await org.load(raw("region", "One."))
    if how == "save":
        await org.save(raw("email", "One."), "view_mid")
    await _change(org, how, raw("email", "Two."))
    assert not _withheld(await _ask("reader", READ))


async def test_a_mask_a_file_newly_states_stands_over_that_of_a_source_gained(org):
    await org.load(_raw([PEOPLE], [_fed("region")]))
    view = _fed("region", "email")
    view["columns"][0]["masks"] = _masked({"type": "constant", "value": "MINE"})
    await org.load(_raw([PEOPLE], [view]))
    assert "MINE" in await _ask("reader", READ)
    assert "MINE" not in await _ask("steward", READ)


async def test_a_key_that_gains_a_masked_source_is_hidden_where_its_mask_is_null(org):
    def raw(*columns: str) -> dict[str, Any]:
        view = _fed(*columns)
        view["columns"][0].update(data_type="integer", is_primary_key=True)
        return _raw([PEOPLE], [view])

    await org.load(raw("id"))
    assert not _withheld(await _ask("reader", READ))
    await org.load(raw("id", "email"))
    assert "is not visible to this role" in await _ask("reader", READ)
    assert not _withheld(await _ask("steward", READ))
