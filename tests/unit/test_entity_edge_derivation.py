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
association whose ends resolve to entities yields edges of the one type connecting them, by rule;
several, none, or a type relating an entity to itself wait in the entity relationship review, where
a guess is scored by the hybrid of its signals against the org's auto threshold and floor; an
identity relationship yields none, and a changed kind re-derives. The edges a derived relationship
yields are built on the serving engine (DuckDB here) as any other."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import pytest

from provisa.entities.edge_derivation import (
    ACCEPTED,
    AUTO,
    CONFLICT,
    OWN,
    REJECTED,
    REVIEW,
    Decision,
    Derived,
    GuessAsk,
    Measured,
    Referencing,
    Thresholds,
    connecting,
    derive,
    guess_prompt,
    hybrid_score,
    measure,
    own_name,
    parse_guess,
    parse_thresholds,
    referenced_end,
    review,
    shape_fit,
    signals_of,
    stating_rows,
    types_in_force,
)
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeSource, EdgeType, typings
from provisa.entities.model import EntityRefused
from provisa.entities.runner import ScanBook

from tests.unit.test_entities_graph import (  # noqa: F401 -- the DuckDB fixtures
    LEI,
    PARENT,
    _build,
    _key,
    _plan,
    _refresh,
    _store,
    _table_edges,
    built,
    con,
)

EMPLOYS = EdgeType("EMPLOYS", "company", "person", "EMPLOYED_BY")
ADVISES = EdgeType("ADVISES", "company", "person", "ADVISED_BY")
LOCATED = EdgeType("LOCATED_IN", "lei", "region", "LOCATION_OF")


def _rel(rel_id: str, table_id: int, column: str, target_id: int, target_column: str, **over):
    return {
        "id": rel_id,
        "table_id": table_id,
        "source_column": column,
        "target_table_id": target_id,
        "target_column": target_column,
        "cardinality": "many-to-one",
        "alias": None,
        "relation_kind": "association",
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


def _one(rels, types, decisions=None) -> Derived:
    [d] = derive(rels, SOURCES, types, decisions or {})
    return d


# -- the options ----------------------------------------------------------------------------------


def test_a_type_connects_its_entities_by_its_name_or_the_other_way_round_by_its_inverse():
    assert connecting([EMPLOYS], "company", "person") == ("EMPLOYS",)
    assert connecting([EMPLOYS], "person", "company") == ("EMPLOYED_BY",)
    assert connecting([PARENT], "lei", "lei") == ("PARENT_OF", "CHILD_OF")
    assert connecting([EMPLOYS], "lei", "lei") == ()


# -- what follows (REQ-2371, amended 2026-12-02: the association is the edge) ---------------------


def test_an_association_between_grounded_entities_is_an_edge_under_its_own_name():
    # Its own name is the type Cypher serves the relationship under (employer, many to one:
    # BELONGS_TO_EMPLOYER), from the row's entity to the referenced one, with one inverse name.
    d = _one([EMPLOYER], [])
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
    # only company_id, referencing t1's key (no grounding); through the association it references
    # the company's hub row, located by that key, and yields an edge.
    order = _src("order", 5, "order_no", "identifier")
    rel = _rel("order_company", 5, "company_id", 1, "id")
    [d] = derive([rel], [*SOURCES, order], [], {})
    assert (d.state, d.row_entity, d.end_entity) == (OWN, "order", "company")
    end = referenced_end([*SOURCES, order], "company", 1, "id", {})
    assert end == EdgeEnd(table_name="t1", column_name="id", role=KEY_END)
    # A column that is neither grounded nor the table's key resolves to no hub row.
    assert referenced_end(SOURCES, "company", 1, "founded", {}) is None


def test_an_alias_names_the_own_type_in_upper_snake_case():
    d = _one([{**EMPLOYER, "alias": "works for"}], [])
    assert (d.edge_type, own_name({**EMPLOYER, "alias": "worksFor"})) == ("WORKS_FOR", "WORKS_FOR")


def test_associations_with_one_own_name_between_the_same_entities_state_one_type():
    other = _rel("contractor", 2, "contractor", 1, "name", alias="BELONGS_TO_EMPLOYER")
    found = derive([EMPLOYER, other], SOURCES, [], {})
    assert [(d.state, d.edge_type) for d in found] == [(OWN, "BELONGS_TO_EMPLOYER")] * 2
    assert [t.name for t in types_in_force([], found)] == ["BELONGS_TO_EMPLOYER"]


def test_an_own_name_held_between_other_entities_is_a_conflict_with_no_edges():
    clash = {**REGION_REL, "alias": "BELONGS_TO_EMPLOYER"}
    found = derive([EMPLOYER, clash], SOURCES, [], {})
    assert [d.state for d in found] == [CONFLICT, CONFLICT]
    assert stating_rows(found) == []
    held = derive([EMPLOYER], SOURCES, [EdgeType("BELONGS_TO_EMPLOYER", "lei", "lei", "X_OF")], {})
    assert held[0].state == CONFLICT


def test_a_listed_type_named_as_the_association_is_its_type():
    # A steward lists the own name to give it an inverse of its own, or mark it hierarchical.
    listed = EdgeType("WORKS_FOR", "person", "company", "EMPLOYS_PERSON")
    d = _one([{**EMPLOYER, "alias": "WORKS_FOR"}], [listed])
    assert (d.state, d.edge_type, d.own, d.options) == (OWN, "WORKS_FOR", listed, ())
    by_inverse = _one([{**EMPLOYER, "alias": "EMPLOYED_BY"}], [EMPLOYS])
    assert (by_inverse.state, by_inverse.edge_type, by_inverse.own) == (OWN, "EMPLOYED_BY", EMPLOYS)
    assert types_in_force([EMPLOYS], [by_inverse]) == [EMPLOYS]


def test_a_listed_type_connecting_the_entities_is_proposed_while_the_edges_follow():
    d = _one([EMPLOYER], [EMPLOYS, ADVISES])
    assert (d.state, d.options, d.edge_type) == (
        REVIEW,
        ("EMPLOYED_BY", "ADVISED_BY"),
        "BELONGS_TO_EMPLOYER",
    )
    assert [r["edge_type"] for r in stating_rows([d])] == ["BELONGS_TO_EMPLOYER"]
    self_type = _one([PARENT_REL], [PARENT])
    assert (self_type.state, self_type.options) == (REVIEW, ("PARENT_OF", "CHILD_OF"))


def test_an_identity_relationship_yields_nothing():
    identity = {**EMPLOYER, "relation_kind": "identity"}
    assert derive([identity], SOURCES, [EMPLOYS], {}) == []


def test_a_relationship_whose_end_resolves_to_no_entity_yields_nothing():
    unresolved = _rel("x", 2, "employer", 1, "address")
    assert derive([unresolved], SOURCES, [EMPLOYS], {}) == []


def test_an_accepted_unification_types_the_edges_while_its_type_connects_the_entities():
    accepted = {"level2_parent": Decision("level2_parent", ACCEPTED, "CHILD_OF")}
    d = _one([PARENT_REL], [PARENT], accepted)
    assert (d.state, d.edge_type) == (ACCEPTED, "CHILD_OF")
    # The type taken off the list: its edges follow under its own name again.
    assert (_one([PARENT_REL], [], accepted).state, _one([PARENT_REL], [], accepted).edge_type) == (
        OWN,
        "BELONGS_TO_PARENT",
    )


def test_a_rejected_unification_keeps_its_own_name():
    rejected = {"employer": Decision("employer", REJECTED, reason="no")}
    d = _one([EMPLOYER], [EMPLOYS], rejected)
    assert (d.state, d.edge_type) == (REJECTED, "BELONGS_TO_EMPLOYER")
    assert [r["origin"] for r in stating_rows([d])] == ["rejected"]


def test_an_undone_automatic_unification_waits_in_review():
    undone = {
        "employer": Decision("employer", "proposed", auto_undone=True, options=("EMPLOYED_BY",))
    }
    assert _one([EMPLOYER], [EMPLOYS], undone).state == REVIEW


def test_a_guess_against_changed_options_is_scored_again():
    held = {"employer": Decision("employer", "proposed", options=("EMPLOYED_BY",))}
    assert _one([EMPLOYER], [EMPLOYS, ADVISES], held).needs_score
    same = {"employer": Decision("employer", "proposed", options=("EMPLOYED_BY", "ADVISED_BY"))}
    assert not _one([EMPLOYER], [EMPLOYS, ADVISES], same).needs_score


# -- the hybrid score ----------------------------------------------------------------------------


def test_the_shape_fits_a_hierarchical_type_as_a_many_to_one_self_reference():
    assert shape_fit(PARENT, self_reference=True, cardinality="many-to-one") == 1.0
    assert shape_fit(PARENT, self_reference=False, cardinality="many-to-one") == 0.25
    assert shape_fit(EMPLOYS, self_reference=False, cardinality="many-to-one") == 1.0
    assert shape_fit(EMPLOYS, self_reference=False, cardinality="many-to-many") == 0.5


def test_a_cycle_fits_no_hierarchical_type_and_any_other():
    # A hierarchical type's edges never form a cycle (the edge build refuses one by name).
    assert shape_fit(PARENT, self_reference=True, cardinality="many-to-one", cyclic=True) == 0.0
    assert shape_fit(PARENT, self_reference=True, cardinality="many-to-one", cyclic=False) == 1.0
    peer = EdgeType("KNOWS", "lei", "lei", "KNOWN_BY")
    assert shape_fit(peer, self_reference=True, cardinality="many-to-one", cyclic=True) == 1.0


def test_the_measured_resolution_and_cycle_are_signals_of_the_score():
    d = _one([PARENT_REL], [PARENT])
    plain = signals_of(d, "CHILD_OF", 0.9, types=[PARENT], typed=[], measured=Measured())
    assert plain["resolution"] is None
    resolved = signals_of(
        d, "CHILD_OF", 0.9, types=[PARENT], typed=[], measured=Measured(resolution=0.4)
    )
    assert resolved["resolution"] == 0.4
    # The resolution is one more factor of the geometric mean.
    assert hybrid_score(resolved) == pytest.approx(
        (0.9 * 1.0 * plain["shape_fit"] * 0.4) ** (1 / 4), abs=1e-4
    )
    cyclic = signals_of(
        d, "CHILD_OF", 0.9, types=[PARENT], typed=[], measured=Measured(0.4, cyclic=True)
    )
    assert cyclic["shape_fit"] == 0.0 and hybrid_score(cyclic) == 0.0


def test_the_score_is_the_geometric_mean_of_the_signals_present():
    assert hybrid_score({"a": 1.0, "b": 0.25, "c": None}) == 0.5
    assert hybrid_score({"a": None}) is None


def test_a_guess_outside_the_options_scores_zero():
    d = _one([EMPLOYER], [EMPLOYS, ADVISES])
    signals = signals_of(
        d, "LOCATED_IN", 0.99, types=[EMPLOYS, ADVISES, LOCATED], typed=[], measured=Measured()
    )
    assert signals["domain_fit"] == 0.0 and hybrid_score(signals) == 0.0


def test_agreement_is_the_share_of_typed_relationships_between_the_same_entities():
    d = _one([EMPLOYER], [EMPLOYS, ADVISES])
    other = _rel("contractor", 2, "contractor", 1, "name")
    typed = derive(
        [other],
        SOURCES,
        [EMPLOYS, ADVISES],
        {"contractor": Decision("contractor", ACCEPTED, "EMPLOYED_BY")},
    )
    signals = signals_of(
        d, "EMPLOYED_BY", 0.8, types=[EMPLOYS, ADVISES], typed=typed, measured=Measured()
    )
    assert (signals["agreement"], signals["domain_fit"], signals["shape_fit"]) == (1.0, 1.0, 1.0)
    assert (
        signals_of(
            d, "ADVISED_BY", 0.8, types=[EMPLOYS, ADVISES], typed=typed, measured=Measured()
        )["agreement"]
        == 0.0
    )


# -- the thresholds and the review ----------------------------------------------------------------


def test_the_thresholds_are_checked_and_default_when_unset():
    assert parse_thresholds(None) == Thresholds(0.9, 0.3)
    assert parse_thresholds({"auto_threshold": 0.8, "floor": 0.1}) == Thresholds(0.8, 0.1)
    for block, code in (
        ({"auto_threshold": 1.5}, "entity.edge_threshold_range"),
        ({"floor": "low"}, "entity.edge_threshold_range"),
        ({"auto_threshold": 0.4, "floor": 0.5}, "entity.edge_threshold_order"),
    ):
        with pytest.raises(EntityRefused) as refused:
            parse_thresholds(block)
        assert refused.value.code == code


def _scored(rel_id: str, score: float | None, **over) -> Derived:
    rel = _rel(rel_id, 2, rel_id, 1, "name")
    options = ("EMPLOYED_BY", "ADVISED_BY")
    decision = Decision(
        rel_id, "proposed", guess="EMPLOYED_BY", options=options, score=score, **over
    )
    return Derived(rel, "person", "company", options, REVIEW, None, decision)


def test_the_review_lists_by_score_hides_below_the_floor_and_keeps_unscored_ones():
    rows = [
        _scored("low", 0.2),
        _scored("mid", 0.5),
        _scored("high", 0.8),
        _scored("failed", None, guess_error="no key"),
        Derived(_rel("clash", 2, "x", 1, "name"), "person", "company", (), CONFLICT),
    ]
    listed = review(rows, Thresholds(0.9, 0.3))
    assert [r["relationship_id"] for r in listed["items"]] == ["high", "mid", "clash", "failed"]
    assert listed["items"][3]["guess_error"] == "no key"


def test_the_review_lists_automatic_applications_for_undo_and_rejections_for_reopening():
    auto = Derived(
        EMPLOYER,
        "company",
        "person",
        ("EMPLOYED_BY",),
        AUTO,
        "EMPLOYED_BY",
        Decision("employer", AUTO, "EMPLOYED_BY", score=0.95),
    )
    rejected = Derived(
        PARENT_REL, "lei", "lei", ("PARENT_OF", "CHILD_OF"), REJECTED, "BELONGS_TO_PARENT"
    )
    listed = review([auto, rejected], Thresholds())
    assert [r["relationship_id"] for r in listed["applied"]] == ["employer"]
    assert [r["relationship_id"] for r in listed["rejected"]] == ["level2_parent"]
    assert listed["items"] == []
    # Both yield edges: the unified type, and the own name kept.
    assert [r["relationship_id"] for r in listed["typed"]] == ["employer", "level2_parent"]


# -- the model's guess ---------------------------------------------------------------------------


def _ask(options=("EMPLOYED_BY", "ADVISED_BY")) -> GuessAsk:
    return GuessAsk(
        "employer (t2.employer -> t1.name)", "person", "company", options, (EMPLOYS, ADVISES)
    )


def test_the_prompt_proposes_a_unification_or_keeping_the_own_name():
    # REQ-2371 (amended 2026-12-02): the guess only proposes unifying the association under a
    # listed type; null keeps its own name.
    prompt = guess_prompt(_ask())
    assert "employer (t2.employer -> t1.name)" in prompt
    assert "EMPLOYED_BY, ADVISED_BY" in prompt
    assert "unify" in prompt and "null to keep its own name" in prompt


def test_the_models_answer_is_read_strictly():
    assert parse_guess('Here: {"type": "EMPLOYED_BY", "confidence": 0.7}', _ask()).choice == (
        "EMPLOYED_BY"
    )
    assert parse_guess('{"type": null, "confidence": 0.2}', _ask()).choice is None
    for bad in ("no json", '{"type": "x", "confidence": 2}', '{"type": 3, "confidence": 0.5}'):
        with pytest.raises(ValueError):
            parse_guess(bad, _ask())


# -- the edges, on DuckDB --------------------------------------------------------------------------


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
            typings(edge_type=row["edge_type"], kind_column=None, kind_map=None, types=[PARENT])
        ),
    )


def test_an_accepted_relationship_builds_its_edges_and_a_changed_kind_removes_them(con, built):  # noqa: F811
    accepted = {"level2_parent": Decision("level2_parent", ACCEPTED, "CHILD_OF")}
    [row] = stating_rows(derive([PARENT_REL], SOURCES, [PARENT], accepted))
    assert row["origin"] == "accepted"
    book = ScanBook()
    _refresh(_plan([_source(row)]), built, book)
    k = {v: _key(con, v) for v in ("A1", "B2", "C3", "Z9")}
    # Every level 2 row states CHILD_OF its parent, whatever its kind column says: the parent
    # PARENT_OF the child.
    assert _table_edges(con, built) == {
        (k["B2"], "PARENT_OF", k["A1"]),
        (k["C3"], "PARENT_OF", k["B2"]),
        (k["C3"], "PARENT_OF", k["A1"]),
        (k["Z9"], "PARENT_OF", k["A1"]),
    }
    edges = con.execute(
        f"SELECT DISTINCT source_ref, origin FROM {built.ref(_edge_table())}"
    ).fetchall()
    assert edges == [("level2#level2_parent", "declared")]
    # The relationship made an identity: it yields no edges, and the refresh removes them.
    identity = {**PARENT_REL, "relation_kind": "identity"}
    assert stating_rows(derive([identity], SOURCES, [PARENT], accepted)) == []
    _refresh(_plan([]), built, book)
    assert _table_edges(con, built) == set()


def _edge_table():
    from provisa.entities.served import edge_table

    return edge_table("gleif")


# -- the measured signals, on DuckDB --------------------------------------------------------------


def _referencing(store) -> Referencing:
    """Level 2's parent column referencing level 1's LEI, read through the gleif link table."""
    from provisa.entities.served import link_table

    links = (store.ref(link_table("gleif")),)
    return Referencing(
        table_name="level2",
        table_ref='"src"."level2"',
        fk_column="parent",
        row_entity="lei",
        row_columns=("child",),
        end_entity=LEI,
        end=EdgeEnd("level1", "lei", "identifier", "lei"),
        row_links=links,
        end_links=links,
    )


def _measure(store, *, cycle: bool) -> Measured:
    import asyncio

    return asyncio.run(measure(_referencing(store), store.read, cycle=cycle))


def test_the_resolution_is_the_share_of_referencing_rows_resolving_weighted_by_link_score(
    con,  # noqa: F811
    built,  # noqa: F811
):
    # Every level 2 row's child and parent resolve to a hub row, exactly.
    assert _measure(built, cycle=False) == Measured(resolution=1.0, cyclic=None)
    # A row whose ends resolve to no hub row counts, at 0; a row without a key does not count.
    con.execute("INSERT INTO src.level2 VALUES ('Q1', 'Q7', NULL), ('B2', NULL, NULL)")
    assert _measure(built, cycle=False).resolution == 0.8
    # A referenced end resolving at a link score of 0.5 weighs its row by it.
    from provisa.entities.served import link_table

    con.execute(
        f"UPDATE {built.ref(link_table('gleif'))} SET score = 0.5 "
        "WHERE source_table = 'level1' AND raw_value = 'Z9'"
    )
    assert _measure(built, cycle=False).resolution == 0.7


def test_no_referencing_row_measures_no_resolution(con, built):  # noqa: F811
    con.execute("DELETE FROM src.level2")
    assert _measure(built, cycle=True) == Measured(resolution=None, cyclic=False)


def test_the_cycle_check_walks_the_relationships_own_edges_on_the_engine(con, built):  # noqa: F811
    # A1 -> B2 -> C3 and A1 -> C3, A1 -> Z9: no row reaches itself.
    assert _measure(built, cycle=True).cyclic is False


def test_a_relationship_whose_edges_close_a_cycle_is_measured_cyclic(con):  # noqa: F811
    # C3's parent is A1, whose parent is C3 (and B2, whose parent is C3): a cycle.
    con.execute("INSERT INTO src.level2 VALUES ('C3', 'A1', 'IS_DIRECTLY_CONSOLIDATED_BY')")
    store = _store(con)
    _build(store)
    assert _measure(store, cycle=True).cyclic is True


def test_a_self_loop_is_a_cycle(con):  # noqa: F811
    con.execute("INSERT INTO src.level2 VALUES ('Z9', 'Z9', NULL)")
    store = _store(con)
    _build(store)
    assert _measure(store, cycle=True).cyclic is True


def test_an_own_type_is_served_to_cypher_by_its_name_and_its_inverse():
    # REQ-2371 (amended 2026-12-02): the own type is served as a listed one is: its name from the
    # row's entity's hub, its inverse name back, over the same edges.
    from provisa.entities.served import edge_build_rows

    found = derive([EMPLOYER], SOURCES, [], {})
    _, rels = edge_build_rows(
        [{"name": "company", "term_id": 1}, {"name": "person", "term_id": 2}],
        types_in_force([], found),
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
