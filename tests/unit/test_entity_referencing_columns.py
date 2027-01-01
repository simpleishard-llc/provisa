# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3b6f0a-52c7-4e18-a4d1-c80e7b25f963
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES, and 2026-12-28, THE GOLDEN RECORD
NAMES ITS SOURCES): a column an attribute is only looked up by names its table as a source under a
reference of its own (``build.referring_ref``). Another table of that name grounding a column of
that name keeps its own reference, so its reader keeps its values; and a reader of referencing
columns alone is shown no broader entity's row, however the lookup or its table changed since."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.entities.build import Grounding, Lookup, referring_ref
from provisa.entities.governance import (
    entity_value_sources,
    held_inputs,
    with_held_masks,
    with_held_rules,
)
from provisa.security.masking import mask_expression
from tests.unit import test_entities_build as build
from tests.unit import test_entity_value_visibility as vis
from tests.unit.test_entities_build import con  # noqa: F401


def _looked_up(table_name: str = "statuses") -> dict:
    """pets.code, by which an attribute is looked up in ``table_name``."""
    return {
        **vis._fed(1, "crm", "pets", "code", "attribute"),
        "lookup": {"table_id": 2, "table_name": table_name, "column_name": "label"},
    }


def _recorded(*declared: dict) -> list[dict]:
    """What a build of ``declared`` records (``store.record_value_sources``)."""
    return [
        {"ref": ref, "table_id": table_id, "column_name": column}
        for ref, columns in sorted(entity_value_sources(vis._entity(), declared, {}).items())
        for table_id, column in sorted(columns)
    ]


def _values_rule(entity: dict, declared: list[dict], tables: list[dict], role: str) -> str:
    inputs = held_inputs([entity], declared, vis._IDS, tables, {})
    rules = with_held_rules([], tables, inputs, vis._roles("a", "b"), {})
    return vis._where(rules, role, vis._VALUES)


def _pets_and_statuses(code: str, label: str) -> list[dict]:
    """Both tables, with the one reader of each column."""
    return [
        vis._table(1, "crm", "pets", {"code": [code]}),
        vis._table(2, "crm", "statuses", {"label": [label]}),
    ]


# -- two tables of one name, one grounding the column the other is looked up by ---------------------


def _two_pets(con) -> None:  # noqa: F811
    for schema in ("s1", "s3", "r"):
        con.execute(f"CREATE SCHEMA {schema}")
    con.execute("CREATE TABLE s1.pets (id INTEGER, pet_name VARCHAR, code VARCHAR)")
    con.execute("INSERT INTO s1.pets VALUES (1, 'Rex', 'A')")
    con.execute("CREATE TABLE s3.pets (id INTEGER, code VARCHAR)")
    con.execute("INSERT INTO s3.pets VALUES (7, 'Fido')")
    con.execute("CREATE TABLE r.statuses (code VARCHAR, label VARCHAR)")
    con.execute("INSERT INTO r.statuses VALUES ('A', 'Adopted')")


def _pet(schema: str, domain: str, column: str, role: str, space=None, lookup=None) -> Grounding:
    return Grounding(
        domain_id=domain,
        table_name="pets",
        table_ref=exp.table_("pets", db=schema, quoted=True),
        key_columns=("id",),
        table_alias={"s1": "clinic_pets", "s3": "shop_pets"}[schema],
        column_name=column,
        role=role,
        key_space=space,
        survivorship=None if lookup is None else "most_complete",
        lookup=lookup,
    )


@pytest.mark.parametrize("state", ["never built", "built", "built, lookup withdrawn"])
@pytest.mark.parametrize("role", ["name", "identifier"])
@pytest.mark.parametrize("domain", ["billing", "crm"], ids=["two domains", "one domain"])
def test_q4_reader_of_the_other_table_keeps_its_own_values(con, domain, role, state):  # noqa: F811
    """Role b reads shop_pets alone, whose code is a name or an identifier; clinic_pets' code is
    what its status is looked up by."""
    _two_pets(con)
    label = Lookup(
        relationship="r",
        table_name="statuses",
        table_ref=exp.table_("statuses", db="r", quoted=True),
        key_column="code",
        column_name="label",
    )
    groundings = [
        _pet("s1", "crm", "pet_name", "name"),
        _pet("s3", domain, "code", role, "email_address" if role == "identifier" else None),
        _pet("s1", "crm", "code", "attribute", "statuses.label", label),
    ]
    declared = [
        vis._fed(1, "crm", "pets", "pet_name"),
        vis._fed(3, domain, "pets", "code", role),
        _looked_up(),
    ]
    recorded = [] if state == "never built" else _recorded(*declared)
    if state == "built, lookup withdrawn":
        groundings.pop()
        declared.pop()
    build._refresh(con, groundings)
    con.execute(
        "INSERT INTO values_party (hub_key, role, key_space, value) "
        "VALUES ('h', 'broader', 'x', 'BROADER')"
    )
    tables = [
        vis._table(1, "crm", "pets", {"id": ["a"], "pet_name": ["a"], "code": ["a"]}),
        vis._table(2, "ref", "statuses", {"code": ["a"], "label": ["a"]}),
        vis._table(3, domain, "pets", {"id": ["a", "b"], "code": ["a", "b"]}),
    ]
    entity = vis._entity(value_sources=recorded)
    where = _values_rule(entity, declared, tables, "b")
    told = con.execute(f"SELECT role, value FROM values_party WHERE {where}").fetchall()
    [own] = [value for of, value in told if of == role]
    assert own.lower() == "fido"
    assert ("broader", "BROADER") in told
    # Its own table's name, and nothing of the other's.
    assert [value for of, value in told if of == "source"] == ["shop_pets"]
    assert not {"rex", "Adopted", "clinic_pets"} & {value for _of, value in told}

    inputs = held_inputs([entity], declared, vis._IDS, tables, {})
    masks = with_held_masks([], tables, inputs, vis._roles("a", "b"), {})
    rule = masks[(vis._HUB, "b")]["display_name"][0]
    name = mask_expression(rule, exp.column("display_name"), "varchar").sql("duckdb")
    hub = {n for (n,) in con.execute(f"SELECT {name} FROM hub_party WHERE NOT retired").fetchall()}
    assert hub == ({None, "Fido"} if role == "name" else {None})


# -- the broader entities' rows ---------------------------------------------------------------------


def test_q2_a_withdrawn_canonical_column_beside_its_alias_list():
    entity = vis._entity(
        alias_lists=[{"table_id": 5, "alias_column": "nick", "canonical_column": "canon"}],
        value_sources=[{"ref": "nicknames.canon", "table_id": 5, "column_name": "canon"}],
    )
    tables = [
        vis._table(5, "crm", "nicknames", {"canon": ["b"], "nick": ["a"]}),
        vis._table(1, "crm", "pets", {"x": ["a"]}),
    ]
    assert "broader" in _values_rule(entity, [vis._fed(1, "crm", "pets", "x")], tables, "b")


def test_q2_a_column_once_grounded_itself_and_still_a_reference():
    entity = vis._entity(
        value_sources=_recorded(_looked_up(), vis._fed(1, "crm", "pets", "code", "name"))
    )
    assert "broader" in _values_rule(entity, [_looked_up()], _pets_and_statuses("b", "a"), "b")


def test_q2_a_renamed_lookup_table():
    entity = vis._entity(value_sources=_recorded(_looked_up("status_old")))
    assert "broader" in _values_rule(entity, [_looked_up()], _pets_and_statuses("b", "b"), "b")


def test_q2_the_same_role_reading_the_lookup_whole_after_a_rename_in_the_built_table():
    """Role a reads every column there is; the entity's only source is the lookup."""
    entity = vis._entity(value_sources=_recorded(_looked_up("status_old")))
    assert "broader" in _values_rule(entity, [_looked_up()], _pets_and_statuses("a", "a"), "a")


def test_q2_an_unknown_lookup_source_gives_no_broader_rows():
    entity = vis._entity(
        value_sources=[{"ref": "statuses.label", "table_id": None, "column_name": None}]
    )
    where = _values_rule(entity, [_looked_up()], _pets_and_statuses("b", "a"), "b")
    assert "broader" not in where
    # What it does read, it is told of.
    assert referring_ref("pets.code") in where
