# Copyright (c) 2026 Kenneth Stott
# Canary: 84deafd4-e112-442f-a134-69722708bb04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 13 (amended 2026-12-26), ANY ROW MENTIONS: a row whose text was scanned mentions
what the text names, whether or not the row is an entity's. Its table is related by MENTIONS to the
hub of each entity its texts name and the hub back to it, on the Relationships page and in Cypher,
through the domain's link table; a scan that finds a new pair has the schema built again."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import pytest_asyncio
from sqlalchemy import insert
from sqlglot import exp

from provisa.api import _entity_tables, _entity_text
from provisa.api import app as appmod
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import entity_text_edges, sources, tag_assignments
from provisa.entities import served, store, views
from provisa.entities.text.matcher import MODEL, Mention
from provisa.entities.text.mentions import TextRow, link_rows
from provisa.entities.text.patterns import ENTITY, TERM, PatternKey
from provisa.entities.text.scope import ScanTarget
from tests.unit.test_entity_owned_properties import _ground, _table, _term

pytestmark = pytest.mark.unit


async def _names(conn, table_id: int, column: str, entity: str) -> None:
    """A scan found ``entity`` named in the column."""
    await conn.execute_core(
        insert(entity_text_edges).values(
            source_domain="crm",
            source_table_id=table_id,
            source_table="inquiries",
            source_column=column,
            target_kind=ENTITY,
            target_key=f"k-{entity}",
            entity=entity,
            score=1.0,
            mentions=1,
        )
    )


@pytest_asyncio.fixture
async def model(control_plane, monkeypatch):
    """pet, grounded in crm.pets, and crm.inquiries, no entity's, whose message is scanned."""
    from provisa.api.admin.db_queries import fetch_tables

    db = control_plane.org()
    async with db.acquire() as conn:
        pet = await _term(conn, "pet")
        pets = await _table(conn, "pets", "id", "name", cls=pet)
        await _ground(conn, pet, pets, "name", "name")
        inquiries = await _table(conn, "inquiries", "id", "message", "reply")
        for column in ("message", "reply"):
            await conn.execute_core(
                insert(tag_assignments).values(
                    tag_id="natural_language",
                    base_tag_id="natural_language",
                    object_type="column",
                    table_id=inquiries,
                    column_name=column,
                    object_key=f"column:{inquiries}:{column}",
                )
            )
        await store.create_entity(conn, pet, by="steward")
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
        await views.sync(conn)
        tables = await fetch_tables(conn)
    monkeypatch.setattr(appmod.state, "model_db", db)
    return SimpleNamespace(
        db=db, tables=tables, pets=pets, inquiries=inquiries, ids=served.served_ids(tables)
    )


async def _mention_rels(model) -> dict[str, dict]:
    async with model.db.acquire() as conn:
        rels, *_ = await _entity_tables.entity_relationships(conn, [], [], model.tables)
    return {r["id"]: r for r in rels if r["cypher_type"] in ("MENTIONS", "MENTIONED_IN")}


@pytest.mark.asyncio
async def test_a_row_that_is_no_entitys_mentions_what_its_text_names_and_is_reached_back(model):
    assert await _mention_rels(model) == {}  # nothing found yet
    async with model.db.acquire() as conn:
        await _names(conn, model.inquiries, "message", "pet")
    rels = await _mention_rels(model)
    there = rels[f"entity-mention:pet:crm:inquiries:{model.inquiries}:message"]
    back = rels[f"entity-mentioned-in:pet:crm:inquiries:{model.inquiries}:message"]
    assert len(rels) == 2
    hub, links = model.ids[(served.HUB, "pet")], model.ids[(served.LINKS, "crm")]
    assert [
        (r["cypher_type"], r["source_table_id"], r["via_table_id"], r["target_table_id"])
        for r in (there, back)
    ] == [("MENTIONS", model.inquiries, links, hub), ("MENTIONED_IN", hub, links, model.inquiries)]
    # One text names several, and one entity is named in several.
    assert {r["cardinality"] for r in rels.values()} == {"one-to-many"}
    assert all(r["generated"] for r in rels.values())


@pytest.mark.asyncio
async def test_a_text_mentions_the_golden_record_a_domain_adopted_too(model, monkeypatch):
    golden = served.GoldenView("pet", model.pets, "crm", "golden_pet", "golden_pet")
    other = served.GoldenView("vet", model.pets, "crm", "golden_vet", "golden_vet")

    async def adopted(conn, tables):
        return [golden, other]

    monkeypatch.setattr(_entity_tables, "_adopted", adopted)
    async with model.db.acquire() as conn:
        await _names(conn, model.inquiries, "message", "pet")
    rels = await _mention_rels(model)
    there = rels[
        f"entity-golden-mention:pet:crm.golden_pet:crm:inquiries:{model.inquiries}:message"
    ]
    back = rels[
        f"entity-golden-mentioned-in:pet:crm.golden_pet:crm:inquiries:{model.inquiries}:message"
    ]
    assert len(rels) == 4  # with the hub's two; none for the entity the text does not name
    links = model.ids[(served.LINKS, "crm")]
    assert [
        (r["cypher_type"], r["source_table_id"], r["via_table_id"], r["target_table_id"])
        for r in (there, back)
    ] == [
        ("MENTIONS", model.inquiries, links, model.pets),
        ("MENTIONED_IN", model.pets, links, model.inquiries),
    ]
    hubs = rels[f"entity-mention:pet:crm:inquiries:{model.inquiries}:message"]
    assert there["graphql_field"] != hubs["graphql_field"]


@pytest.mark.asyncio
async def test_an_entity_named_in_two_columns_of_a_table_is_two_fields(model):
    async with model.db.acquire() as conn:
        for column in ("message", "reply"):
            await _names(conn, model.inquiries, column, "pet")
    rels = await _mention_rels(model)
    assert len(rels) == len({r["graphql_field"] for r in rels.values()}) == 4


@pytest.mark.asyncio
async def test_a_column_grounded_to_the_entity_it_names_is_related_to_it_once(model):
    async with model.db.acquire() as conn:
        await conn.execute_core(
            insert(tag_assignments).values(
                tag_id="natural_language",
                base_tag_id="natural_language",
                object_type="column",
                table_id=model.pets,
                column_name="name",
                object_key=f"column:{model.pets}:name",
            )
        )
        await _names(conn, model.pets, "name", "pet")
    assert await _mention_rels(model) == {}


@pytest.mark.asyncio
async def test_a_scan_finding_a_new_pair_has_the_schema_built_again_once(model, monkeypatch):
    builds: list[int] = []

    async def rebuild() -> None:
        builds.append(1)
        async with model.db.acquire() as conn:
            await _entity_tables.register_entity_tables(conn, model.tables, [], [])

    monkeypatch.setattr(appmod, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(appmod.state, "source_catalogs", {}, raising=False)
    for held in ("entity_link_inputs", "entity_value_inputs", "entity_held_inputs"):
        monkeypatch.setattr(appmod.state, held, [], raising=False)
    monkeypatch.setattr(served, "_SERVED_MENTIONS", {})
    assert not await _entity_text._serve_new_link_tables(appmod.state)
    async with model.db.acquire() as conn:
        await _names(conn, model.inquiries, "message", "pet")
    assert await _entity_text._serve_new_link_tables(appmod.state)
    assert not await _entity_text._serve_new_link_tables(appmod.state)
    assert builds == [1]


# -- walked in Cypher, on rows ----------------------------------------------------------------

_ROLE = "analyst"
_DOMAINS = ["crm", "entities"]
_IDS = {(served.HUB, "pet"): 9101, (served.LINKS, "crm"): 9201}
_INQUIRIES, _GOLDEN = 7, 9301
_TARGET = ScanTarget(_INQUIRIES, "pg", "public", "inquiries", "crm", "message")
_BOTH, _ONE, _NONE = "Cat 2 and Dog 1 please.", "Is Cat 2 free?", "Opening hours?"


@pytest.fixture
def label_map(monkeypatch):
    from provisa.api import app_loaders
    from provisa.api.role_surface import role_surface
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy
    from provisa.gql.label_map import CypherLabelMap
    from tests.unit._entity_view_rows import view_row
    from tests.unit.test_ontology_classes import _tables

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state
    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        monkeypatch.setattr(state, name, {}, raising=False)
    monkeypatch.setattr(state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(
        state, "source_types", {"pg": "postgresql", "__derived__": "postgresql"}, raising=False
    )
    monkeypatch.setattr(state, "source_catalogs", {"pg": "pg"}, raising=False)
    shape = _tables()[0]
    column = shape["columns"][0]
    inquiries = {
        **shape,
        "id": _INQUIRIES,
        "domain_id": "crm",
        "table_name": "inquiries",
        "alias": None,
        "columns": [
            {**column, "column_name": "id", "alias": None, "is_primary_key": True},
            {**column, "column_name": "message", "alias": None, "is_primary_key": False},
        ],
    }
    tables: list[dict[str, Any]] = [
        inquiries,
        *(
            view_row(v, _IDS[(v.kind, v.key)], [_ROLE])
            for v in (served.hub_table("pet"), served.link_table("crm"))
        ),
        # The golden records crm adopted, as a view of its own: keyed and named as the hub is.
        {
            **view_row(served.hub_table("pet"), _GOLDEN, [_ROLE]),
            "domain_id": "crm",
            "table_name": "golden_pet",
            "alias": None,
        },
    ]
    rels = served.mention_relationships(
        [
            {
                "table_id": _INQUIRIES,
                "table_name": "inquiries",
                "domain_id": "crm",
                "column_name": "message",
                "source_ref": _TARGET.source_ref,
                "entity": "pet",
            }
        ],
        [],
        naming_rules=[],
        ids=_IDS,
        tables={t["id"]: t for t in tables},
        adopted=[served.GoldenView("pet", _GOLDEN, "crm", "golden_pet", "golden_pet")],
    )
    for t in tables:
        t.update(write_ops=[], write_returns_rows=False, write_refused_forms=[])
        t["governance"] = "pre-approved"
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": _ROLE,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": _DOMAINS,
            }
        ],
        tables=tables,
        relationships=rels,
        col_types_converted={
            t["id"]: [
                ColumnMetadata(
                    column_name=c["column_name"], data_type=c["data_type"], is_nullable=True
                )
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": d} for d in _DOMAINS],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    ctx = role_surface(state, _ROLE).context
    return CypherLabelMap.from_schema(ctx, domain_access=_DOMAINS, all_tables=tables)


def _walk(label_map, cypher: str) -> list[tuple]:
    """The rows ``cypher`` returns over three inquiries, two pets and the scan's link rows: the
    pets named, and a glossary term named in the same text."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql

    tree, _, graph_vars = cypher_to_sql(parse_cypher(cypher), label_map, {})
    tree = apply_graph_rewrites(tree, graph_vars, label_map)
    pet = {n: PatternKey(ENTITY, k, entity="pet") for n, k in (("Cat 2", "k2"), ("Dog 1", "k1"))}
    term = Mention(PatternKey(TERM, "7"), "please", 1.0, (16, 22), MODEL)
    cat, dog = (Mention(pet[n], n, 1.0, (0, 5), MODEL) for n in ("Cat 2", "Dog 1"))
    links = link_rows(
        _TARGET,
        [(TextRow(_BOTH, "a"), [cat, dog, term]), (TextRow(_ONE, "b"), [cat])],
        now="2026-12-26 10:00:00",
    )
    rows = {
        "inquiries": (["id", "message"], [(1, _BOTH), (2, _ONE), (3, _NONE)]),
        served.hub_table("pet").table_name: (
            ["hub_key", "display_name"],
            [("k1", "Dog 1"), ("k2", "Cat 2")],
        ),
        "golden_pet": (["hub_key", "display_name"], [("k1", "Dog 1"), ("k2", "Cat 2")]),
        served.link_table("crm").table_name: (
            [n for n, _ in served.link_table("crm").columns],
            links,
        ),
    }
    con = duckdb.connect()
    for relation in {(t.catalog, t.db, t.name) for t in tree.find_all(exp.Table) if t.catalog}:
        catalog, schema, name = relation
        names, held = rows[name]
        table = ".".join(f'"{part}"' for part in relation)
        con.execute(f"ATTACH IF NOT EXISTS ':memory:' AS \"{catalog}\"")
        con.execute(f'CREATE SCHEMA IF NOT EXISTS "{catalog}"."{schema}"')
        con.execute(f"CREATE TABLE {table} ({', '.join(f'"{n}" VARCHAR' for n in names)})")
        for row in held:
            values = ", ".join("?" * len(names))
            con.execute(f"INSERT INTO {table} VALUES ({values})", list(row[: len(names)]))
    return sorted(con.execute(tree.sql(dialect="duckdb")).fetchall())


def test_a_row_reaches_every_entity_its_text_names(label_map):
    found = [("1", "Cat 2"), ("1", "Dog 1"), ("2", "Cat 2")]
    walk = (
        "MATCH (i:Crm:Inquiries)-[:MENTIONS]->(p:Entities:Pet) RETURN i.id AS i, p.displayName AS p"
    )
    assert _walk(label_map, walk) == found


def test_an_entity_reaches_every_row_that_names_it(label_map):
    walk = (
        "MATCH (p:Entities:Pet)-[:MENTIONED_IN]->(i:Crm:Inquiries) "
        "RETURN i.id AS i, p.displayName AS p"
    )
    assert _walk(label_map, walk) == [("1", "Cat 2"), ("1", "Dog 1"), ("2", "Cat 2")]


def test_a_row_reaches_the_adopted_golden_record_and_back(label_map):
    found = [("1", "Cat 2"), ("1", "Dog 1"), ("2", "Cat 2")]
    returned = "RETURN i.id AS i, p.displayName AS p"
    there = f"MATCH (i:Crm:Inquiries)-[:MENTIONS]->(p:Crm:GoldenPet) {returned}"
    back = f"MATCH (p:Crm:GoldenPet)-[:MENTIONED_IN]->(i:Crm:Inquiries) {returned}"
    assert _walk(label_map, there) == found
    assert _walk(label_map, back) == found


def test_a_domain_that_adopted_the_record_lists_its_mentions_on_its_own(label_map):
    """The domain filter on crm alone, the Entities domain unselected."""
    from provisa.security.selected_domains import wildcards_within

    with wildcards_within(frozenset({"crm"})):
        listed = {
            (
                label_map.nodes[r.source_label].label,
                r.rel_type,
                label_map.nodes[r.target_label].label,
            )
            for r in label_map.relationships.values()
            if label_map.wildcard_reaches(r.source_label)
            and label_map.wildcard_reaches(r.target_label)
        }
    assert listed == {
        ("Crm:Inquiries", "MENTIONS", "Crm:GoldenPet"),
        ("Crm:GoldenPet", "MENTIONED_IN", "Crm:Inquiries"),
    }
