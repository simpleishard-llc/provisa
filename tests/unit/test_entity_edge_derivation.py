# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4b2c61-7f35-4a08-b1d6-2c8a5e0f9d47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rules 2 and 3 (amended 2026-12-03): entity edges are exactly the confirmed PART_OF and
RELATED_TO term edges between two entities' terms, stated by the table relationships their kinds
(REQ-2371) and groundings meet. A hierarchical relationship states PART_OF from the child to the
parent (the one side by cardinality); a related one states RELATED_TO either way; identity and
lookup state none. Edges are served under the term edge's alias, else its type. A narrower term's
edge rolls up to the broader entity's hub rows. The own-type derivation (an association's Cypher
name as its type, with ``INVERSE_OF_`` names and name conflicts) is retired by rule 3 and the
amendment ENTITY EDGES ARE TERM EDGES WITH AN OPTIONAL ALIAS (06a9b8609d). The edges a
relationship states are built on the serving engine (DuckDB here) as any other."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from sqlglot import exp

from provisa.entities.edge_derivation import (
    CONFIRMED,
    UNCONFIRMED,
    TermEdge,
    derive,
    referenced_end,
    relationship_state,
    stating_rows,
    types_in_force,
)
from provisa.entities.graph import (
    KEY_END,
    EdgeEnd,
    EdgeSource,
    EdgeType,
    JunctionEnd,
    Typing,
)
from provisa.entities.runner import ScanBook
from tests.helpers import store_ref

from tests.unit.test_entities_graph import (  # noqa: F401 -- the DuckDB fixtures
    _key,
    _plan,
    _refresh,
    _table_edges,
    built,
    con,
)

#: Terms: company 10, person 20, lei 30 (level 1's class term 31 and level 2's 32 are kinds of
#: it), region 40, party 50 (company is a kind of party).
COMPANY, PERSON, LEI, LEVEL1, LEVEL2, REGION, PARTY = 10, 20, 30, 31, 32, 40, 50
ENTITY_TERMS = {"company": COMPANY, "person": PERSON, "lei": LEI, "region": REGION, "party": PARTY}
CLOSURES = {
    LEI: frozenset({LEI, LEVEL1, LEVEL2}),
    PARTY: frozenset({PARTY, COMPANY}),
}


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
        "via_table_id": None,
        **over,
    }


def _src(entity: str, table_id: int, column: str, role: str, term_id: int) -> dict:
    """A source grounding as ``groundings.entity_sources`` lists it, with the term its column
    grounds; each table keyed by its id (REQ-2281 amended 2026-12-02)."""
    return {
        "entity": entity,
        "term_id": term_id,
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
    _src("company", 1, "name", "name", COMPANY),
    _src("person", 2, "email", "identifier", PERSON),
    _src("lei", 3, "child", "identifier", LEVEL2),
    _src("lei", 4, "lei", "identifier", LEVEL1),
    _src("region", 4, "region", "name", REGION),
]
EMPLOYER = _rel("employer", 2, "employer", 1, "name")
PARENT_REL = _rel("level2_parent", 3, "parent", 4, "lei", relation_kind="hierarchical")
WORKS_FOR = TermEdge(PERSON, COMPANY, "RELATED_TO", "WORKS_FOR")
CHILD_OF = TermEdge(LEVEL2, LEVEL1, "PART_OF", "CHILD_OF")


def _derive(rels, edges, sources=SOURCES):
    return derive(rels, sources, edges, CLOSURES, ENTITY_TERMS)


# -- entity edges come only from confirmed term edges ---------------------------------------------


def test_a_related_relationship_states_edges_under_its_confirmed_term_edges_alias():
    [d] = _derive([EMPLOYER], [WORKS_FOR])
    assert (d.row_entity, d.end_entity, d.inverted) == ("person", "company", False)
    assert d.edge_type == EdgeType("WORKS_FOR", "person", "company")
    [row] = stating_rows([d])
    assert (row["relationship_id"], row["edge_type"], row["term_edge_type"]) == (
        "employer",
        "WORKS_FOR",
        "RELATED_TO",
    )
    assert (row["from_entity"], row["to_entity"], row["hierarchical"]) == (
        "person",
        "company",
        False,
    )


def test_without_an_alias_the_edges_are_served_under_the_term_edges_type():
    [d] = _derive([EMPLOYER], [TermEdge(PERSON, COMPANY, "RELATED_TO")])
    assert d.edge_type.name == "RELATED_TO"


def test_no_confirmed_term_edge_no_entity_edges():
    # A table relationship alone states nothing: the term edge it proposes waits on a steward.
    assert _derive([EMPLOYER], []) == []
    # A term edge of another type, or between other terms, does not cover it.
    assert _derive([EMPLOYER], [TermEdge(PERSON, COMPANY, "PART_OF")]) == []
    assert _derive([EMPLOYER], [TermEdge(PERSON, REGION, "RELATED_TO")]) == []


def test_a_related_term_edge_read_from_the_referenced_end_states_the_edges_reversed():
    [d] = _derive([EMPLOYER], [TermEdge(COMPANY, PERSON, "RELATED_TO", "EMPLOYS")])
    assert d.inverted is True
    assert d.edge_type == EdgeType("EMPLOYS", "company", "person")


def test_a_hierarchical_relationship_states_part_of_from_the_child_to_the_parent():
    # Many to one: the referenced (one) side is the parent, so PART_OF reads from the row (the
    # child) to the referenced row. The term edge between level 2's and level 1's class terms
    # rolls up to the lei entity both are kinds of.
    [d] = _derive([PARENT_REL], [CHILD_OF])
    assert (d.row_entity, d.end_entity, d.inverted) == ("lei", "lei", False)
    assert d.edge_type == EdgeType("CHILD_OF", "lei", "lei", hierarchical=True)
    # A PART_OF term edge read the other way (parent to child) does not cover it.
    assert _derive([PARENT_REL], [TermEdge(LEVEL1, LEVEL2, "PART_OF")]) == []


def test_cardinality_not_the_declared_direction_gives_the_parent():
    # Declared one to many from level 2: level 2 is now the one side, the parent.
    one_to_many = {**PARENT_REL, "cardinality": "one-to-many"}
    assert _derive([one_to_many], [CHILD_OF]) == []
    [d] = _derive([one_to_many], [TermEdge(LEVEL1, LEVEL2, "PART_OF", "CHILD_OF")])
    assert d.inverted is True
    assert d.edge_type == EdgeType("CHILD_OF", "lei", "lei", hierarchical=True)
    # A one-to-one hierarchical relationship has no parent and is refused (REQ-2371).
    assert _derive([{**PARENT_REL, "cardinality": "one-to-one"}], [CHILD_OF]) == []


def test_identity_and_lookup_relationships_state_no_edges():
    for kind in ("identity", "lookup"):
        assert _derive([{**EMPLOYER, "relation_kind": kind}], [WORKS_FOR]) == []


def test_a_relationship_whose_end_resolves_to_no_entity_yields_nothing():
    unresolved = _rel("x", 2, "employer", 1, "address")
    assert _derive([unresolved], [WORKS_FOR]) == []


def test_a_row_with_only_a_foreign_key_to_a_tables_key_reaches_its_hub_row():
    # REQ-2281 (amended 2026-12-02): an order row holds no name or identifier of the company,
    # only company_id, referencing t1's key (no grounding); through the relationship it references
    # the company's hub row, located by that key.
    order = _src("order", 5, "order_no", "identifier", 60)
    rel = _rel("order_company", 5, "company_id", 1, "id")
    terms = {**ENTITY_TERMS, "order": 60}
    [d] = derive([rel], [*SOURCES, order], [TermEdge(60, COMPANY, "RELATED_TO")], CLOSURES, terms)
    assert (d.row_entity, d.end_entity) == ("order", "company")
    end = referenced_end([*SOURCES, order], "company", 1, "id", {})
    assert end == EdgeEnd(table_name="t1", column_name="id", role=KEY_END)
    # A column that is neither grounded nor the table's key resolves to no hub row.
    assert referenced_end(SOURCES, "company", 1, "founded", {}) is None


def test_a_keyed_entitys_authoritative_rows_state_edges_under_a_confirmed_term_edge():
    # REQ-2281 (amended 2026-12-03, cddda6318b): a keyed entity's authoritative table (t6,
    # grounded by its key alone) resolves each row to its hub row, as a name or identifier
    # grounding does, so its relationships state edges under confirmed term edges both ways: its
    # rows referencing a company's name, and another table's rows referencing its key.
    inquiry = {**_src("inquiry", 6, "id", "key", 70)}
    terms = {**ENTITY_TERMS, "inquiry": 70}
    sources = [*SOURCES, inquiry]
    about = _rel("inquiry_company", 6, "company", 1, "name")
    edges = [TermEdge(70, COMPANY, "RELATED_TO", "ABOUT"), TermEdge(PERSON, 70, "RELATED_TO")]
    [d] = derive([about], sources, edges, CLOSURES, terms)
    assert (d.row_entity, d.end_entity, d.edge_type.name) == ("inquiry", "company", "ABOUT")
    [row] = stating_rows([d])
    assert (row["table_id"], row["from_entity"], row["to_entity"]) == (6, "inquiry", "company")
    # A person's row referencing an inquiry by its key reaches the inquiry's hub row.
    asked = _rel("asked", 2, "inquiry_id", 6, "id")
    [d] = derive([asked], sources, edges, CLOSURES, terms)
    assert (d.row_entity, d.end_entity, d.edge_type.name) == ("person", "inquiry", "RELATED_TO")
    assert referenced_end(sources, "inquiry", 6, "id", {}) == EdgeEnd(
        table_name="t6", column_name="id", role=KEY_END
    )
    state = relationship_state(about, sources, derive([about], sources, edges, CLOSURES, terms))
    assert state is not None and state["state"] == CONFIRMED
    # Without the confirmed term edge, no edges.
    assert derive([about], sources, [], CLOSURES, terms) == []


# -- rollup ---------------------------------------------------------------------------------------


def test_a_narrower_entitys_edge_rolls_up_to_the_broader_entitys_hub_rows():
    # company is a kind of party, and both are entities: a company row resolves to a company hub
    # row and to a party hub row (groundings.entity_sources lists it under each). The term edge
    # person WORKS_FOR company states edges between people and companies, and between people and
    # the parties those companies are.
    party = _src("party", 1, "name", "name", COMPANY)
    found = _derive([EMPLOYER], [WORKS_FOR], [*SOURCES, party])
    assert sorted((d.row_entity, d.end_entity, d.edge_type.name) for d in found) == [
        ("person", "company", "WORKS_FOR"),
        ("person", "party", "WORKS_FOR"),
    ]
    assert len({d.id for d in found}) == 2
    assert [(t.from_entity, t.to_entity) for t in types_in_force(found)] == [
        ("person", "company"),
        ("person", "party"),
    ]


def test_a_term_edge_on_a_broader_term_than_the_entitys_states_no_edges_for_it():
    # A term edge person RELATED_TO party covers the company rows (company is a kind of party),
    # but its edges join party hub rows only: the company entity's term is narrower than the
    # term edge's end.
    party = _src("party", 1, "name", "name", COMPANY)
    found = _derive([EMPLOYER], [TermEdge(PERSON, PARTY, "RELATED_TO")], [*SOURCES, party])
    assert [(d.row_entity, d.end_entity) for d in found] == [("person", "party")]


# -- junction-backed relationships (rule 4) -----------------------------------------------------


def _through(rel: dict, via_id: int, near: str, far: str, **over) -> dict:
    """``rel`` through junction table ``via_id`` (its key ``id``), as
    ``edge_derivation.association_relationships`` lists it."""
    return {
        **rel,
        "cardinality": "many-to-many",
        "via_table_id": via_id,
        "via_table_name": f"t{via_id}",
        "via_source_id": "lake",
        "via_schema_name": "facts",
        "via_domain_id": "sales",
        "via_source_column": near,
        "via_target_column": far,
        "via_type_column": None,
        "via_type_value": None,
        "via_key_columns": ("id",),
        **over,
    }


#: Payments (t9): each row a person paying a company, stated by the fact table's own domain. The
#: ends are the ones the relationship declares: person 2's email and company 1's key.
PAID = _through(_rel("paid", 2, "email", 1, "id"), 9, "payer", "payee")
PAYS = TermEdge(PERSON, COMPANY, "RELATED_TO", "PAYS")


def test_a_junction_backed_relationship_states_edges_from_its_junction_table():
    [d] = _derive([PAID], [PAYS])
    assert (d.row_entity, d.end_entity, d.inverted) == ("person", "company", False)
    [row] = stating_rows([d])
    assert (row["table_id"], row["table_name"], row["domain_id"]) == (9, "t9", "sales")
    assert (row["source_id"], row["schema_name"]) == ("lake", "facts")
    # The row of the edge: its two referring columns, then the key that tells it apart.
    assert row["stated_columns"] == ("payer", "payee", "id")
    assert (row["near_column"], row["near_table_name"], row["near_end_column"]) == (
        "payer",
        "t2",
        "email",
    )
    assert (row["source_column"], row["target_column"]) == ("payee", "id")
    # The term edge read the other way states them reversed.
    [d] = _derive([PAID], [TermEdge(COMPANY, PERSON, "RELATED_TO", "PAID_BY")])
    assert d.inverted is True


def test_a_junction_whose_declared_ends_resolve_to_no_entity_states_none():
    # The source end is the column the relationship declares, not any grounding of its table.
    loose = {**PAID, "source_column": "phone"}
    assert _derive([loose], [PAYS]) == []


def test_a_junction_backed_hierarchys_parent_is_its_via_target_end():
    through = _through(
        _rel("owned", 4, "lei", 4, "lei", relation_kind="hierarchical"), 9, "child", "parent"
    )
    [d] = _derive([through], [TermEdge(LEI, LEI, "PART_OF", "OWNED_BY")])
    assert d.inverted is False
    assert d.edge_type == EdgeType("OWNED_BY", "lei", "lei", hierarchical=True)


def test_one_junction_holding_several_relationships_states_each_from_its_own_rows():
    typed = {**PAID, "via_type_column": "kind", "via_type_value": "fee"}
    [row] = stating_rows(_derive([typed], [PAYS]))
    assert (row["kind_column"], row["kind_map"]) == ("kind", {"fee": "PAYS"})
    assert row["stated_columns"] == ("payer", "payee", "kind", "id")


def test_a_junctions_domain_governs_its_edges_by_the_columns_they_state():
    from provisa.entities.governance import edge_inputs

    [read] = edge_inputs(stating_rows(_derive([PAID], [PAYS])), {"sales": 9003}, {})
    assert (read.table_id, read.domain_id, read.columns) == (9, "sales", ("payer", "payee", "id"))


# -- the relationship's form ----------------------------------------------------------------------


def test_the_form_says_whether_its_term_edge_is_confirmed():
    state = relationship_state(EMPLOYER, SOURCES, [])
    assert state is not None
    assert (state["term_edge_type"], state["state"], state["edges"]) == (
        "RELATED_TO",
        UNCONFIRMED,
        [],
    )
    state = relationship_state(EMPLOYER, SOURCES, _derive([EMPLOYER], [WORKS_FOR]))
    assert state is not None
    assert state["state"] == CONFIRMED
    assert state["edges"] == [
        {"edge_type": "WORKS_FOR", "from_entity": "person", "to_entity": "company"}
    ]
    assert relationship_state(_rel("x", 2, "employer", 1, "address"), SOURCES, []) is None


# -- the edges, on DuckDB -------------------------------------------------------------------------


def _source(row: dict) -> EdgeSource:
    """A stating relationship as the edge plan reads it (plans.load_edge_plan): level 2's parent
    column referencing level 1's LEI."""
    t = EdgeType(row["edge_type"], row["from_entity"], row["to_entity"], row["hierarchical"])
    return EdgeSource(
        id=row["id"],
        domain_id=row["domain_id"],
        table_name="level2",
        table_ref=exp.table_("level2", db="src", quoted=True),
        fk_column=row["source_column"],
        end=EdgeEnd("level1", "lei", "identifier", "lei"),
        row_columns=("child",),
        typings=(Typing(t, row["inverted"]),),
    )


def test_a_confirmed_term_edge_builds_its_edges_and_without_it_the_refresh_removes_them(
    con,  # noqa: F811
    built,  # noqa: F811
):
    [row] = stating_rows(_derive([PARENT_REL], [CHILD_OF]))
    assert (row["origin"], row["edge_type"]) == ("term_edge", "CHILD_OF")
    book = ScanBook()
    _refresh(_plan([_source(row)]), built, book)
    k = {v: _key(con, v) for v in ("A1", "B2", "C3", "Z9")}
    # Every level 2 row states CHILD_OF from the child to its parent.
    assert _table_edges(con, built) == {
        (k["A1"], "CHILD_OF", k["B2"]),
        (k["B2"], "CHILD_OF", k["C3"]),
        (k["A1"], "CHILD_OF", k["C3"]),
        (k["A1"], "CHILD_OF", k["Z9"]),
    }
    edges = con.execute(
        f"SELECT DISTINCT source_ref, origin FROM {store_ref(built, _edge_table())}"
    ).fetchall()
    assert edges == [("level2#level2_parent:CHILD_OF:lei:lei", "declared")]
    # The term edge no longer confirmed: the relationship states nothing, and the refresh
    # removes its edges.
    assert stating_rows(_derive([PARENT_REL], [])) == []
    _refresh(_plan([]), built, book)
    assert _table_edges(con, built) == set()


HOLDS = EdgeType("HOLDS", "lei", "lei")


def _holdings(kind: str | None = None) -> EdgeSource:
    """Holdings, a fact between two LEIs, as the edge plan reads a junction: its holder column
    refers to level 1's LEI, as its held column does."""
    lei = EdgeEnd("level1", "lei", "identifier", "lei")
    return EdgeSource(
        id="holds",
        domain_id="gleif",
        table_name="holdings",
        table_ref=exp.table_("holdings", db="src", quoted=True),
        fk_column="held",
        end=lei,
        typings=(Typing(HOLDS, False, None if kind is None else (kind,)),),
        row_columns=(),
        kind_column=None if kind is None else "kind",
        junction=JunctionEnd("holder", lei, ("id",)),
    )


def _with_holdings(db) -> None:
    db.execute("CREATE TABLE src.holdings (id INTEGER, holder VARCHAR, held VARCHAR, kind VARCHAR)")
    db.execute(
        "INSERT INTO src.holdings VALUES (1, 'A1', 'b2', 'voting'), (2, 'A1', 'B2', 'voting'), "
        "(3, 'B2', 'C3', 'debt'), (4, 'A1', NULL, 'debt'), (5, 'A1', 'none', 'debt')"
    )


def _held(db, store) -> list[tuple]:
    return db.execute(
        "SELECT from_key, type, to_key, source_ref, source_row, score "
        f"FROM {store_ref(store, _edge_table())} ORDER BY source_row"
    ).fetchall()


def test_each_junction_row_is_one_edge_and_parallel_rows_stay_apart(con, built):  # noqa: F811
    _with_holdings(con)
    _refresh(_plan([_holdings()]), built, ScanBook())
    k = {v: _key(con, v) for v in ("A1", "B2", "C3")}
    # Rows 1 and 2 relate the same two hub rows: two edges. Rows 4 and 5 refer to no hub row.
    assert _held(con, built) == [
        (k["A1"], "HOLDS", k["B2"], "holdings#holds", "A1␟B2␟2", 1.0),
        (k["A1"], "HOLDS", k["B2"], "holdings#holds", "A1␟b2␟1", 1.0),
        (k["B2"], "HOLDS", k["C3"], "holdings#holds", "B2␟C3␟3", 1.0),
    ]


def test_a_junction_holding_several_relationships_states_the_rows_of_its_type(con, built):  # noqa: F811
    _with_holdings(con)
    _refresh(_plan([_holdings("debt")]), built, ScanBook())
    assert [r[4] for r in _held(con, built)] == ["B2␟C3␟debt␟3"]


def _edge_table():
    from provisa.entities.served import edge_table

    return edge_table("gleif")


def test_the_edges_are_served_to_cypher_under_the_alias_alone():
    # REQ-2281 rule 3: served under the term edge's alias; inverse names are retired.
    from provisa.entities.served import EDGES, HUB, edge_relationships

    found = _derive([EMPLOYER], [WORKS_FOR])
    rows = stating_rows(found)
    # REQ-2281 (amended 2026-12-01): each hub and edge table a registered view, by its id.
    ids = {(HUB, "company"): 101, (HUB, "person"): 102}
    ids |= {(EDGES, d["domain_id"]): 300 + i for i, d in enumerate(rows)}
    rels = edge_relationships(
        [{"name": "company", "term_id": 1}, {"name": "person", "term_id": 2}],
        rows,
        naming_rules=[],
        ids=ids,
    )
    assert [(r["cypher_type"], r["via_type_value"]) for r in rels] == [("WORKS_FOR", "WORKS_FOR")]
