# Copyright (c) 2026 Kenneth Stott
# Canary: 9c2f4e81-3a6b-4d07-b5e2-7f18a3c6d940
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ENTITIES ARE DECLARED IN CONFIG; AN ENTITY IS A PROPERTY OF ITS
TERM): an entity is model, as a table and a relationship are, and is the entity block of its class
term. A configuration declares on the term its kind, groundings with their roles, canonical
sources, normalization rules, aliases and negative aliases, thresholds, blocking and closed
setting; an apply writes it through the entities store; the store writes it back out on the term as
declared; a declaration the store refuses is refused naming the entity; an entity a steward edits
through the admin API is written back out as edited; and retiring the term retires its entity. A
real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2281, REQ-2374, REQ-2475

from __future__ import annotations

import contextlib
import types
from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    entity_groundings,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.entities import store
from provisa.entities.crosswalk import COLUMNS
from tests.unit.gate_identity import serve_every_column

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


ENTITY: dict[str, Any] = {
    "groundings": [
        {"table": "accounts", "column": "holder", "role": "name"},
        {
            "table": "customers",
            "column": "email",
            "role": "identifier",
            "key_space": "email_address",
        },
        # REQ-2141 (amended 2026-12-07): the full name is an identifier of the customers (tagged at
        # first registration), so it follows their Class, customer, a kind of party, and is never
        # moved to party by hand: the grounding names the narrower term it stays on.
        {"table": "customers", "column": "full_name", "role": "name", "term": "customer"},
        # REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): no grounding is an attribute.
        {"table": "customers", "column": "tier", "role": "alias"},
    ],
    "canonical": [{"table": "customers", "column": "full_name"}],
    "normalization": {
        "name": ["trim", "fold_name"],
        "identifier": {"email_address": ["lowercase"]},
    },
    "aliases": [{"alias": "bobby", "canonical": "robert"}],
    "negative_aliases": [{"alias": "applepie", "reason": "a vendor, never a party"}],
    "disclosure": "hidden",
    "survivorship": "most_recent",
    "fuzzy_threshold": 0.9,
    "name_frequency_threshold": 0.05,
    "blocking_keys": ["phonetic", "prefix:3"],
    "block_size_limit": 50,
    "hub_size_limit": 60,
    "closed": True,
}


def _table(domain: str, table: str, columns: list[str]) -> dict[str, Any]:
    return {
        "source_id": "crm",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {"name": "id", "data_type": "integer", "is_primary_key": True, "visible_to": ["r"]},
            *({"name": c, "data_type": "varchar", "visible_to": ["r"]} for c in columns),
        ],
    }


TERM: dict[str, Any] = {
    "name": "party",
    "definition": "Someone we deal with",
    "domains": ["entities"],
}
#: The customers' Class term (REQ-2141), a kind of party, so the party entity's groundings reach
#: the identifiers it holds.
CUSTOMER: dict[str, Any] = {
    "name": "customer",
    "definition": "A party who buys from us",
    "domains": ["sales"],
    "edges": [{"to": "party", "rel_type": "KIND_OF"}],
}


def _raw(*blocks: dict[str, Any] | None) -> dict[str, Any]:
    """A configuration whose ``party`` term carries each of ``blocks`` (None: none) as its entity
    block, one term entry per block."""
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}, {"id": "billing"}],
        "roles": [
            {
                "id": "r",
                "description": "Reads.",
                "capabilities": [],
                "domain_access": ["sales", "billing"],
            }
        ],
        "glossary_terms": [
            CUSTOMER,
            *(TERM if block is None else {**TERM, "entity": block} for block in blocks or (None,)),
        ],
        "tables": [
            _table("sales", "customers", ["full_name", "email", "tier"]),
            _table("billing", "accounts", ["holder"]),
        ],
    }


def _blocks(model: dict[str, Any]) -> list[dict[str, Any]]:
    """The entity blocks a written model states, on its terms."""
    return [t["entity"] for t in model["glossary_terms"] if "entity" in t]


@contextlib.asynccontextmanager
async def _store(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    async with control_plane.org().acquire() as conn:
        yield conn


async def _apply(conn, raw: dict[str, Any]) -> None:
    from provisa.core.config_loader import apply_config, parse_config_dict

    await apply_config(parse_config_dict(raw), conn)


async def _grounded(conn) -> set[tuple[str, str, str, str | None, str | None]]:
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.table_name,
                entity_groundings.c.column_name,
                entity_groundings.c.role,
                entity_groundings.c.key_space,
                entity_groundings.c.survivorship,
            ).join(registered_tables, registered_tables.c.id == entity_groundings.c.table_id)
        )
    ).fetchall()
    return {tuple(r) for r in rows}


async def test_a_declared_entity_is_created_with_its_groundings_aliases_and_rules(
    control_plane, monkeypatch
):
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw(ENTITY))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["definition"] == "Someone we deal with"
        assert entity["normalization"] == {
            "name": ["trim", "fold_name"],
            "identifier": {"email_address": ["lowercase"]},
        }
        assert (entity["disclosure"], entity["survivorship"]) == ("hidden", "most_recent")
        assert (entity["fuzzy_threshold"], entity["name_frequency_threshold"]) == (0.9, 0.05)
        assert (entity["blocking_keys"], entity["block_size_limit"]) == (
            ["phonetic", "prefix:3"],
            50,
        )
        assert entity["closed"] is True
        assert await _grounded(conn) == {
            ("customers", "full_name", "name", None, None),
            ("customers", "email", "identifier", "email_address", None),
            ("customers", "tier", "alias", None, None),
            ("accounts", "holder", "name", None, None),
        }
        # Each grounded column's ref was moved to the term its grounding names, as a steward's move
        # does: the entity's, or the customers' Class for the identifier it holds (REQ-2141).
        refs = (
            await conn.execute_core(
                select(glossary_term_refs.c.column_name, glossary_terms.c.name).join(
                    glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id
                )
            )
        ).fetchall()
        assert {r.column_name for r in refs if r.name == "party"} == {"email", "tier", "holder"}
        assert {r.column_name for r in refs if r.name == "customer"} == {"id", "full_name"}
        customers = int(
            (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "customers"
                    )
                )
            ).scalar_one()
        )
        assert entity["canonical"] == [{"table_id": customers, "column_name": "full_name"}]
        listed = {
            (a["alias"], a["canonical"], a["negative"]) for a in await store.aliases(conn, "party")
        }
        # Stored normalized by the entity's name rules.
        assert listed == {("bobby", "robert", False), ("applepie", None, True)}


async def test_the_store_writes_the_entity_back_as_declared_and_a_reapply_holds(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model

    async with _store(control_plane, monkeypatch) as conn:
        raw = _raw(ENTITY)
        await _apply(conn, raw)
        model = await store_model(conn)
        assert "entities" not in model
        [term] = [t for t in model["glossary_terms"] if t["name"] == "party"]
        assert term == {**TERM, "entity": ENTITY}
        held = await _grounded(conn)
        await _apply(conn, with_store_model(raw, model))
        assert await _grounded(conn) == held
        assert _blocks(await store_model(conn)) == [ENTITY]


async def test_a_column_set_not_a_source_is_declared_written_back_and_a_reapply_holds(
    control_plane, monkeypatch
):
    """REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): an entity's configuration carries the
    choice, so a column of a Class's table feeds no attribute where the model is loaded."""
    from provisa.core.store_config import store_model, with_store_model
    from provisa.entities.groundings import entity_attributes

    left_out = {"table": "customers", "column": "tier", "role": "withdrawn"}
    block = {**ENTITY, "groundings": [*ENTITY["groundings"][:-1], left_out]}
    raw = _raw(block)
    raw["tables"][0]["class_term"] = "customer"

    async def attributes(conn) -> set[str]:
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        return {a["column_name"] for a in await entity_attributes(conn, entity["term_id"])}

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, raw)
        assert ("customers", "tier", "withdrawn", None, None) in await _grounded(conn)
        assert "tier" not in await attributes(conn)
        model = await store_model(conn)
        [written] = _blocks(model)
        [kept] = [g for g in written["groundings"] if g["role"] == "withdrawn"]
        assert (kept["table"], kept["column"]) == ("customers", "tier")
        await _apply(conn, with_store_model(raw, model))
        assert ("customers", "tier", "withdrawn", None, None) in await _grounded(conn)
        assert "tier" not in await attributes(conn)


async def test_a_views_computed_columns_are_grounded_as_declared_and_stay_so(
    control_plane, monkeypatch
):
    """REQ-2281, REQ-2475: a view's computed columns, which table sync grounds to no term, feed
    the entity its configuration declares them in. The view is its thing's Class, its source
    table another's, and each keeps the refs of its own rows."""
    raw = _raw(
        {
            "groundings": [
                {"table": "staff_list", "column": "full_name", "role": "name", "term": "staff"},
                {
                    "table": "staff_list",
                    "column": "email",
                    "role": "identifier",
                    "key_space": "email_address",
                    "term": "staff email",
                },
            ],
        }
    )
    kind_of = [{"to": "party", "rel_type": "KIND_OF"}]
    raw["glossary_terms"] += [
        {"name": "staff", "definition": "Works here", "domains": ["billing"], "edges": kind_of},
        {
            "name": "staff email",
            "definition": "Their work address",
            "domains": ["billing"],
            "edges": kind_of,
        },
        {"name": "staff record", "definition": "The roster's row", "domains": ["billing"]},
    ]
    view = {
        **_table("billing", "staff_list", ["full_name", "email"]),
        "source_id": DERIVED_SOURCE_ID,
        "schema": "views",
        "class_term": "staff",
        "view_sql": 'SELECT "id", "first_name" || \' \' || "last_name" AS "full_name", '
        '"contact"->>\'email\' AS "email" FROM "billing"."staff"',
    }
    roster = _table("billing", "staff", ["first_name", "last_name", "contact"])
    raw["tables"] += [view, {**roster, "class_term": "staff record"}]
    async with _store(control_plane, monkeypatch) as conn:
        await _derived_source(conn)
        for _ in range(2):
            await _apply(conn, raw)
            refs = (
                await conn.execute_core(
                    select(
                        registered_tables.c.table_name,
                        glossary_term_refs.c.column_name,
                        glossary_terms.c.name,
                    )
                    .join(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
                    .join(
                        registered_tables,
                        registered_tables.c.id == glossary_term_refs.c.table_id,
                    )
                    .where(registered_tables.c.table_name.in_(["staff", "staff_list"]))
                )
            ).fetchall()
            held = {(r.table_name, r.column_name): r.name for r in refs}
            assert held["staff_list", "full_name"] == "staff"
            assert held["staff_list", "email"] == "staff email"
            assert held["staff", "id"] == "staff record"
            assert await _grounded(conn) == {
                ("staff_list", "full_name", "name", None, None),
                ("staff_list", "email", "identifier", "email_address", None),
            }


async def _made_unique(conn, table: str, column: str) -> None:
    """The mark a boot, a relationship or a steward leaves on a column that is a key (REQ-2170)."""
    from provisa.core.repositories import table as table_repo

    table_id = (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == table)
        )
    ).scalar_one()
    await table_repo.update_column_values(conn, table_id, column, {"is_alternate_key": True})


async def _term_of(conn, column: str) -> str:
    return (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .join(glossary_term_refs, glossary_term_refs.c.term_id == glossary_terms.c.id)
            .where(glossary_term_refs.c.column_name == column)
        )
    ).scalar_one()


async def _a_key_on_its_class(conn, raw: dict[str, Any]) -> None:
    """``raw`` without its entity, applied to a store where customers.email became a key: its ref
    is on the customers' Class, where a resync puts a key no curated term holds."""
    bare = {**raw, "glossary_terms": [raw["glossary_terms"][0], TERM]}
    await _apply(conn, bare)
    await _made_unique(conn, "customers", "email")
    await _apply(conn, bare)
    assert await _term_of(conn, "email") == "customer"


async def test_a_key_feeds_its_entity_from_its_class_whatever_term_its_grounding_names(
    control_plane, monkeypatch
):
    """REQ-2141: a key's ref follows its table's Class. The grounding names the entity's term, and
    the Class is a kind of it: the key stays there and is the entity's identifier, each time."""
    raw = _raw(ENTITY)
    raw["tables"][0]["class_term"] = "customer"
    async with _store(control_plane, monkeypatch) as conn:
        await _a_key_on_its_class(conn, raw)
        for _start in range(2):
            await _apply(conn, raw)
            assert await _term_of(conn, "email") == "customer"
            assert ("customers", "email", "identifier", "email_address", None) in await _grounded(
                conn
            )


async def test_a_key_of_a_class_outside_the_entity_is_refused_by_name(control_plane, monkeypatch):
    """Its Class is no kind of the entity, so left there it would not feed it: refused, never
    dropped."""
    raw = _raw({**ENTITY, "groundings": [g for g in ENTITY["groundings"] if "term" not in g]})
    raw["glossary_terms"][0] = {k: v for k, v in CUSTOMER.items() if k != "edges"}
    raw["glossary_terms"][1]["entity"]["canonical"] = [{"table": "accounts", "column": "holder"}]
    raw["tables"][0]["class_term"] = "customer"
    async with _store(control_plane, monkeypatch) as conn:
        await _a_key_on_its_class(conn, raw)
        with pytest.raises(ValueError, match="entity 'party': column .*email is a key: it follows"):
            await _apply(conn, raw)


async def test_an_unset_setting_is_written_back_as_unset(control_plane, monkeypatch):
    from provisa.core.store_config import store_model

    plain = {"groundings": [ENTITY["groundings"][2]]}
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw(plain))
        # The design default limit is stored, and written back as the number it is.
        assert _blocks(await store_model(conn)) == [
            {**plain, "block_size_limit": 1000, "hub_size_limit": 1000}
        ]


@pytest.mark.parametrize(
    ("change", "named"),
    [
        # REQ-2281 (amended 2026-12-03): a keyed entity is its one authoritative key's.
        ({"kind": "keyed"}, "entity 'party': Term 'party' has no authoritative key grounding"),
        (
            {"groundings": [{"table": "nowhere", "column": "x", "role": "name"}]},
            "entity 'party': names table 'nowhere'",
        ),
        (
            {
                "groundings": [
                    {
                        "table": "customers",
                        "column": "full_name",
                        "role": "boss",
                        "term": "customer",
                    }
                ]
            },
            "entity 'party': Role 'boss'",
        ),
        (
            {"groundings": [{"table": "customers", "column": "nope", "role": "name"}]},
            "entity 'party': column 'nope' of table 'customers' is grounded to no term",
        ),
        ({"disclosure": "shouted"}, "entity 'party': Disclosure 'shouted'"),
        (
            {"canonical": [{"table": "customers", "column": "tier"}]},
            "entity 'party': Column 'tier'",
        ),
        ({"groundings": [ENTITY["groundings"][3]]}, "entity 'party':"),
        (
            {
                "groundings": [
                    *ENTITY["groundings"][:3],
                    {
                        "table": "customers",
                        "column": "tier",
                        "role": "attribute",
                        "key_space": "tier",
                    },
                ]
            },
            "entity 'party': No grounding is an attribute",
        ),
    ],
)
async def test_a_declaration_the_store_refuses_is_refused_by_name(
    control_plane, monkeypatch, change, named
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=named.replace("(", r"\(")):
            await _apply(conn, _raw({**ENTITY, **change}))


#: REQ-2281 (amended 2026-12-03, column aliases): a delimited alias column, its text split on the
#: separator the grounding states.
DELIMITED: dict[str, Any] = {
    "table": "customers",
    "column": "nicknames",
    "role": "alias",
    "separator": ";",
}


def _alias_raw(*groundings: dict[str, Any]) -> dict[str, Any]:
    """A configuration whose ``party`` entity is the customers' full name plus ``groundings``, the
    customers table holding a varchar ``nicknames`` and a text array ``handles`` column."""
    raw = _raw({"groundings": [ENTITY["groundings"][2], *groundings]})
    [customers] = [t for t in raw["tables"] if t["table"] == "customers"]
    customers["columns"] += [
        {"name": "nicknames", "data_type": "varchar", "visible_to": ["r"]},
        {"name": "handles", "data_type": "text[]", "visible_to": ["r"]},
    ]
    return raw


async def _separators(conn) -> dict[str, str | None]:
    rows = (
        await conn.execute_core(
            select(entity_groundings.c.column_name, entity_groundings.c.separator)
        )
    ).fetchall()
    return {r.column_name: r.separator for r in rows}


async def test_a_delimited_alias_grounding_carries_its_separator_and_is_written_back(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model

    async with _store(control_plane, monkeypatch) as conn:
        raw = _alias_raw(DELIMITED)
        await _apply(conn, raw)
        assert await _separators(conn) == {"full_name": None, "nicknames": ";"}
        model = await store_model(conn)
        [block] = _blocks(model)
        assert DELIMITED in block["groundings"]
        await _apply(conn, with_store_model(raw, model))
        assert await _separators(conn) == {"full_name": None, "nicknames": ";"}


@pytest.mark.parametrize(
    ("grounding", "named"),
    [
        # A separator is the delimited alias kind's alone: never on another role ...
        (
            {"table": "customers", "column": "nicknames", "role": "name", "separator": ";"},
            "entity 'party': Only an alias column states a separator",
        ),
        # ... nor on a text array alias, whose elements are its aliases already ...
        (
            {"table": "customers", "column": "handles", "role": "alias", "separator": ";"},
            "entity 'party': Column 'handles' holds arrays of text",
        ),
        # ... and an empty one splits nothing.
        (
            {**DELIMITED, "separator": ""},
            "entity 'party': A separator is the text an alias column's values are split on",
        ),
    ],
)
async def test_a_separator_outside_the_delimited_alias_kind_is_refused_by_name(
    control_plane, monkeypatch, grounding, named
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=named):
            await _apply(conn, _alias_raw(grounding))


#: REQ-2281 (amended 2026-12-03, AN ENTITY MAY BE KEYED BY ITS AUTHORITATIVE SOURCE): an inquiry has
#: no name; its table's key is the entity's identity.
KEYED: dict[str, Any] = {
    "kind": "keyed",
    "groundings": [{"table": "inquiries", "column": "id", "role": "key"}],
    "canonical": [{"table": "inquiries", "column": "id"}],
}
#: The inquiries table's Class term, which holds its key (REQ-2141): a key follows its table's
#: class and is never moved to another term.
INQUIRY: dict[str, Any] = {
    "name": "inquiry",
    "definition": "A prospective adopter's question",
    "domains": ["sales"],
}


def _keyed_raw(block: dict[str, Any]) -> dict[str, Any]:
    raw = _raw()
    raw["glossary_terms"] = [{**INQUIRY, "entity": block}]
    raw["tables"].append(_table("sales", "inquiries", ["subject"]))
    return raw


async def test_a_keyed_entity_is_declared_by_its_authoritative_key_alone(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model

    async with _store(control_plane, monkeypatch) as conn:
        raw = _keyed_raw(KEYED)
        await _apply(conn, raw)
        entity = await store.get_entity(conn, "inquiry")
        assert entity is not None
        assert entity["kind"] == "keyed"
        assert await _grounded(conn) == {("inquiries", "id", "key", None, None)}
        inquiries = int(
            (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "inquiries"
                    )
                )
            ).scalar_one()
        )
        # The authoritative source is the keyed entity's one canonical source.
        assert entity["canonical"] == [{"table_id": inquiries, "column_name": "id"}]
        model = await store_model(conn)
        assert _blocks(model) == [{**KEYED, "block_size_limit": 1000, "hub_size_limit": 1000}]
        await _apply(conn, with_store_model(raw, model))
        assert await _grounded(conn) == {("inquiries", "id", "key", None, None)}


async def test_a_keyed_entity_declaring_no_canonical_source_takes_its_authoritative_key(
    control_plane, monkeypatch
):
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _keyed_raw({"kind": "keyed", "groundings": KEYED["groundings"]}))
        entity = await store.get_entity(conn, "inquiry")
        assert entity is not None
        assert [c["column_name"] for c in entity["canonical"]] == ["id"]


@pytest.mark.parametrize(
    ("block", "named"),
    [
        # An authoritative key has no key space.
        (
            {
                "kind": "keyed",
                "groundings": [
                    {"table": "inquiries", "column": "id", "role": "key", "key_space": "inquiry"}
                ],
            },
            "entity 'inquiry': A name, an alias and an authoritative key have no key space",
        ),
        # A resolved entity takes no authoritative key.
        (
            {"groundings": KEYED["groundings"]},
            "entity 'inquiry': Term 'inquiry' has no text grounding",
        ),
        # A keyed entity's one canonical source is its authoritative key.
        (
            {**KEYED, "canonical": [{"table": "inquiries", "column": "subject"}]},
            "entity 'inquiry': Entity 'inquiry' is keyed",
        ),
    ],
)
async def test_a_keyed_declaration_the_store_refuses_is_refused_by_name(
    control_plane, monkeypatch, block, named
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=named):
            await _apply(conn, _keyed_raw(block))


async def test_an_entity_declared_twice_is_refused_by_name(control_plane, monkeypatch):
    raw = _raw(ENTITY)
    raw["glossary_terms"].append({**TERM, "domains": ["sales"], "entity": ENTITY})
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="entity 'party' is declared more than once"):
            await _apply(conn, raw)


async def test_an_entity_section_beside_the_terms_is_no_longer_read():
    """The term's entity block replaces the separate entities section: an entity block names no
    term of its own, and the configuration has no entities field."""
    from provisa.core.models import EntityBlockConfig, ProvisaConfig

    assert "entities" not in ProvisaConfig.model_fields
    with pytest.raises(ValueError, match="term"):
        EntityBlockConfig.model_validate({**ENTITY, "term": "party"})


async def test_retiring_the_term_retires_its_entity(control_plane, monkeypatch):
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.core.store_config import store_model

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw({"groundings": [ENTITY["groundings"][2]]}))
        entity = await store.get_entity(conn, "party")
        assert entity is not None and entity["retired"] is False
        # The term holds columns, so its retirement moves them to a successor term.
        successor = await glossary_repo.create_abstract_term(
            conn, "counterparty", domains={"entities"}
        )
        await glossary_repo.retire_term(
            conn, entity["term_id"], reason="merged", successor=successor, by="u-curator"
        )
        retired = await store.get_entity(conn, "party")
        assert retired is not None
        assert (retired["retired"], retired["status_reason"], retired["status_by"]) == (
            True,
            "merged",
            "u-curator",
        )
        assert await store.list_entities(conn) == []
        assert _blocks(await store_model(conn)) == []


async def test_names_found_in_text_no_longer_resolve_against_a_retired_entity(
    control_plane, monkeypatch
):
    """REQ-2282: the org's text_scan setting names entities in service, so retiring one takes it
    out of the setting, and the setting still loads. The rest of the setting is as it was."""
    from provisa.api._entity_text import load_settings
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.core.schema_org import org_settings

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw({"groundings": [ENTITY["groundings"][2]]}))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        types_set = {
            "person": {"handling": "review", "resolve_against": ["party"]},
            "organization": {"handling": "add", "resolve_against": "party"},
            "place": {"handling": "ignore", "resolve_against": []},
        }
        block = {"types": types_set, "placement": "server", "budget": {"server": 7}}
        await conn.execute_core(insert(org_settings).values(key="text_scan", value=block))
        assert (await load_settings(conn)).types["person"].resolve_against == ("party",)
        successor = await glossary_repo.create_abstract_term(
            conn, "counterparty", domains={"entities"}
        )
        await glossary_repo.retire_term(
            conn, entity["term_id"], reason="merged", successor=successor, by="u-curator"
        )
        settings = await load_settings(conn)
        assert {k: settings.types[k].handling for k in types_set} == {
            "person": "review",
            "organization": "add",
            "place": "ignore",
        }
        assert all(not s.resolve_against for s in settings.types.values())
        assert settings.budget == 7


def _request(body: dict | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id="u-steward", roles=["steward"], acting_roles=["steward"]
    )

    async def _json() -> dict:
        return body or {}

    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role="steward"),
        json=_json,
    )


async def test_an_entity_a_steward_edits_through_the_api_is_written_back_as_edited(
    control_plane, monkeypatch
):
    import provisa.api.app as appmod
    from provisa.api import _entity_tables
    from provisa.api.admin import entities_router
    from provisa.core import domain_policy
    from provisa.core.store_config import store_model

    roles = {
        "steward": {
            "id": "steward",
            "capabilities": ["table_registration", "create_relationship"],
            "domain_access": ["entities", "sales", "billing"],
        }
    }
    monkeypatch.setattr(appmod.state, "model_db", control_plane.org(), raising=False)
    monkeypatch.setattr(appmod.state, "roles", roles, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)

    async def _changed(names: set[str]) -> bool:
        return bool(names)

    monkeypatch.setattr(_entity_tables, "after_grounding_change", _changed)
    async with _store(control_plane, monkeypatch) as conn:
        # Seeded in every org: the source the entities' hubs and link tables are tables of.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        await _apply(conn, _raw(ENTITY))
    await entities_router.update_entity(
        _request(
            {
                "disclosure": "count",
                "fuzzy_threshold": None,
                "block_size_limit": 75,
                "hub_size_limit": 80,
            }
        ),  # type: ignore[arg-type]
        "party",
    )
    await entities_router.add_alias(
        _request({"alias": "Bob", "canonical": "Robert"}),  # type: ignore[arg-type]
        "party",
    )
    async with _store(control_plane, monkeypatch) as conn:
        [written] = _blocks(await store_model(conn))
    expected = {k: v for k, v in ENTITY.items() if k != "fuzzy_threshold"}
    expected |= {
        "block_size_limit": 75,
        "hub_size_limit": 80,
        # REQ-2281 (amended 2026-12-04): an alias is kept as written.
        "aliases": [{"alias": "Bob", "canonical": "Robert"}, *ENTITY["aliases"]],
    }
    del expected["disclosure"]  # count is the default, left out
    assert written == expected


# --- an environment's tree ----------------------------------------------------------------------


async def test_an_environment_tree_carries_the_entity_and_a_deploy_writes_it_back(
    control_plane, monkeypatch
):
    from sqlalchemy import delete

    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
    from provisa.core.schema_org import entities, entity_aliases
    from provisa.core.store_config import store_model

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw(ENTITY))
        written = _blocks(await store_model(conn))
        held = await _grounded(conn)
        tree = await project(conn, "org_default")
    assert not any(p.startswith("entity-models/") for p in tree)
    [body] = tree["terms/party.yaml"]["entity"]
    assert body["name"] == "party"
    assert body["canonical"] == [
        {"table": "sales/tables/customers.yaml", "column_name": "full_name"}
    ]
    assert body["closed"] is True and body["disclosure"] == "hidden"
    assert [(a["alias"], a["negative"]) for a in body["aliases"]] == [
        ("applepie", True),
        ("bobby", False),
    ]
    assert "term_id" not in body and "created_at" not in body
    grounded = tree["sales/tables/customers.yaml"]["groundings"]
    assert [(g["column_name"], g["role"], g["term"]) for g in grounded] == [
        ("email", "identifier", "terms/party.yaml"),
        ("full_name", "name", "terms/customer.yaml"),
        ("tier", "alias", "terms/party.yaml"),
    ]
    assert all("table_id" not in g and "term_id" not in g for g in grounded)

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(delete(entity_aliases))
        await conn.execute_core(delete(entity_groundings))
        await conn.execute_core(delete(entities))
    report = await deploy_tree(db, "default", None, tree, ref="test")
    assert "terms/party.yaml" in report.delta.changed
    async with _store(control_plane, monkeypatch) as conn:
        assert await _grounded(conn) == held
        assert _blocks(await store_model(conn)) == written


async def test_an_environment_tree_carries_a_delimited_alias_separator_and_a_deploy_writes_it_back(
    control_plane, monkeypatch
):
    from sqlalchemy import delete

    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
    from provisa.core.schema_org import entities, entity_aliases

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _alias_raw(DELIMITED))
        tree = await project(conn, "org_default")
    grounded = {g["column_name"]: g for g in tree["sales/tables/customers.yaml"]["groundings"]}
    assert (grounded["nicknames"]["role"], grounded["nicknames"]["separator"]) == ("alias", ";")
    assert grounded["full_name"].get("separator") is None

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(delete(entity_aliases))
        await conn.execute_core(delete(entity_groundings))
        await conn.execute_core(delete(entities))
    await deploy_tree(db, "default", None, tree, ref="test")
    async with _store(control_plane, monkeypatch) as conn:
        assert await _separators(conn) == {"full_name": None, "nicknames": ";"}


# --- alias lists ----------------------------------------------------------------------------------

#: REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS; AN ALIAS LIST MAY CARRY A
#: SCORE): two lists of the sales nicknames table, one scored with a cutoff.
ALIAS_LISTS: list[dict[str, Any]] = [
    {
        "canonical": "sales.nicknames.given",
        "alias": "sales.nicknames.nickname",
        "score": "sales.nicknames.confidence",
        "cutoff": 0.8,
    },
    {"canonical": "sales.nicknames.given", "alias": "sales.nicknames.short"},
]


def _list_raw(alias_lists: list[dict[str, Any]]) -> dict[str, Any]:
    """A configuration whose ``party`` entity is the customers' full name with ``alias_lists``,
    the sales domain holding a nicknames table (given, nickname, short and a numeric confidence)."""
    raw = _raw({"groundings": [ENTITY["groundings"][2]], "alias_lists": alias_lists})
    nicknames = _table("sales", "nicknames", ["given", "nickname", "short"])
    nicknames["columns"].append({"name": "confidence", "data_type": "numeric", "visible_to": ["r"]})
    raw["tables"].append(nicknames)
    return raw


async def _table_id(conn, name: str) -> int:
    return int(
        (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == name)
            )
        ).scalar_one()
    )


async def test_a_declared_alias_list_is_stored_written_back_and_a_reapply_holds(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model

    async with _store(control_plane, monkeypatch) as conn:
        raw = _list_raw(ALIAS_LISTS)
        await _apply(conn, raw)
        nicknames = await _table_id(conn, "nicknames")
        stored = [
            {
                "table_id": nicknames,
                "canonical_column": "given",
                "alias_column": "nickname",
                "score_column": "confidence",
                "cutoff": 0.8,
            },
            {
                "table_id": nicknames,
                "canonical_column": "given",
                "alias_column": "short",
                "score_column": None,
                "cutoff": None,
            },
        ]
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["alias_lists"] == stored
        model = await store_model(conn)
        [block] = _blocks(model)
        assert block["alias_lists"] == ALIAS_LISTS
        await _apply(conn, with_store_model(raw, model))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["alias_lists"] == stored
        assert _blocks(await store_model(conn)) == [block]


async def test_a_reapply_declaring_no_alias_list_clears_them(control_plane, monkeypatch):
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _list_raw(ALIAS_LISTS))
        await _apply(conn, _list_raw([]))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["alias_lists"] == []


@pytest.mark.parametrize(
    ("alias_list", "named"),
    [
        (
            {"canonical": "sales.nowhere.given", "alias": "sales.nicknames.nickname"},
            "entity 'party': No column 'sales.nowhere.given' you can read",
        ),
        (
            {"canonical": "sales.nicknames.given", "alias": "sales.customers.tier"},
            "entity 'party': An alias list's columns are of one table",
        ),
        (
            {"canonical": "sales.nicknames.given", "alias": "sales.nicknames.given"},
            "entity 'party': Column 'sales.nicknames.given' cannot be its own canonical column",
        ),
        (
            {
                "canonical": "sales.nicknames.given",
                "alias": "sales.nicknames.nickname",
                "score": "sales.nicknames.short",
            },
            "entity 'party': Score column 'sales.nicknames.short' is .*, not numeric",
        ),
        (
            {
                "canonical": "sales.nicknames.given",
                "alias": "sales.nicknames.nickname",
                "cutoff": 0.5,
            },
            "entity 'party': A cutoff needs a score column",
        ),
        (
            {
                "canonical": "sales.nicknames.given",
                "alias": "sales.nicknames.nickname",
                "score": "sales.nicknames.confidence",
                "cutoff": 1.5,
            },
            "entity 'party': A cutoff is a score from 0 to 1",
        ),
    ],
)
async def test_an_alias_list_the_store_refuses_is_refused_by_name(
    control_plane, monkeypatch, alias_list, named
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=named):
            await _apply(conn, _list_raw([alias_list]))


async def test_an_alias_list_declared_twice_is_refused_by_name(control_plane, monkeypatch):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="entity 'party': Alias list 'short' of 'given'"):
            await _apply(conn, _list_raw([ALIAS_LISTS[1], ALIAS_LISTS[1]]))


async def test_an_environment_tree_carries_an_alias_list_by_its_table_path_and_a_deploy_writes_it_back(
    control_plane, monkeypatch
):
    from sqlalchemy import delete

    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
    from provisa.core.schema_org import entities, entity_aliases
    from provisa.core.store_config import store_model

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _list_raw(ALIAS_LISTS))
        written = _blocks(await store_model(conn))
        held = (await store.get_entity(conn, "party") or {})["alias_lists"]
        tree = await project(conn, "org_default")
    [body] = tree["terms/party.yaml"]["entity"]
    # Its table by its path, never its serial.
    assert body["alias_lists"] == [
        {
            "table": "sales/tables/nicknames.yaml",
            "canonical_column": "given",
            "alias_column": "nickname",
            "score_column": "confidence",
            "cutoff": 0.8,
        },
        {
            "table": "sales/tables/nicknames.yaml",
            "canonical_column": "given",
            "alias_column": "short",
            "score_column": None,
            "cutoff": None,
        },
    ]

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(delete(entity_aliases))
        await conn.execute_core(delete(entity_groundings))
        await conn.execute_core(delete(entities))
    await deploy_tree(db, "default", None, tree, ref="test")
    async with _store(control_plane, monkeypatch) as conn:
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["alias_lists"] == held
        assert _blocks(await store_model(conn)) == written


# -- REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the mark on a table or a view --------

XREF_SQL = (
    "SELECT 'party' AS entity, rowid_object AS master_id, 'crm' AS source, 'customers' AS \"table\","
    " '[\"id\"]' AS columns, '[' || pkey_src_object || ']' AS keys FROM billing.party_xref"
)


def _marked_raw(columns: tuple[str, ...] = COLUMNS, **column: Any) -> dict[str, Any]:
    """A configuration whose billing domain holds an MDM's cross-reference table and a view of it
    marked as an MDM mapping, with ``columns``."""
    raw = _raw({"groundings": [ENTITY["groundings"][2]]})
    raw["tables"].append(_table("billing", "party_xref", ["rowid_object", "pkey_src_object"]))
    raw["views"] = [
        {
            "id": "party_crosswalk",
            "domain_id": "billing",
            "sql": XREF_SQL,
            "mdm_mapping": True,
            "columns": [
                {"name": c, "data_type": "varchar", "visible_to": ["r"], **column} for c in columns
            ],
        }
    ]
    return raw


async def _derived_source(conn) -> None:
    """The source a view is a table of, seeded in every org."""
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))


def _config(raw: dict[str, Any]) -> dict[str, Any]:
    from provisa.core.config_loader import views_as_tables

    return views_as_tables(raw)


async def _marks(conn) -> dict[str, bool]:
    rows = await conn.execute_core(
        select(registered_tables.c.table_name, registered_tables.c.mdm_mapping)
    )
    return {r.table_name: r.mdm_mapping for r in rows.fetchall()}


async def test_a_view_marked_as_an_mdm_mapping_is_stored_written_back_and_a_reapply_holds(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model
    from provisa.entities.crosswalk_store import marked_tables

    async with _store(control_plane, monkeypatch) as conn:
        await _derived_source(conn)
        raw = _config(_marked_raw())
        await _apply(conn, raw)
        assert await _marks(conn) == {
            "customers": False,
            "accounts": False,
            "party_xref": False,
            "view_party_crosswalk": True,
        }
        [marked] = await marked_tables(conn)
        assert (marked.domain_id, marked.table_name) == ("billing", "view_party_crosswalk")
        assert marked.columns == COLUMNS
        model = await store_model(conn)
        assert {
            t.get("table_name", t.get("table")) for t in model["tables"] if t.get("mdm_mapping")
        } == {"view_party_crosswalk"}
        await _apply(conn, with_store_model(raw, model))
        assert (await _marks(conn))["view_party_crosswalk"] is True


@pytest.mark.parametrize("missing", COLUMNS)
async def test_a_mark_on_a_table_missing_a_canonical_column_is_refused_naming_it(
    control_plane, monkeypatch, missing
):
    raw = _config(_marked_raw(tuple(c for c in COLUMNS if c != missing)))
    async with _store(control_plane, monkeypatch) as conn:
        await _derived_source(conn)
        with pytest.raises(
            ValueError,
            match=f"billing.view_party_crosswalk cannot be an MDM mapping: it has no column {missing}",
        ):
            await _apply(conn, raw)


async def test_an_entity_block_declares_no_crosswalk(control_plane, monkeypatch):
    raw = _raw({**ENTITY, "crosswalks": []})
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="crosswalks"):
            await _apply(conn, raw)


async def test_an_environment_tree_carries_the_mark_and_a_deploy_writes_it_back(
    control_plane, monkeypatch
):
    from sqlalchemy import update

    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project

    async with _store(control_plane, monkeypatch) as conn:
        await _derived_source(conn)
        await _apply(conn, _config(_marked_raw()))
        tree = await project(conn, "org_default")
    [path] = [p for p in tree if "view_party_crosswalk" in p]
    assert tree[path]["mdm_mapping"] is True

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(update(registered_tables).values(mdm_mapping=False))
    await deploy_tree(db, "default", None, tree, ref="test")
    async with _store(control_plane, monkeypatch) as conn:
        assert (await _marks(conn))["view_party_crosswalk"] is True
