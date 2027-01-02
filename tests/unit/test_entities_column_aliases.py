# Copyright (c) 2026 Kenneth Stott
# Canary: 0d5b7e2a-4c19-4f63-9a8e-6b2f1c3d7e54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 (amended 2026-12-03, ALIASES FROM A COLUMN): an alias column's values are read on the
serving engine -- one per value, one per element of an array, or the text split on the grounding's
literal separator -- in each engine's own form of PostgreSQL's ``unnest`` and ``string_to_array``
(the polyfill grid's), never a form the entities code writes per engine. A grounding takes the
alias role with a separator only on a text column."""

# Requirements: REQ-2281, REQ-2236

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.entities.build import Grounding, observation_select, transpiled
from provisa.entities.groundings import check_role
from provisa.entities.model import Entity, EntityRefused

PARTY = Entity(name="party")
# REQ-2281 (amended 2026-12-02): a table's rows are located by its key.
KEY = ("id",)
COMPANIES = exp.table_("companies", quoted=True)
NAME = Grounding("crm", "companies", COMPANIES, "cname", "name", key_columns=KEY)


def _alias(**kw) -> Grounding:
    return Grounding("crm", "companies", COMPANIES, "aka", "alias", key_columns=KEY, **kw)


def _select(dialect: str, alias: Grounding) -> str:
    select = observation_select(PARTY, [NAME, alias], "crm")
    assert select is not None
    [sql] = transpiled([select], dialect)
    return sql


SPLIT_FORMS = {
    # A statement built as a tree, written as PostgreSQL's generator spells it (REQ-913).
    "postgres": ("UNNEST(STRING_TO_ARRAY(CAST(\"aka\" AS TEXT), ';'))",),
    "duckdb": ("UNNEST(", "STR_SPLIT("),
    "trino": ("CROSS JOIN UNNEST(", "SPLIT("),
    "clickhouse": ("arrayJoin(", "splitByString("),
}


@pytest.mark.parametrize("dialect", sorted(SPLIT_FORMS))
def test_a_separator_is_split_in_each_engines_own_form(dialect):
    sql = _select(dialect, _alias(separator=";"))
    for form in SPLIT_FORMS[dialect]:
        assert form in sql, (form, sql)


ARRAY_FORMS = {
    "postgres": ('UNNEST("aka")',),
    "duckdb": ('UNNEST("aka")',),
    "trino": ('CROSS JOIN UNNEST("aka")',),
    "clickhouse": ('arrayJoin("aka")',),
}


@pytest.mark.parametrize("dialect", sorted(ARRAY_FORMS))
def test_an_array_column_is_read_one_element_each_in_each_engines_own_form(dialect):
    sql = _select(dialect, _alias(array=True))
    for form in ARRAY_FORMS[dialect]:
        assert form in sql, (form, sql)


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "trino", "clickhouse"])
def test_a_text_alias_column_is_read_one_alias_per_value(dialect):
    sql = _select(dialect, _alias())
    assert "unnest" not in sql.lower() and "arrayjoin" not in sql.lower()


def test_the_alias_role_takes_no_key_space_and_a_separator_only_for_itself():
    check_role("alias", None, ";")
    check_role("alias", None, None)
    with pytest.raises(EntityRefused) as refused:
        check_role("alias", "lei", None)
    assert refused.value.code == "entity.bad_key_space"
    with pytest.raises(EntityRefused) as refused:
        check_role("name", None, ";")
    assert refused.value.code == "entity.separator_without_alias"
    with pytest.raises(EntityRefused) as refused:
        check_role("alias", None, "")
    assert refused.value.code == "entity.empty_separator"


def test_the_scanners_vocabulary_holds_an_entitys_column_aliases(monkeypatch):
    # REQ-2282: column aliases join the text scanner's vocabulary as steward aliases do; one the
    # column data maps to two names does not, and the steward's alias wins.
    import asyncio

    from provisa.api import _entity_tables, _entity_text
    from provisa.entities import groundings, hub_keys, runner, store
    from provisa.entities.text import builtin
    from provisa.entities.text import patterns as pl

    async def list_entities(conn):
        return [{"name": "party", "term_id": 3, "text_term": False}]

    async def entity_for_build(conn, name):
        return Entity(name="party", aliases={"big co": "bigco holdings"})

    async def entity_sources(conn):
        return [{"entity": "party", "domain_id": "crm"}, {"entity": "party", "domain_id": "ap"}]

    async def hub_rows(state, name):
        return (), ()

    async def identifiers(state, name):
        return (("k1", "lei", "HWUPKR0MPOU8FGXBT394"),)

    asked: list[tuple] = []

    async def read_column_aliases(store_, name, domains):
        asked.append((name, domains))
        return [
            {"alias": "ibm", "canonical": "international business machines", "conflict": False},
            {"alias": "acme", "canonical": "acme industries", "conflict": True},
            {"alias": "acme", "canonical": "acme labs", "conflict": True},
            {"alias": "big co", "canonical": "big company", "conflict": False},
        ]

    async def of_names(conn, entity, names):
        return {name: f"key of {entity} {name}" for name in names}

    built: list[list[pl.EntityValues]] = []

    def build(entities, terms, tables):
        built.append(list(entities))
        return None

    class _Conn:
        async def execute_core(self, stmt):
            class _Rows:
                def fetchall(self):
                    return []

                def scalar(self):
                    return None

            return _Rows()

    monkeypatch.setattr(store, "list_entities", list_entities)
    monkeypatch.setattr(store, "entity_for_build", entity_for_build)
    monkeypatch.setattr(groundings, "entity_sources", entity_sources)
    monkeypatch.setattr(_entity_text, "_hub_rows", hub_rows)
    monkeypatch.setattr(_entity_text, "_identifiers", identifiers)
    monkeypatch.setattr(runner, "read_column_aliases", read_column_aliases)
    monkeypatch.setattr(_entity_tables, "entity_store", lambda state, reason: object())
    monkeypatch.setattr(builtin, "TYPES", ())
    monkeypatch.setattr(pl, "build", build)
    monkeypatch.setattr(hub_keys, "of_names", of_names)
    asyncio.run(_entity_text.load_patterns(object(), _Conn()))  # type: ignore[arg-type]
    assert asked == [("party", ["ap", "crm"])]
    [[party]] = built
    assert party.aliases == {
        "ibm": "international business machines",
        "big co": "bigco holdings",
    }
    assert party.identifiers == (("k1", "lei", "HWUPKR0MPOU8FGXBT394"),)
    # REQ-2394: no hub row holds either name, so each is keyed by the key held for it.
    assert party.unheld == {
        name: f"key of party {name}"
        for name in ("bigco holdings", "international business machines")
    }
