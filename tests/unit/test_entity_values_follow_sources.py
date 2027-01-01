# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e5a91-2b84-4f63-9d1e-6a3f8b2c4e17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): a role sees a value of an entity's
hub or values table only where it reads the column the value came from whole -- served, in a
domain it reaches, with no mask and no row rule on it, and of a view, nothing narrowed behind it.
Any other value, and one whose source cannot be told, is withheld. A value of a retired hub row is
judged by the column it came from after that column stops feeding the entity. Every role is given
the rule, one reading every source whole too, so a row of a source the rules do not know is
withheld; a row naming no source of its own is shown only to a role reading one of the entity's
sources whole."""

# Requirements: REQ-203, REQ-2281

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import provisa.api.app as appmod

from provisa.entities.build import STEWARDS_ALIAS, matched_ref, referring_ref
from provisa.entities.governance import (
    NAME_FIELDS,
    HeldInput,
    entity_value_sources,
    held_inputs,
    held_whole,
    value_inputs,
    with_held_masks,
    with_held_rules,
)
from provisa.entities import store
from provisa.entities.served import HUB, VALUES
from provisa.security.masking import MaskingRule, MaskType
from tests.unit.test_entities_router import _create, plane  # noqa: F401

_HUB = 9101
_VALUES = 9102
_CUSTOMERS = 7
_ACCOUNTS = 8
_IDS = {(HUB, "party"): _HUB, (VALUES, "party"): _VALUES}

_DECLARED = [
    {"entity": "party", "table_id": _CUSTOMERS, "domain_id": "crm", "table_name": "customers",
     "column_name": "name", "role": "name", "lookup": None},
    {"entity": "party", "table_id": _ACCOUNTS, "domain_id": "billing", "table_name": "accounts",
     "column_name": "email", "role": "identifier", "lookup": None},
]  # fmt: skip


def _entity(**extra) -> dict:
    return {"name": "party", "alias_lists": [], "value_sources": [], **extra}


def _table(tid: int, domain: str, name: str, column: str, readers: list[str]) -> dict:
    return {
        "id": tid,
        "domain_id": domain,
        "table_name": name,
        "columns": [
            {"column_name": "id", "visible_to": ["a", "b"]},
            {"column_name": column, "visible_to": readers},
        ],
    }


def _tables(email_readers: tuple[str, ...] = ("a", "b")) -> list[dict]:
    return [
        _table(_CUSTOMERS, "crm", "customers", "name", ["a", "b"]),
        _table(_ACCOUNTS, "billing", "accounts", "email", list(email_readers)),
    ]


def _roles(*ids: str, reach: tuple[str, ...] = ("*",)) -> list[dict]:
    return [{"id": i, "domain_access": list(reach)} for i in ids]


def _inputs(entity: dict | None = None, tables: list[dict] | None = None) -> list[HeldInput]:
    return held_inputs([entity or _entity()], _DECLARED, _IDS, tables or _tables(), {})


def _rule(rules: list[dict], role: str, table_id: int) -> str | None:
    found = [r for r in rules if r["role_id"] == role and r["table_id"] == table_id]
    assert len(found) <= 1, found
    return found[0]["filter_expr"].sql(dialect="postgres") if found else None


def _withholds(rules: list[dict], role: str, table_id: int, ref: str) -> bool:
    """Whether ``role`` is given a rule on ``table_id`` that shows no row of source ``ref``."""
    rule = _rule(rules, role, table_id)
    return rule is not None and f"'{ref}'" not in rule


def _shows(rules: list[dict], role: str, table_id: int, ref: str) -> bool:
    """Whether ``role``'s rule on ``table_id`` shows the rows of source ``ref``."""
    rule = _rule(rules, role, table_id)
    return rule is not None and f"'{ref}'" in rule


def _named(
    role: str,
    table_id: int,
    inputs: list[HeldInput],
    tables: list[dict],
    resolved: list[dict] | None = None,
) -> set[str] | None:
    """The sources of the hub names ``role`` is shown, served every row of the hub (REQ-2281,
    amended 2026-12-23); None where it is given none without its name."""
    masks = with_held_masks(resolved or [], tables, inputs, _roles(role), {})
    given = masks.get((table_id, role))
    if given is None:
        return None
    assert set(given) == set(NAME_FIELDS)
    [refs] = {rule.only_from for rule, _ in given.values()}
    return set(refs or ())


def _values_read(rule: str | None) -> list[tuple]:
    """The values rows a reader is given under ``rule``."""
    db = duckdb.connect()
    db.execute("CREATE TABLE v (hub_key TEXT, role TEXT, value TEXT, source_ref TEXT)")
    db.execute(
        "INSERT INTO v VALUES ('h1', 'name', 'acme', 'customers.name'), "
        "('h1', 'identifier', 'a@x.com', 'accounts.email'), "
        "('h1', 'name', 'old', NULL), ('h1', 'name', 'stranger', 'elsewhere.name'), "
        "('h1', 'broader', 'h9', NULL)"
    )
    where = "" if rule is None else " WHERE " + sqlglot.transpile(rule, "postgres", "duckdb")[0]
    return sorted(db.execute(f"SELECT value FROM v{where}").fetchall())


def test_a_role_reading_every_source_whole_is_given_the_rule_of_every_known_source():
    # A row naming a source the rules do not know (recorded by a build after this schema build),
    # or none (a NULL source_ref, written before sources were recorded), is withheld from it too.
    rules = with_held_rules([], _tables(), _inputs(), _roles("a"), {})
    values = _rule(rules, "a", _VALUES)
    # The last names a customer's name an alias of a steward's was matched by: read from every
    # source of the entity.
    known = (
        """('accounts.email', 'customers.name', 'customers.name matched by a steward''s alias')"""
    )
    assert values == f"(role = 'broader') OR (source_ref IN {known})"
    assert _values_read(values) == [("a@x.com",), ("acme",), ("h9",)]
    assert _rule(rules, "a", _HUB) == (f"(display_source IS NULL) OR (display_source IN {known})")


def test_a_role_reading_no_source_whole_is_shown_no_value_and_no_name():
    # A broader row names no source of its own: shown only to a role reading at least one of the
    # entity's sources whole. A hub row is served to every role, without its name.
    roles = _roles("a", reach=("hr",))
    rules = with_held_rules([], _tables(), _inputs(), roles, {})
    assert _rule(rules, "a", _VALUES) == "FALSE"
    assert _rule(rules, "a", _HUB) is None
    masks = with_held_masks([], _tables(), _inputs(), roles, {})
    assert {rule.only_from for rule, _ in masks[(_HUB, "a")].values()} == {()}


def test_a_role_reading_every_source_whole_reads_the_hub_and_values_whole():
    # What a read of their values (an alias review's hub names) judges them by in place of the
    # rule: every source read whole, and no rule resolved for the table before.
    resolved = [
        {"role_id": "c", "table_id": _HUB, "filter_expr": sqlglot.parse_one("retired = FALSE"),
         "right": "R"},
    ]  # fmt: skip
    tables = [
        _table(_CUSTOMERS, "crm", "customers", "name", ["a", "b", "c"]),
        _table(_ACCOUNTS, "billing", "accounts", "email", ["a", "c"]),
    ]
    whole = held_whole(resolved, tables, _inputs(), _roles("a", "b", "c"), {})
    assert whole == frozenset({("a", _HUB), ("a", _VALUES), ("c", _VALUES)})


def test_a_value_of_a_column_the_role_is_not_served_is_withheld():
    rules = with_held_rules([], _tables(email_readers=("a",)), _inputs(), _roles("a", "b"), {})
    assert _shows(rules, "a", _VALUES, "accounts.email")
    values = _rule(rules, "b", _VALUES)
    assert values == "(role = 'broader') OR (source_ref IN ('customers.name'))"
    # The broader entities' hub rows are no copied value; a value whose source cannot be told,
    # or of a source no build recorded, is withheld with the rest.
    assert _values_read(values) == [("acme",), ("h9",)]
    assert _rule(rules, "b", _HUB) is None
    tables = _tables(email_readers=("a",))
    assert _named("b", _HUB, _inputs(), tables) == {"customers.name"}
    assert _named("a", _HUB, _inputs(), tables) is None


def test_a_value_of_a_domain_the_role_does_not_reach_is_withheld():
    rules = with_held_rules([], _tables(), _inputs(), _roles("a", reach=("crm",)), {})
    assert _withholds(rules, "a", _VALUES, "accounts.email")


def test_a_masked_source_column_withholds_its_values():
    masks = {(_ACCOUNTS, "a"): {"email": (MaskingRule(mask_type=MaskType.constant), "varchar")}}
    rules = with_held_rules([], _tables(), _inputs(), _roles("a"), masks)
    assert _rule(rules, "a", _VALUES) == "(role = 'broader') OR (source_ref IN ('customers.name'))"


def test_a_row_rule_on_a_source_table_withholds_its_values():
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "filter_expr": sqlglot.parse_one("id > 1"),
         "right": "R"},
    ]  # fmt: skip
    rules = with_held_rules(resolved, _tables(), _inputs(), _roles("a"), {})
    assert _withholds(rules, "a", _VALUES, "customers.name")


def test_a_rule_already_on_the_hub_still_holds():
    resolved = [
        {"role_id": "a", "table_id": _HUB, "filter_expr": sqlglot.parse_one("retired = FALSE"),
         "right": "R"},
    ]  # fmt: skip
    tables = _tables(email_readers=("b",))
    rules = with_held_rules(resolved, tables, _inputs(), _roles("a"), {})
    assert _rule(rules, "a", _HUB) == "retired = FALSE"
    assert _named("a", _HUB, _inputs(), tables, resolved) == {"customers.name"}
    # One reading every source is given their rule beside its own.
    rules = with_held_rules(resolved, _tables(), _inputs(), _roles("a"), {})
    assert (_rule(rules, "a", _HUB) or "").startswith(
        "(retired = FALSE) AND ((display_source IS NULL) OR (display_source IN ("
    )


def test_a_source_that_is_a_view_is_judged_by_the_tables_behind_it():
    view = 12
    tables = [*_tables(), _table(view, "crm", "v_customers", "name", ["a"])]
    declared = [
        {"entity": "party", "table_id": view, "domain_id": "crm", "table_name": "v_customers",
         "column_name": "name", "role": "name", "lookup": None},
    ]  # fmt: skip
    inputs = held_inputs([_entity()], declared, _IDS, tables, {view: frozenset({8})})
    masks = {(_ACCOUNTS, "a"): {"id": (MaskingRule(mask_type=MaskType.constant), "varchar")}}
    rules = with_held_rules([], tables, inputs, _roles("a"), masks)
    assert _withholds(rules, "a", _VALUES, "v_customers.name")
    # A view whose tables cannot be told withholds its values.
    unknown = held_inputs([_entity()], declared, _IDS, tables, {view: None})
    rules = with_held_rules([], tables, unknown, _roles("a"), {})
    assert _withholds(rules, "a", _VALUES, "v_customers.name")


def test_a_retired_rows_value_is_judged_by_the_column_it_came_from():
    # The build recorded accounts.name, which feeds the entity no more: a retired hub row's name
    # from it is still judged by that column, and the approval hook is still asked for its table.
    recorded = _entity(
        value_sources=[{"ref": "legacy.name", "table_id": 30, "column_name": "name"}]
    )
    legacy = _table(30, "billing", "legacy", "name", ["a"])
    tables = [*_tables(), legacy]
    assert entity_value_sources(recorded, _DECLARED, {t["id"]: t for t in tables}) == {
        "customers.name": frozenset({(_CUSTOMERS, "name")}),
        "accounts.email": frozenset({(_ACCOUNTS, "email")}),
        "legacy.name": frozenset({(30, "name")}),
        matched_ref("customers.name", STEWARDS_ALIAS): frozenset(
            {(_CUSTOMERS, "name"), (_ACCOUNTS, "email"), (30, "name")}
        ),
    }
    rules = with_held_rules([], tables, _inputs(recorded, tables), _roles("a", "b"), {})
    assert _shows(rules, "a", _HUB, "legacy.name")
    assert _named("b", _HUB, _inputs(recorded, tables), tables) == {
        "customers.name",
        "accounts.email",
    }
    asked = value_inputs([recorded], _DECLARED, _IDS)
    assert 30 in asked[_HUB] and 30 in asked[_VALUES]


def test_a_source_no_column_is_known_for_is_withheld():
    # A row naming a source its build found no column for (one ungrounded before sources were
    # recorded) is withheld from every role, as none reads it whole.
    recorded = _entity(value_sources=[{"ref": "old.name", "table_id": None, "column_name": None}])
    rules = with_held_rules([], _tables(), _inputs(recorded), _roles("a"), {})
    assert _rule(rules, "a", _VALUES) == (
        "(role = 'broader') OR (source_ref IN ('accounts.email', 'customers.name'))"
    )


def test_a_recorded_column_whose_table_is_gone_is_withheld():
    recorded = _entity(value_sources=[{"ref": "gone.name", "table_id": 31, "column_name": "name"}])
    assert _named("a", _HUB, _inputs(recorded), _tables()) == {"customers.name", "accounts.email"}


def test_an_alias_list_and_a_lookup_name_their_columns():
    entity = _entity(
        alias_lists=[{"table_id": _CUSTOMERS, "canonical_column": "name", "alias_column": "aka"}]
    )
    looked_up = [
        {"entity": "party", "table_id": _ACCOUNTS, "domain_id": "billing", "table_name": "accounts",
         "column_name": "region_id", "role": "attribute",
         "lookup": {"table_id": 40, "table_name": "regions", "column_name": "label"}},
    ]  # fmt: skip
    sources = entity_value_sources(entity, looked_up, {t["id"]: t for t in _tables()})
    assert sources == {
        "customers.aka": frozenset({(_CUSTOMERS, "aka"), (_CUSTOMERS, "name")}),
        "regions.label": frozenset({(40, "label"), (_ACCOUNTS, "region_id")}),
        # What a source row names accounts by: its own column, as the reference it only is.
        referring_ref("accounts.region_id"): frozenset({(_ACCOUNTS, "region_id")}),
    }


_PERSON_IDS = {(HUB, "person"): 9201, (VALUES, "person"): 9202}


def _person(*texts: tuple[int, str]) -> dict:
    """An entity whose names were all found in text, in ``texts``."""
    recorded = [{"ref": "text:found", "table_id": t, "column_name": c} for t, c in texts]
    return {"name": "person", "alias_lists": [], "value_sources": recorded}


def test_a_found_name_is_judged_by_every_text_recorded():
    tables = _tables(email_readers=("a",))
    person = _person((_CUSTOMERS, "name"), (_ACCOUNTS, "email"))
    inputs = held_inputs([person], [], _PERSON_IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a", "b"), {})
    assert _shows(rules, "a", 9201, "text:found")
    assert _named("b", 9201, inputs, tables) == set()


def test_with_no_text_recorded_a_found_name_is_withheld_from_every_role():
    tables = _tables(email_readers=("a",))
    none = held_inputs([_person()], [], _PERSON_IDS, tables, {})
    assert _named("a", 9201, none, tables) == set()


@pytest.mark.asyncio
async def test_a_text_scanned_no_more_still_judges_the_names_found_in_it(
    plane,  # noqa: F811
    monkeypatch,
):
    from types import SimpleNamespace

    from provisa.entities.text import found
    from provisa.entities.text.ner import ADD, Proposal

    _term_id, ids = plane
    text = SimpleNamespace(table_id=ids["accounts"], column_name="email")
    scanned = [text]

    async def load_targets(_conn):
        return scanned

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    async with appmod.state.model_db.acquire() as conn:
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Ada", 0.9, ADD, (0, 3))],
            {("text_person", "Ada"): "ada"},
            text,
        )
        scanned = []  # the column is untagged
        await store.record_value_sources(conn, "person", ())
        assert await found.found_texts(conn) == [(ids["accounts"], "email")]
        person = await store.get_entity(conn, "person")
    assert person["value_sources"] == [
        {"ref": "text:found", "table_id": ids["accounts"], "column_name": "email"}
    ]


@pytest.mark.asyncio
async def test_a_build_records_each_column_it_reads_and_each_source_its_rows_name(plane):  # noqa: F811
    # Before a build reads them, every column feeding the entity; after it, every source its hub
    # and values rows name that no column is known for. Neither is ever dropped, so a retired
    # row is judged by the column it came from after that column stops feeding the entity.
    term_id, ids = plane
    await _create(term_id)
    feeding = [
        {"ref": "accounts.email", "table_id": ids["accounts"], "column_name": "email"},
        {"ref": "customers.email", "table_id": ids["customers"], "column_name": "email"},
    ]
    unknown = {"ref": "gone.name", "table_id": None, "column_name": None}
    async with appmod.state.model_db.acquire() as conn:
        await store.record_value_sources(conn, "party", ())
        assert (await store.get_entity(conn, "party"))["value_sources"] == feeding
        await store.record_value_sources(conn, "party", ["customers.email", "gone.name"])
        assert (await store.get_entity(conn, "party"))["value_sources"] == [*feeding, unknown]
        await store.record_value_sources(conn, "party", ())
        recorded = await store.get_entity(conn, "party")
    assert recorded["value_sources"] == [*feeding, unknown]
    assert entity_value_sources(recorded, [], {})["gone.name"] == frozenset()


@pytest.mark.asyncio
async def test_a_build_of_a_missing_entity_records_no_source_and_says_so(plane):  # noqa: F811
    from provisa.entities.model import EntityRefused

    async with appmod.state.model_db.acquire() as conn:
        with pytest.raises(EntityRefused) as refused:
            await store.record_value_sources(conn, "nobody", ())
    assert refused.value.code == "entity.not_found"


@pytest.mark.asyncio
async def test_a_text_untagged_while_it_is_scanned_judges_the_names_found_in_it(
    plane,  # noqa: F811
    monkeypatch,
):
    # REQ-2281 (amended 2026-12-14): the scan of customers.email settles a name after the column
    # was untagged and the schema rebuilt. The column is recorded as the name's source by the scan
    # itself, and the schema is rebuilt before the hub is, so the hub's rule is read from it.
    from provisa.api import _entity_tables, _entity_text
    from provisa.entities.text import found
    from provisa.entities.text.ner import ADD, REVIEW, Proposal
    from provisa.entities.text.scope import ScanTarget

    _term_id, ids = plane
    text = ScanTarget(ids["customers"], "pg", "public", "customers", "crm", "email")
    other = ScanTarget(ids["accounts"], "pg", "public", "accounts", "billing", "email")
    tagged, did = [text, other], []

    async def load_targets(_conn):
        return tagged

    async def rebuild():
        did.append("rebuild")

    async def refresh_entities(names, *, edges):
        did.append(("refresh", names, edges))

    async def serve(_state):
        did.append("serve")

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    monkeypatch.setattr(appmod, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh_entities)

    async def told():
        did.append("terms")

    async def no_hub(_state, _name):
        return (), ()

    monkeypatch.setattr(_entity_text, "_serve_new_link_tables", serve)
    monkeypatch.setattr(_entity_text, "terms_changed", told)
    # The entity made for the name has no hub until it is refreshed.
    monkeypatch.setattr(_entity_text, "_hub_rows", no_hub)

    source = _entity_text.EngineTextSource(appmod.state)
    await source.settle(text, [Proposal("text_person", "Ada Lovelace", 0.9, REVIEW, (0, 12))])
    async with appmod.state.model_db.acquire() as conn:
        # Only the text the name was found in, not every text scanned.
        assert await found.found_sources(conn) == {"text_person": {(ids["customers"], "email")}}
    await _entity_text._after_scan(appmod.state, source)
    assert did == ["serve"]  # tagged still: the schema already judges its names by it

    did.clear()
    tagged = [other]
    source = _entity_text.EngineTextSource(appmod.state)
    await source.settle(text, [Proposal("text_organization", "Globex", 0.9, ADD, (0, 6))])
    async with appmod.state.model_db.acquire() as conn:
        assert (ids["customers"], "email") in await found.found_texts(conn)
    await _entity_text._after_scan(appmod.state, source)
    assert did == ["rebuild", ("refresh", {"organization"}, False), "terms", "serve"]
