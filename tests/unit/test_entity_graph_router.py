# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a71-5b38-4f06-8d1e-a7f3c26b0e95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): the entity graph's endpoints. Amended 2026-12-23: a
hierarchical or related relationship whose ends resolve to entities is an entity edge by itself,
under its own name, listed to a reader of the columns that state it; an edge exclusion is
recorded with a reason and reversible. REQ-2281 rule 11 (amended 2026-12-03): the relationship
types list, the review and its thresholds are retired."""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import entity_graph_router as router
from provisa.api.errors import ApiError
from provisa.core import domain_policy
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.entities import groundings, store

ROLES = {
    "entity_steward": {
        "id": "entity_steward",
        "capabilities": ["table_registration"],
        "own_domain_access": [],
        "domain_access": ["entities"],
    },
    "gleif_steward": {
        "id": "gleif_steward",
        "capabilities": ["create_relationship"],
        "own_domain_access": [],
        "domain_access": ["gleif", "entities"],
    },
    "gleif_tagger": {
        "id": "gleif_tagger",
        "capabilities": ["table_registration"],
        "own_domain_access": [],
        "domain_access": ["gleif"],
    },
    "gleif_reader": {
        "id": "gleif_reader",
        "capabilities": [],
        "own_domain_access": [],
        "domain_access": ["gleif"],
    },
    "graph_steward": {
        "id": "graph_steward",
        "capabilities": ["table_registration"],
        "own_domain_access": [],
        "domain_access": ["gleif", "entities"],
    },
    "org_admin": {
        "id": "org_admin",
        "capabilities": ["org_settings"],
        "own_domain_access": [],
        "domain_access": ["entities"],
    },
}


def _request(role_id: str, body: dict | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id=f"u-{role_id}", roles=[role_id], acting_roles=[role_id]
    )

    async def _json() -> dict:
        return body or {}

    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id),
        json=_json,
    )


#: The declared key columns of the test tables.
KEYS = {("level1", "lei"), ("level2", "child"), ("level2", "parent")}


@pytest.fixture
async def plane(monkeypatch, control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        # Seeded in every org: the source the entities' hubs and edge tables are tables of.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        await conn.execute_core(insert(domains).values(id="gleif"))
        ids = {}
        for table, columns in (
            ("level1", (("lei", "varchar"), ("legal_name", "varchar"), ("region", "varchar"))),
            (
                "level2",
                (
                    ("child", "varchar"),
                    ("parent", "varchar"),
                    ("kind", "varchar"),
                    ("rank", "integer"),
                ),
            ),
        ):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id="pg", domain_id="gleif", schema_name="public", table_name=table
                )
            )
            ids[table] = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == table)
                )
            ).scalar_one()
            for column, data_type in columns:
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=ids[table],
                        domain_id="gleif",
                        column_name=column,
                        data_type=data_type,
                        # Each table's key locates its rows (REQ-2281 amended 2026-12-02).
                        is_primary_key=(table, column) in KEYS,
                    )
                )
        # Level 2's parent is a hierarchy within the lei concept; its kind is a related reference to level 1's region.
        for rel_id, column, target, kind, alias in (
            ("level2_parent", "parent", "lei", "hierarchical", "CHILD_OF"),
            ("level2_region", "kind", "region", "related", None),
        ):
            await conn.execute_core(
                insert(relationships).values(
                    relation_kind=kind,  # REQ-2371
                    id=rel_id,
                    alias=alias,
                    source_table_id=ids["level2"],
                    target_table_id=ids["level1"],
                    source_column=column,
                    target_column=target,
                    cardinality="many-to-one",
                    # Two relationships of level 2 to level 1: each its own field, or the build
                    # refuses the model (RelationshipFieldTaken) before any declaration is judged.
                    graphql_alias=rel_id,
                )
            )
        term_id = await glossary_repo.create_abstract_term(
            conn, "lei", definition="A Legal Entity Identifier", domains={"entities"}
        )
        for table, column, role, space in (
            ("level1", "lei", "identifier", "lei"),
            ("level1", "legal_name", "name", None),
            ("level2", "child", "identifier", "lei"),
        ):
            await conn.execute_core(
                insert(glossary_term_refs).values(
                    term_id=term_id, table_id=ids[table], column_name=column
                )
            )
            await groundings.confirm_role(
                conn, ids[table], column, role=role, key_space=space, by="s"
            )
        await store.create_entity(conn, term_id, by="u-entity_steward")
        # A second entity, grounded on level 1's region: level 2's kind references it.
        region = await glossary_repo.create_abstract_term(
            conn, "region", definition="A region", domains={"entities"}
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=region, table_id=ids["level1"], column_name="region"
            )
        )
        await groundings.confirm_role(
            conn, ids["level1"], "region", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, region, by="u-entity_steward")
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    # None of the plane's tables is in a build: SERVED below says what a reader is served.
    monkeypatch.setattr(appmod.state, "tables", [], raising=False)
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    # The columns the last build serves a role reaching the gleif domain.
    SERVED.clear()
    SERVED.update(
        {
            ids["level1"]: {"lei", "legal_name", "region"},
            ids["level2"]: {"child", "parent", "kind", "rank"},
        }
    )
    monkeypatch.setattr(
        "provisa.api.flight.catalog.role_visibility",
        lambda state, role: SERVED if "gleif" in ROLES[role]["domain_access"] else {},
    )
    return ids["level2"]


#: The columns of each gleif table its readers are served, by table id.
SERVED: dict[int, set[str]] = {}


async def _stating(role: str = "gleif_steward") -> list[tuple[str, str, str]]:
    listed = await router.list_stating(_request(role))  # type: ignore[arg-type]
    return [(r["relationship_id"], r["edge_type"], r["origin"]) for r in listed["relationships"]]


async def _set_kind(rel_id: str, kind: str) -> None:
    from sqlalchemy import update

    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(relationships).where(relationships.c.id == rel_id).values(relation_kind=kind)
        )


#: Both of level 2's relationships are entity edges with no term edge, each under its own name.
PARENT = ("level2_parent", "CHILD_OF", "relationship")
KIND_REGION = ("level2_region", "BELONGS_TO_KIND", "relationship")


async def test_a_table_relationship_is_an_entity_edge_with_no_term_edge(plane):
    # Level 1's row is a region hub row too, but level 2's parent refers to its LEI.
    assert await _stating() == [PARENT, KIND_REGION]
    # A reader of the Entities domain alone sees no gleif relationship, only how many there are.
    hidden = await router.list_stating(_request("entity_steward"))  # type: ignore[arg-type]
    assert (hidden["relationships"], hidden["hidden_count"]) == ([], 2)


async def test_a_stating_relationship_carries_the_names_sql_serves_its_ends_by(plane):
    from sqlalchemy import update

    before = (await router.list_stating(_request("gleif_steward")))["relationships"]  # type: ignore[arg-type]
    [region] = [r for r in before if r["relationship_id"] == "level2_region"]
    named = ("alias", "column_alias", "target_alias", "target_column_alias")
    assert [region[k] for k in named] == [None] * 4
    async with appmod.state.model_db.acquire() as conn:
        for table_id, column, alias in (
            (region["table_id"], region["source_column"], "holdings"),
            (region["target_table_id"], region["target_column"], "entities"),
        ):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(alias=alias)
            )
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == table_id)
                .where(table_columns.c.column_name == column)
                .values(alias=f"{alias}_key")
            )
    after = (await router.list_stating(_request("gleif_steward")))["relationships"]  # type: ignore[arg-type]
    [shown] = [r for r in after if r["relationship_id"] == "level2_region"]
    assert [shown[k] for k in named] == ["holdings", "holdings_key", "entities", "entities_key"]
    assert shown["table_name"] == region["table_name"]


async def test_the_stating_list_needs_the_entities_domain(plane):
    """A caller without the Entities domain is refused the stating relationships."""
    with pytest.raises(ApiError) as refused:
        await router.list_stating(_request("gleif_reader"))  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (403, "auth.domain_denied")


async def test_an_identity_relationship_yields_no_edges_and_a_changed_kind_rederives(plane):
    for kind, stated in (
        ("identity", [PARENT]),
        ("hierarchical", [PARENT, KIND_REGION]),
        ("lookup", [PARENT]),
        ("related", [PARENT, KIND_REGION]),
    ):
        await _set_kind("level2_region", kind)
        assert await _stating() == stated, kind


async def test_an_edge_is_listed_only_to_a_reader_of_the_columns_that_state_it(plane):
    """A role reaching the domain, but not granted level 2's kind column, is told of no edge that
    column states; only how many there are."""
    SERVED[plane].remove("kind")
    listed = await router.list_stating(_request("gleif_steward"))  # type: ignore[arg-type]
    assert [r["edge_type"] for r in listed["relationships"]] == ["CHILD_OF"]
    assert listed["hidden_count"] == 1


async def test_a_relationships_form_reads_its_kind_and_the_edges_it_yields(plane):
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]) == (
        "related",
        [{"edge_type": "BELONGS_TO_KIND", "from_entity": "lei", "to_entity": "region"}],
    )
    await _set_kind("level2_region", "identity")
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]) == ("identity", None)


async def test_an_edge_exclusion_is_recorded_with_a_reason_and_reversible(plane):
    steward = "entity_steward"
    with pytest.raises(ApiError) as refused:
        await router.exclude(
            _request(  # type: ignore[arg-type]
                steward, {"edge_type": "PARENT_OF", "from_key": "a", "to_key": "b", "reason": "x"}
            )
        )
    assert (refused.value.status_code, refused.value.code) == (404, "entity.edge_type_not_found")
    with pytest.raises(ApiError) as refused:
        await router.exclude(
            _request(steward, {"edge_type": "CHILD_OF", "from_key": "a", "to_key": "b"})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.reason_required"
    made = await router.exclude(
        _request(  # type: ignore[arg-type]
            steward,
            {"edge_type": "CHILD_OF", "from_key": "a", "to_key": "b", "reason": "ended"},
        )
    )
    await router.reverse(_request(steward, {"reason": "resumed"}), made["id"])  # type: ignore[arg-type]
    [e] = (await router.list_exclusions(_request(steward)))["exclusions"]  # type: ignore[arg-type]
    assert (e["reason"], e["reversed"], e["reversal_reason"]) == ("ended", True, "resumed")


# --- a junction-backed relationship (REQ-2281, amended 2026-12-03, EDGE SHAPE PER SOURCE) --------


@pytest.fixture
async def licences(plane, monkeypatch):
    """licences, a fact between a lei (its holder) and a region (its place), with its measures,
    backing a related relationship of level 1 to itself; its rows read on DuckDB."""
    import duckdb

    from provisa.core.schema_org import tag_assignments

    async with appmod.state.model_db.acquire() as conn:
        licences = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "pg",
                "domain_id": "gleif",
                "schema_name": "public",
                "table_name": "licences",
            },
            returning="id",
        )
        level1 = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "level1")
            )
        ).scalar_one()
        for column, data_type in (
            ("id", "integer"),
            ("holder", "varchar"),
            ("place", "varchar"),
            ("fee", "integer"),
            ("load_id", "integer"),
        ):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=licences,
                    domain_id="gleif",
                    column_name=column,
                    data_type=data_type,
                    is_primary_key=column == "id",
                )
            )
        await conn.execute_core(
            insert(tag_assignments).values(
                tag_id="technical",
                base_tag_id="technical",
                object_type="column",
                object_key="licences.load_id",
                table_id=licences,
                column_name="load_id",
            )
        )
        await conn.execute_core(
            insert(relationships).values(
                relation_kind="related",
                id="licensed_in",
                alias="LICENSED_IN",
                source_table_id=level1,
                source_column="lei",
                target_table_id=level1,
                target_column="region",
                cardinality="many-to-one",
                via_table_id=licences,
                via_source_column="holder",
                via_target_column="place",
                via_label_source="fixed",
                graphql_alias="licensed_in",
            )
        )
    SERVED[licences] = {"id", "holder", "place", "fee", "load_id"}
    con = duckdb.connect()
    con.execute("CREATE TABLE licences (id INT, holder TEXT, place TEXT, amount INT, load_id INT)")
    con.execute(
        "INSERT INTO licences VALUES (1,'A','EU',10,7), (2,'A','EU',25,7), (3,'B','EU',5,7)"
    )
    read_as: list[str] = []
    # fee is published as amount; the row's columns are served under their own names otherwise.
    served = {
        "id": "id",
        "holder": "holder",
        "place": "place",
        "fee": "amount",
        "load_id": "load_id",
    }

    async def governed(sql: str, role: str) -> list[tuple]:
        read_as.append(role)
        return con.execute(sql).fetchall()

    monkeypatch.setattr("provisa.api.mcp.entity_tools._governed", governed)
    monkeypatch.setattr(
        "provisa.discovery.gather._published_as",
        lambda state, role, table_id: ('"licences"', served) if table_id == licences else None,
    )
    return types.SimpleNamespace(served=served, read_as=read_as)


async def _described(role: str, *edges: tuple[str, str]) -> list[dict]:
    body = {"edges": [{"source_ref": ref, "source_row": row} for ref, row in edges]}
    return (await router.describe_edges(_request(role, body)))["edges"]


async def _licence_edge(role: str = "gleif_steward") -> dict:
    listed = await router.list_stating(_request(role))  # type: ignore[arg-type]
    [found] = [r for r in listed["relationships"] if r["relationship_id"] == "licensed_in"]
    return found


async def test_a_junction_backed_relationship_states_edges_from_its_junction_table(licences):
    found = await _licence_edge()
    assert (found["edge_type"], found["table_name"]) == ("LICENSED_IN", "licences")
    assert {found["near_column"], found["source_column"]} == {"holder", "place"}


async def test_a_junction_edges_other_columns_are_its_attributes_read_as_the_caller(licences):
    import duckdb

    from provisa.entities.graph import row_expr

    found = await _licence_edge()
    stated = row_expr(found["stated_columns"], lambda c: c).sql("duckdb")
    [(row,)] = (
        duckdb.connect()
        .execute(f"SELECT {stated} FROM (SELECT 1 AS id, 'A' AS holder, 'EU' AS place)")
        .fetchall()
    )
    ref = f"licences#{found['id']}"
    [edge, direct] = await _described("gleif_steward", (ref, row), ("level2#unknown", "x"))
    # Its measure and its key, by registered table and column: never its two ends, nor a column
    # tagged technical.
    assert edge == {
        "relationship_id": "licensed_in",
        "relationship": "LICENSED_IN",
        "attributes": [{"licences.fee": 10, "licences.id": 1}],
    }
    assert direct == {"relationship_id": None, "relationship": None, "attributes": []}
    assert licences.read_as == ["gleif_steward"]
    # A column the caller is not served is not among them.
    del licences.served["fee"]
    [edge] = await _described("gleif_steward", (ref, row))
    assert edge["attributes"] == [{"licences.id": 1}]
    # A caller not reaching the relationship's domain is named nothing of it.
    [hidden] = await _described("entity_steward", (ref, row))
    assert hidden == {"relationship_id": None, "relationship": None, "attributes": []}


async def test_more_edges_than_a_page_are_refused(licences):
    from provisa.api._entity_edges import EDGES_READ

    with pytest.raises(ApiError) as refused:
        await _described("gleif_steward", *[("licences#x", str(i)) for i in range(EDGES_READ + 1)])
    assert (refused.value.status_code, refused.value.code) == (400, "entity.too_many_edges")


# --- the hub row the instance graph opens on (REQ-2281, amended 2026-12-03) --------------------


def _hub_store(rows: list[tuple[str, str]], values: list[tuple[str, str, str | None, str]]):
    """The hub of lei and its values in a real engine, read by the governed statement itself:
    the stand-in for the pipeline records each read's role."""
    import duckdb
    import sqlglot

    store_db = duckdb.connect()
    store_db.execute("CREATE SCHEMA entities")
    store_db.execute(
        "CREATE TABLE entities.lei "
        "(hub_key TEXT, display_name TEXT, retired BOOLEAN, excluded BOOLEAN)"
    )
    store_db.execute(
        "CREATE TABLE entities.lei__values (hub_key TEXT, role TEXT, key_space TEXT, value TEXT)"
    )
    for key, name in rows:
        store_db.execute(
            "INSERT INTO entities.lei VALUES (?, ?, ?, ?)",
            [key, name, name == "Retired Ltd", name == "Excluded Ltd"],
        )
    for row in values:
        store_db.execute("INSERT INTO entities.lei__values VALUES (?, ?, ?, ?)", list(row))
    roles: list[str] = []

    async def governed(sql: str, role: str) -> list[tuple]:
        roles.append(role)
        return store_db.execute(
            sqlglot.transpile(sql, read="postgres", write="duckdb")[0]
        ).fetchall()

    return governed, roles


_HUB_ROWS = [
    ("k1", "Alpha Holdings"),
    ("k2", "Alpha"),
    ("k3", "Beta 100% Pure"),
    ("k4", "Retired Ltd"),
    ("k5", "Excluded Ltd"),
]
_HUB_VALUES = [
    ("k1", "name", None, "alpha holdings"),
    ("k1", "identifier", "lei", "5493001KJT"),
    ("k2", "name", None, "alpha"),
    ("k2", "attribute", "city", "beta"),
    ("k3", "name", None, "beta 100% pure"),
    ("k4", "name", None, "retired"),
    ("k5", "name", None, "excluded"),
]


@pytest.fixture
def hub(monkeypatch):
    from provisa.api import _entity_rows

    governed, roles = _hub_store(_HUB_ROWS, _HUB_VALUES)
    monkeypatch.setattr(_entity_rows, "_governed", governed)
    _built(monkeypatch, {"lei"})
    return roles


def _built(monkeypatch, entities: set[str]) -> None:
    """The entities whose hubs stand built."""

    async def built(_state, _kind) -> set[str]:
        return entities

    monkeypatch.setattr("provisa.api.mcp.entity_tools._built", built)


async def _found(q: str, role: str = "gleif_steward") -> list[str]:
    answer = await router.find_rows(_request(role), "lei", q)  # type: ignore[arg-type]
    assert answer["more"] is False
    return [r["hub_key"] for r in answer["rows"]]


async def test_a_hub_row_is_found_by_a_part_of_its_name_the_whole_name_first(plane, hub):
    # "ALPHA" folds as a source's name does; the row named exactly that comes first.
    assert await _found(" ALPHA ") == ["k2", "k1"]
    # Read as the caller's role, through the governed pipeline.
    assert hub == ["gleif_steward"]


async def test_a_hub_row_is_found_by_its_identifier_normalized_by_its_kind(plane, hub):
    assert await _found("5493-001k") == ["k1"]


async def test_an_attributes_value_and_a_withdrawn_row_find_nothing(plane, hub):
    # k2's city is beta; only k3 is named so. A retired or an excluded row is never found.
    assert await _found("beta") == ["k3"]
    assert await _found("retired") == []
    assert await _found("excluded") == []


@pytest.fixture
async def read_whole(plane, monkeypatch):
    """The plane's tables served to every role, each row and column as it is: a role is shown the
    aliases of an entity whose every source it reads so (REQ-2281, amended 2026-12-14)."""
    from provisa.compiler.stage2 import GovernanceContext

    async with appmod.state.model_db.acquire() as conn:
        held = await conn.execute_core(
            select(registered_tables.c.table_name, registered_tables.c.id)
        )
        ids = {r.table_name: r.id for r in held.fetchall()}
    gov = GovernanceContext()
    gov.all_columns = {i: [("lei", "varchar"), ("legal_name", "varchar")] for i in ids.values()}
    gov.visible_columns = {i: None for i in ids.values()}
    served = [
        {"id": i, "table_name": t, "domain_id": "gleif", "source_id": "pg", "columns": []}
        for t, i in ids.items()
    ]
    monkeypatch.setattr(appmod.state, "tables", served, raising=False)
    monkeypatch.setattr("provisa.api.role_surface.role_surface", lambda _state, role_id: role_id)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", lambda *_a: gov)


async def test_a_hub_row_is_found_by_a_stewards_alias(plane, hub, read_whole):
    async with appmod.state.model_db.acquire() as conn:
        await store.add_alias(conn, "lei", "Firstco", canonical="Alpha", by="s")
        await store.add_negative_alias(conn, "lei", "Holdings", reason="not a name", by="s")
    assert await _found("first") == ["k2"]
    # A negative alias names nothing, whatever rows hold it.
    assert await _found("holdings") == []


async def test_blank_text_answers_the_first_rows_by_name_and_says_there_are_more(
    plane, monkeypatch
):
    from provisa.api import _entity_rows

    many = [(f"k{i:02}", f"Name {i:02}") for i in range(_entity_rows.ROWS_SHOWN + 1)]
    governed, _roles = _hub_store([*many, ("z", "Retired Ltd")], [])
    monkeypatch.setattr(_entity_rows, "_governed", governed)
    _built(monkeypatch, {"lei"})
    answer = await router.find_rows(_request("gleif_steward"), "lei", " ")  # type: ignore[arg-type]
    assert [r["display_name"] for r in answer["rows"]] == [n for _, n in many[:-1]]
    assert answer["more"] is True


@pytest.mark.parametrize("text", ["", "alpha"])
async def test_an_entity_not_built_yet_has_no_rows_to_find(plane, hub, monkeypatch, text):
    # Between its definition and its first build a read of its hub is refused (ViewAgeUnknown).
    _built(monkeypatch, set())
    assert await _found(text) == []
    assert hub == []


async def test_finding_a_hub_row_needs_the_entities_domain_and_the_entity(plane, hub):
    with pytest.raises(ApiError) as refused:
        await router.find_rows(_request("gleif_reader"), "lei", "a")  # type: ignore[arg-type]
    assert refused.value.status_code == 403
    with pytest.raises(ApiError) as unknown:
        await router.find_rows(_request("gleif_steward"), "nothing", "a")  # type: ignore[arg-type]
    assert unknown.value.status_code == 404
    assert hub == []
