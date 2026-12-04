# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4b2c61-7f35-4a08-b1d6-2c8a5e0f9d47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): entity edges follow from the relationship kind (REQ-2371). An
association whose ends resolve to entities yields edges under its own type (its Cypher name); one
name stating two pairs of entities is a conflict with no edges; an identity relationship yields
none, and a changed kind re-derives. REQ-2281 rule 11 (amended 2026-12-03): the relationship types
list and the review of proposed unifications are retired. The edges a derived relationship yields
are built on the serving engine (DuckDB here) as any other."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from provisa.entities.edge_derivation import (
    CONFLICT,
    OWN,
    Derived,
    derive,
    own_name,
    own_type,
    referenced_end,
    relationship_state,
    stating_rows,
    types_in_force,
)
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeSource, EdgeType, typings
from provisa.entities.runner import ScanBook

from tests.unit.test_entities_graph import (  # noqa: F401 -- the DuckDB fixtures
    _key,
    _plan,
    _refresh,
    _table_edges,
    built,
    con,
)


def _rel(rel_id: str, table_id: int, column: str, target_id: int, target_column: str, **over):
    return {
        "id": rel_id,
        "table_id": table_id,
        "source_column": column,
        "target_table_id": target_id,
        "target_column": target_column,
        "cardinality": "many-to-one",
        "alias": None,
        "relation_kind": "related",
        "relation_kind_confirmed": False,
        "table_name": f"t{table_id}",
        "source_id": "pg",
        "schema_name": "src",
        "domain_id": "gleif",
        "target_table_name": f"t{target_id}",
        **over,
    }


def _src(entity: str, table_id: int, column: str, role: str) -> dict:
    """A source grounding as ``groundings.entity_sources`` lists it; each table keyed by its id
    (REQ-2281 amended 2026-12-02)."""
    return {
        "entity": entity,
        "table_id": table_id,
        "table_name": f"t{table_id}",
        "column_name": column,
        "role": role,
        "key_space": None,
        "key_columns": ("id",),
    }


#: Table 1 holds companies (by name), table 2 people (by email); 2's employer column references
#: 1's name; level 2 (3) holds child LEIs referencing level 1's (4) LEI; 4 also names regions.
SOURCES = [
    _src("company", 1, "name", "name"),
    _src("person", 2, "email", "identifier"),
    _src("lei", 3, "child", "identifier"),
    _src("lei", 4, "lei", "identifier"),
    _src("region", 4, "region", "name"),
]
EMPLOYER = _rel("employer", 2, "employer", 1, "name")
PARENT_REL = _rel("level2_parent", 3, "parent", 4, "lei")
REGION_REL = _rel("level2_region", 3, "region", 4, "region")


def _one(rels) -> Derived:
    [d] = derive(rels, SOURCES)
    return d


# -- what follows (REQ-2371, amended 2026-12-02: the association is the edge) ---------------------


def test_an_association_between_grounded_entities_is_an_edge_under_its_own_name():
    # Its own name is the type Cypher serves the relationship under (employer, many to one:
    # BELONGS_TO_EMPLOYER), from the row's entity to the referenced one, with one inverse name.
    d = _one([EMPLOYER])
    assert (d.state, d.edge_type, d.row_entity, d.end_entity) == (
        OWN,
        "BELONGS_TO_EMPLOYER",
        "person",
        "company",
    )
    assert d.own == EdgeType(
        "BELONGS_TO_EMPLOYER", "person", "company", "INVERSE_OF_BELONGS_TO_EMPLOYER"
    )
    [row] = stating_rows([d])
    assert (row["relationship_id"], row["edge_type"], row["origin"]) == (
        "employer",
        "BELONGS_TO_EMPLOYER",
        "own",
    )


def test_a_row_with_only_a_foreign_key_to_a_tables_key_reaches_its_hub_row():
    # REQ-2281 (amended 2026-12-02): an order row holds no name or identifier of the company,
    # only company_id, referencing t1's key (no grounding); through the relationship it references
    # the company's hub row, located by that key, and yields an edge.
    order = _src("order", 5, "order_no", "identifier")
    rel = _rel("order_company", 5, "company_id", 1, "id")
    [d] = derive([rel], [*SOURCES, order])
    assert (d.state, d.row_entity, d.end_entity) == (OWN, "order", "company")
    end = referenced_end([*SOURCES, order], "company", 1, "id", {})
    assert end == EdgeEnd(table_name="t1", column_name="id", role=KEY_END)
    # A column that is neither grounded nor the table's key resolves to no hub row.
    assert referenced_end(SOURCES, "company", 1, "founded", {}) is None


def test_an_alias_names_the_own_type_in_upper_snake_case():
    d = _one([{**EMPLOYER, "alias": "works for"}])
    assert (d.edge_type, own_name({**EMPLOYER, "alias": "worksFor"})) == ("WORKS_FOR", "WORKS_FOR")


def test_associations_with_one_own_name_between_the_same_entities_state_one_type():
    other = _rel("contractor", 2, "contractor", 1, "name", alias="BELONGS_TO_EMPLOYER")
    found = derive([EMPLOYER, other], SOURCES)
    assert [(d.state, d.edge_type) for d in found] == [(OWN, "BELONGS_TO_EMPLOYER")] * 2
    assert [t.name for t in types_in_force(found)] == ["BELONGS_TO_EMPLOYER"]


def test_an_own_name_held_between_other_entities_is_a_conflict_with_no_edges():
    clash = {**REGION_REL, "alias": "BELONGS_TO_EMPLOYER"}
    found = derive([EMPLOYER, clash], SOURCES)
    assert [d.state for d in found] == [CONFLICT, CONFLICT]
    assert stating_rows(found) == []
    assert relationship_state(found, "employer")["edge_type"] is None


def test_an_identity_relationship_yields_nothing():
    identity = {**EMPLOYER, "relation_kind": "identity"}
    assert derive([identity], SOURCES) == []


def test_a_relationship_whose_end_resolves_to_no_entity_yields_nothing():
    unresolved = _rel("x", 2, "employer", 1, "address")
    assert derive([unresolved], SOURCES) == []


# -- the edges, on DuckDB -------------------------------------------------------------------------


def _source(row: dict) -> EdgeSource:
    """A stating relationship as the edge plan reads it (plans.load_edge_plan): level 2's parent
    column referencing level 1's LEI."""
    return EdgeSource(
        id=row["id"],
        domain_id=row["domain_id"],
        table_name="level2",
        table_ref='"src"."level2"',
        fk_column=row["source_column"],
        end=EdgeEnd("level1", "lei", "identifier", "lei"),
        row_columns=("child",),
        typings=tuple(
            typings(
                edge_type=row["edge_type"],
                kind_column=None,
                kind_map=None,
                types=[own_type(PARENT_REL, "lei", "lei")],
            )
        ),
    )


def test_a_relationship_builds_its_edges_under_its_own_type_and_a_changed_kind_removes_them(
    con,  # noqa: F811
    built,  # noqa: F811
):
    [row] = stating_rows(derive([PARENT_REL], SOURCES))
    assert (row["origin"], row["edge_type"]) == ("own", "BELONGS_TO_PARENT")
    book = ScanBook()
    _refresh(_plan([_source(row)]), built, book)
    k = {v: _key(con, v) for v in ("A1", "B2", "C3", "Z9")}
    # Every level 2 row states its own type from the child to its parent, whatever its kind
    # column says.
    assert _table_edges(con, built) == {
        (k["A1"], "BELONGS_TO_PARENT", k["B2"]),
        (k["B2"], "BELONGS_TO_PARENT", k["C3"]),
        (k["A1"], "BELONGS_TO_PARENT", k["C3"]),
        (k["A1"], "BELONGS_TO_PARENT", k["Z9"]),
    }
    edges = con.execute(
        f"SELECT DISTINCT source_ref, origin FROM {built.ref(_edge_table())}"
    ).fetchall()
    assert edges == [("level2#level2_parent", "declared")]
    # The relationship made an identity: it yields no edges, and the refresh removes them.
    identity = {**PARENT_REL, "relation_kind": "identity"}
    assert stating_rows(derive([identity], SOURCES)) == []
    _refresh(_plan([]), built, book)
    assert _table_edges(con, built) == set()


def _edge_table():
    from provisa.entities.served import edge_table

    return edge_table("gleif")


def test_an_own_type_is_served_to_cypher_by_its_name_and_its_inverse():
    # REQ-2371 (amended 2026-12-02): the own type is served by its name from the
    # row's entity's hub, its inverse name back, over the same edges.
    from provisa.entities.served import edge_build_rows

    found = derive([EMPLOYER], SOURCES)
    _, rels = edge_build_rows(
        [{"name": "company", "term_id": 1}, {"name": "person", "term_id": 2}],
        types_in_force(found),
        stating_rows(found),
        naming_rules=[],
        role_ids=["r"],
        built=lambda t: True,
    )
    assert sorted(r["cypher_type"] for r in rels) == [
        "BELONGS_TO_EMPLOYER",
        "INVERSE_OF_BELONGS_TO_EMPLOYER",
    ]
    assert {r["via_type_value"] for r in rels} == {"BELONGS_TO_EMPLOYER"}
