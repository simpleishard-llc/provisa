# Copyright (c) 2026 Kenneth Stott
# Canary: 477d60a9-9def-4199-bc2c-a66533deba09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# ruff: noqa: F811

"""A derived column is given the tags of the columns it comes from that say they are copied, once,
and its creator may leave any off (REQ-1375, amended 2026-12-30)."""

# Requirements: REQ-1375, REQ-2281, REQ-2378

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import Tag, TagAssignment
from provisa.core.schema_org import registered_tables, tag_assignments
from tests.unit.test_view_source_rules import (  # noqa: F401
    _column,
    _breed,
    _ground_chip_two,
    _load,
    _named,
    _raw,
    _synced,
    _table,
    _view,
    conn,
    golden_animal,
)

pytestmark = pytest.mark.unit

PII, ID = "pii", "identifier"
CUSTOMERS = _table("customers", _column("ref"), _column("email"), _column("region"))


async def _id(conn, table: str) -> int:
    found = select(registered_tables.c.id).where(_named(table))
    return (await conn.execute_core(found)).scalar_one()


async def _tag(conn, table: str, column: str, *tags: str) -> None:
    from provisa.core.repositories import tag as tag_repo

    for tag in tags:
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=tag,
                object_type="column",
                table_id=await _id(conn, table),
                column_name=column,
                reason="Set by a steward.",
            ),
        )


async def _untag(conn, table: str, column: str, tag: str) -> None:
    from provisa.core.repositories import tag as tag_repo

    key = TagAssignment(
        tag_id=tag, object_type="column", table_id=await _id(conn, table), column_name=column
    )
    assert await tag_repo.unassign(conn, tag, key.object_key(), "column")


async def _tags(conn, table: str) -> dict[str, set[str]]:
    held = tag_assignments.c
    found = await conn.execute_core(
        select(held.column_name, held.tag_id).where(
            held.object_type == "column", held.table_id == await _id(conn, table)
        )
    )
    out: dict[str, set[str]] = {}
    for r in found.fetchall():
        out.setdefault(r.column_name, set()).add(r.tag_id)
    return out


async def _own_tag(conn, name: str, how: str) -> None:
    from provisa.core.repositories import tag as tag_repo

    await tag_repo.upsert(conn, Tag(id=name, applies_to=["column"], copy_to_derived=how))


def _model(raw: dict[str, Any], name: str) -> Any:
    from provisa.core.config_loader import parse_config_dict

    tables = parse_config_dict(raw).tables
    return next(t for t in tables if t.table_name in (name, f"view_{name}"))


async def _save(conn, model: Any, declined: dict[str, list[str]] | None = None) -> None:
    """A form's save of the table or view ``model``."""
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_tags import copy_source_tags, derived_columns

    async with model_change.scope("test"), conn.transaction():
        before = await derived_columns(conn)
        table_id = await table_repo.upsert(conn, model)
        assert table_id is not None
        await copy_source_tags(conn, before, only=table_id, declined=declined)


async def _save_view(
    conn, sql: str, *columns: str, name: str = "mail", declined=None, materialize: bool = False
) -> None:
    view = _view(name, sql, *(_column(c) for c in columns), materialize=materialize)
    await _save(conn, _model(_raw([CUSTOMERS], [view]), name), declined)


async def _offered(conn, sql: str, *columns: str, name: str = "mail") -> list[tuple]:
    from provisa.mv.source_tags import offered_by_save

    view = _view(name, sql, *(_column(c) for c in columns), materialize=False)
    model = _model(_raw([CUSTOMERS], [view]), name)
    return [
        (o.column, o.tag_id, [".".join(s) for s in o.sources])
        for o in await offered_by_save(conn, model)
    ]


@pytest.fixture
async def tagged(conn):
    """Table customers, its email personal data and its ref an identifier."""
    await _load(conn, _raw([CUSTOMERS], []))
    await _tag(conn, "customers", "email", PII)
    await _tag(conn, "customers", "ref", ID)
    return conn


@pytest.mark.parametrize("materialize", [False, True])
async def test_a_view_is_given_its_sources_tags(tagged, materialize):
    sql = "SELECT email AS contact, ref AS code, region FROM sales.customers"
    await _save_view(tagged, sql, "contact", "code", "region", materialize=materialize)
    assert await _tags(tagged, "mail") == {"contact": {PII}, "code": {ID}}


async def test_only_personal_data_is_followed_into_a_computed_column(tagged):
    sql = (
        "SELECT upper(email) AS shout, ref || region AS joined, min(ref) AS first "
        "FROM sales.customers GROUP BY 1, 2"
    )
    await _save_view(tagged, sql, "shout", "joined", "first")
    assert await _tags(tagged, "mail") == {"shout": {PII}}


async def test_a_copied_tag_says_no_source_in_its_reason(tagged):
    """Whoever sees a tag reads its reason; the source column is told to those who may know it."""
    await _save_view(tagged, "SELECT email AS contact FROM sales.customers", "contact")
    [reason] = (
        await tagged.execute_core(
            select(tag_assignments.c.reason).where(
                tag_assignments.c.table_id == await _id(tagged, "mail")
            )
        )
    ).scalars()
    assert "customers" not in reason and "email" not in reason


async def test_a_tag_that_is_not_copied_stays_where_it_was_put(tagged):
    await _own_tag(tagged, "kept", "never")
    await _tag(tagged, "customers", "region", "kept", "natural_language")
    await _save_view(tagged, "SELECT region AS area FROM sales.customers", "area")
    assert await _tags(tagged, "mail") == {}


async def test_an_organisations_own_tag_is_copied_as_its_definer_chose(tagged):
    await _own_tag(tagged, "anywhere", "any_use")
    await _own_tag(tagged, "unchanged", "same_values")
    await _tag(tagged, "customers", "region", "anywhere", "unchanged")
    sql = "SELECT region AS area, lower(region) AS small FROM sales.customers"
    await _save_view(tagged, sql, "area", "small")
    assert await _tags(tagged, "mail") == {
        "area": {"anywhere", "unchanged"},
        "small": {"anywhere"},
    }


async def test_a_tag_its_sources_term_carries_is_copied(tagged):
    from provisa.core.schema_org import glossary_term_refs, glossary_terms
    from provisa.core.repositories import tag as tag_repo

    held = glossary_term_refs.c
    term = (
        await tagged.execute_core(
            select(held.term_id).where(
                held.table_id == await _id(tagged, "customers"), held.column_name == "region"
            )
        )
    ).scalar_one()
    # A term with no definition governs nothing: its columns carry none of its tags.
    await tagged.execute_core(
        update(glossary_terms).where(glossary_terms.c.id == term).values(definition="Where.")
    )
    await tag_repo.assign(
        tagged, TagAssignment(tag_id=PII, object_type="term", term_id=term, reason="Personal.")
    )
    await _save_view(tagged, "SELECT lower(region) AS small FROM sales.customers", "small")
    assert await _tags(tagged, "mail") == {"small": {PII}}


async def test_the_form_is_told_each_tag_with_its_source_and_nothing_is_saved(tagged):
    sql = "SELECT email AS contact, ref AS code, region FROM sales.customers"
    assert await _offered(tagged, sql, "contact", "code", "region") == [
        ("contact", PII, ["crm.public.customers.email"]),
        ("code", ID, ["crm.public.customers.ref"]),
    ]
    found = await tagged.execute_core(select(registered_tables.c.id).where(_named("mail")))
    assert found.fetchall() == []


async def test_a_tag_declined_is_left_off_and_stays_off(tagged):
    sql = "SELECT email AS contact FROM sales.customers"
    await _save_view(tagged, sql, "contact", declined={"contact": [PII]})
    assert await _tags(tagged, "mail") == {}
    assert await _offered(tagged, sql, "contact") == []
    await _save_view(tagged, sql, "contact")
    assert await _tags(tagged, "mail") == {}


async def test_a_declined_identifier_is_not_put_back_by_the_columns_name(tagged):
    sql = "SELECT ref AS customer_id FROM sales.customers"
    await _save_view(tagged, sql, "customer_id", declined={"customer_id": [ID]})
    assert await _tags(tagged, "mail") == {}


async def test_a_tag_taken_off_stays_off(tagged):
    sql = "SELECT email AS contact FROM sales.customers"
    await _save_view(tagged, sql, "contact")
    await _untag(tagged, "mail", "contact", PII)
    await _save_view(tagged, sql + " WHERE region = 'x'", "contact")
    assert await _tags(tagged, "mail") == {}


async def _told(conn, table: str) -> list[tuple[str, str]]:
    """The copied tags the page tells beside the columns of ``table``."""
    from provisa.api.admin.schema_helpers import table_listing
    from provisa.mv.source_tags import still_held

    found = await conn.execute_core(select(registered_tables).where(_named(table)))
    row = dict(found.one()._mapping)
    listing = await table_listing(conn, [row])
    told = still_held(row["copied_tags"], listing.tagged.get(row["id"], ()))
    return [(c.column, c.tag_id) for c in told]


async def test_only_a_copied_tag_its_column_still_has_is_told_beside_it(tagged):
    """One declined or taken off since is recorded as given, and is not said to be there."""
    sql = "SELECT email AS contact, email AS again, email AS third FROM sales.customers"
    await _save_view(tagged, sql, "contact", "again", "third", declined={"again": [PII]})
    assert sorted(await _told(tagged, "mail")) == [("contact", PII), ("third", PII)]
    await _untag(tagged, "mail", "third", PII)
    assert await _told(tagged, "mail") == [("contact", PII)]


async def test_a_stored_tag_cannot_be_declined(tagged):
    """Taking a sensitive tag off a column that has it asks sensitive_data; a save does not."""
    from provisa.mv.source_tags import TagNotCopied

    sql = "SELECT email AS contact FROM sales.customers"
    await _save_view(tagged, sql, "contact")
    with pytest.raises(TagNotCopied):
        await _save_view(tagged, sql, "contact", declined={"contact": [PII]})
    await _tag(tagged, "customers", "region", PII)
    wider = "SELECT email || region AS contact FROM sales.customers"
    assert await _offered(tagged, wider, "contact") == []
    with pytest.raises(TagNotCopied):
        await _save_view(tagged, wider, "contact", declined={"contact": [PII]})
    assert await _tags(tagged, "mail") == {"contact": {PII}}


async def test_a_source_gained_gives_its_tags_once(tagged):
    await _save_view(tagged, "SELECT region AS about FROM sales.customers", "about")
    assert await _tags(tagged, "mail") == {}
    wider = "SELECT region || email AS about FROM sales.customers"
    await _save_view(tagged, wider, "about")
    assert await _tags(tagged, "mail") == {"about": {PII}}
    await _untag(tagged, "mail", "about", PII)
    await _save_view(tagged, wider, "about")
    assert await _tags(tagged, "mail") == {}


async def test_a_tag_put_on_a_source_later_is_not_followed(tagged):
    sql = "SELECT region AS area FROM sales.customers"
    await _save_view(tagged, sql, "area")
    await _tag(tagged, "customers", "region", PII)
    await _save_view(tagged, sql, "area")
    assert await _tags(tagged, "mail") == {}


async def test_a_view_from_before_is_given_nothing_until_it_gains_a_source(tagged):
    sql = "SELECT email AS contact, region AS area FROM sales.customers"
    await _save_view(tagged, sql, "contact", "area")
    await _untag(tagged, "mail", "contact", PII)
    await tagged.execute_core(
        update(registered_tables).where(_named("mail")).values(copied_tags=None)
    )
    await _save_view(tagged, sql, "contact", "area")
    assert await _tags(tagged, "mail") == {}
    wider = "SELECT email AS contact, region || email AS area FROM sales.customers"
    await _save_view(tagged, wider, "contact", "area")
    assert await _tags(tagged, "mail") == {"area": {PII}}


async def test_a_tag_taken_off_a_view_is_not_found_again_beneath_it(tagged):
    await _save_view(tagged, "SELECT email AS contact FROM sales.customers", "contact")
    over = "SELECT contact AS address FROM sales.view_mail"
    await _save_view(tagged, over, "address", name="kept")
    await _untag(tagged, "mail", "contact", PII)
    await _save_view(tagged, over, "address", name="dropped")
    assert await _tags(tagged, "kept") == {"address": {PII}}
    assert await _tags(tagged, "dropped") == {}


async def test_a_view_loaded_with_the_view_it_reads_has_its_tags(tagged):
    raw = _raw(
        [CUSTOMERS],
        [
            _view("last", "SELECT contact AS address FROM sales.view_mail", _column("address")),
            _view("mail", "SELECT email AS contact FROM sales.customers", _column("contact")),
        ],
    )
    await _load(tagged, raw)
    assert await _tags(tagged, "last") == {"address": {PII}}
    await _untag(tagged, "last", "address", PII)
    await _load(tagged, raw)
    assert await _tags(tagged, "last") == {}
    assert await _tags(tagged, "mail") == {"contact": {PII}}


async def test_a_view_waits_for_a_source_not_registered(conn):
    """REQ-1919: a file may declare a view before what it reads."""
    sql = "SELECT email AS contact FROM sales.customers"
    view = _view("mail", sql, _column("contact"), materialize=False)
    await _load(conn, _raw([], [view]))
    await _load(conn, _raw([CUSTOMERS], []))
    await _tag(conn, "customers", "email", PII)
    await _load(conn, _raw([CUSTOMERS], [view]))
    assert await _tags(conn, "mail") == {"contact": {PII}}


def _calculated(*computed: tuple[str, str]) -> Any:
    wide = CUSTOMERS | {"computed_columns": [{"name": n, "expression": e} for n, e in computed]}
    return _model(_raw([wide], []), "customers")


async def test_a_calculated_column_is_given_its_tables_columns_tags(tagged):
    await _save(
        tagged,
        _calculated(("small", "lower(email)"), ("smaller", "small || region"), ("code", "ref")),
    )
    held = await _tags(tagged, "customers")
    assert held == {
        "email": {PII},
        "ref": {ID},
        "small": {PII},
        "smaller": {PII},
        "code": {ID},
    }


async def test_a_calculated_columns_tag_can_be_declined(tagged):
    model = _calculated(("small", "lower(email)"))
    await _save(tagged, model, {"small": [PII]})
    await _save(tagged, model)
    assert "small" not in await _tags(tagged, "customers")


async def test_an_export_loaded_into_another_store_keeps_what_was_taken_off(tagged, control_plane):
    from provisa.core.store_config import store_model

    sql = "SELECT email AS contact, email AS again FROM sales.customers"
    await _save_view(tagged, sql, "contact", "again", declined={"again": [PII]})
    # The source has lost its tag since: the view keeps the one it was given.
    await _untag(tagged, "customers", "email", PII)
    out = await store_model(tagged)
    [view] = [t for t in out["tables"] if t["table"] == "view_mail"]
    assert view["removed_copied_tags"] == {"again": [PII]}
    from provisa.core.config_loader import parse_config_dict

    given = parse_config_dict(out)
    [stated] = [a for a in given.tag_assignments if a.column_name == "contact"]
    assert (stated.tag_id, stated.table_ref) == (PII, "__derived__.views.view_mail")
    [table] = [t for t in given.tables if t.table_name == "view_mail"]
    assert table.removed_copied_tags == {"again": [PII]}


async def test_a_file_says_what_was_taken_off(tagged):
    view = _view(
        "mail",
        "SELECT email AS contact, email AS again FROM sales.customers",
        _column("contact"),
        _column("again"),
        materialize=False,
    )
    from provisa.core.config_loader import apply_config, parse_config_dict

    config = parse_config_dict(_raw([CUSTOMERS], [view]))
    [table] = [t for t in config.tables if t.view_sql]
    table.removed_copied_tags = {"again": [PII]}
    await apply_config(config, tagged)
    assert await _tags(tagged, "mail") == {"contact": {PII}}


async def _adopted(golden_animal) -> dict[str, set[str]]:
    from provisa.core import model_change
    from provisa.mv.source_tags import copy_source_tags, derived_columns

    conn, adopt = golden_animal
    before = await derived_columns(conn)
    await adopt()
    async with model_change.scope("test"):
        await copy_source_tags(conn, before, only=await _id(conn, "golden_animal"))
    return await _tags(conn, "golden_animal")


async def test_a_golden_record_has_its_sources_personal_data_and_its_entitys_identifiers(
    golden_animal,
):
    """REQ-2281: each column by what feeds it; its key is a key, and a source's identifier tag
    makes none of its attributes one."""
    conn, _adopt = golden_animal
    await _tag(conn, "animals", "animal_name", PII, "natural_language")
    # Stored alone: assigning it moves the table's columns among terms, and the fixture's chip, on
    # its Class with no tag of its own, would leave it and be no source of the entity.
    color = TagAssignment(
        tag_id=ID, object_type="column", table_id=await _id(conn, "animals"), column_name="color"
    )
    await conn.execute_core(
        insert(tag_assignments).values(
            tag_id=ID,
            base_tag_id=ID,
            object_type="column",
            table_id=color.table_id,
            column_name="color",
            object_key=color.object_key(),
            reason="Set by a steward.",
            tag_origin="person",
        )
    )
    given = await _adopted(golden_animal)
    # Which tables a record came from is told by every column that feeds it, a name's among them.
    assert given == {
        "display_name": {PII},
        "aliases": {PII},
        "sources": {PII},
        "email_address": {ID},
    }


async def test_a_golden_record_is_given_a_gained_sources_tags_once(golden_animal):
    conn, _adopt = golden_animal
    assert PII not in (await _adopted(golden_animal))["email_address"]
    await _ground_chip_two(conn)
    await _tag(conn, "strays", "chip", PII)
    assert PII in (await _adopted(golden_animal))["email_address"]
    await _untag(conn, "golden_animal", "email_address", PII)
    await _untag(conn, "golden_animal", "email_address", ID)
    assert "email_address" not in await _adopted(golden_animal)


async def test_a_golden_record_whose_definition_changes_gains_no_tag_by_it(golden_animal):
    """Every value of the entity is held in one column, which each column then reads; what its
    entity feeds it is still told apart."""
    from provisa.core import model_change
    from provisa.entities import golden, groundings
    from provisa.mv.source_tags import copy_source_tags, derived_columns

    conn, adopt = golden_animal
    before = await _adopted(golden_animal)
    assert PII not in str(before)
    await _ground_chip_two(conn)
    await _tag(conn, "strays", "chip", PII)
    columns = golden.record_columns("animal", await groundings.entity_sources(conn, "animal"))
    was = await derived_columns(conn)
    await adopt(golden.record_sql("animal", columns) + " AND h.display_name <> 'Rex'")
    async with model_change.scope("test"):
        await copy_source_tags(conn, was, only=await _id(conn, "golden_animal"))
    given = await _tags(conn, "golden_animal")
    assert {c for c, tags in given.items() if PII in tags} == {"email_address", "sources"}


async def test_an_adopted_view_is_given_tags_as_it_follows_its_entity(golden_animal):
    """REQ-1375, REQ-2281: nobody saves the view. The model build that brings it to its entity gives
    it the tags of a source and of a column it gains, once."""
    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    await _ground_chip_two(conn)
    await _tag(conn, "strays", "chip", PII)
    await _breed(conn, of_animal=True)
    await _tag(conn, "herds", "tag_number", PII)
    assert await _synced(conn)
    given = await _tags(conn, "golden_animal")
    assert PII in given["email_address"]
    assert PII in given["tag_number"]
    assert not await _synced(conn)
    await _untag(conn, "golden_animal", "email_address", PII)
    await _synced(conn)
    assert PII not in (await _tags(conn, "golden_animal")).get("email_address", set())


@pytest.mark.parametrize("taken_off", [True, False])
async def test_a_column_that_returns_to_an_adopted_view_has_the_tags_it_left_with(
    golden_animal, taken_off: bool
):
    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    await _breed(conn, of_animal=True)
    await _tag(conn, "herds", "tag_number", PII)
    await _synced(conn)
    assert PII in (await _tags(conn, "golden_animal"))["tag_number"]
    if taken_off:
        await _untag(conn, "golden_animal", "tag_number", PII)
    await _breed(conn, of_animal=False)
    await _synced(conn)
    await _breed(conn, of_animal=True)
    assert await _synced(conn)
    held = (await _tags(conn, "golden_animal")).get("tag_number", set())
    assert (PII in held) is not taken_off
    assert not await _synced(conn)
