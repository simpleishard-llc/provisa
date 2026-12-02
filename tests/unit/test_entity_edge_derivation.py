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
    REJECTED,
    REVIEW,
    RULE,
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
    parse_guess,
    parse_thresholds,
    review,
    shape_fit,
    signals_of,
    stating_rows,
)
from provisa.entities.graph import EdgeEnd, EdgeSource, EdgeType, typings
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
    return {"entity": entity, "table_id": table_id, "column_name": column, "role": role}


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


# -- what follows ---------------------------------------------------------------------------------


def test_the_one_type_connecting_the_entities_types_the_edges_by_rule():
    d = _one([EMPLOYER], [EMPLOYS])
    # The row (a person) references its employer (a company): the type's inverse name.
    assert (d.state, d.edge_type, d.row_entity, d.end_entity) == (
        RULE,
        "EMPLOYED_BY",
        "person",
        "company",
    )
    [row] = stating_rows([d])
    assert (row["relationship_id"], row["edge_type"], row["origin"]) == (
        "employer",
        "EMPLOYED_BY",
        "rule",
    )


def test_several_types_or_none_wait_in_review():
    assert _one([EMPLOYER], [EMPLOYS, ADVISES]).state == REVIEW
    none = _one([EMPLOYER], [])
    assert (none.state, none.options) == (REVIEW, ())
    assert stating_rows([none]) == []


def test_a_type_relating_an_entity_to_itself_waits_in_review_for_its_direction():
    d = _one([PARENT_REL], [PARENT])
    assert (d.state, d.options) == (REVIEW, ("PARENT_OF", "CHILD_OF"))


def test_an_identity_relationship_yields_nothing_and_a_changed_kind_rederives():
    identity = {**EMPLOYER, "relation_kind": "identity"}
    assert derive([identity], SOURCES, [EMPLOYS], {}) == []
    assert _one([EMPLOYER], [EMPLOYS]).state == RULE


def test_a_relationship_whose_end_resolves_to_no_entity_yields_nothing():
    unresolved = _rel("x", 2, "employer", 1, "address")
    assert derive([unresolved], SOURCES, [EMPLOYS], {}) == []


def test_a_decision_types_the_edges_while_its_type_still_connects_the_entities():
    accepted = {"level2_parent": Decision("level2_parent", ACCEPTED, "CHILD_OF")}
    d = _one([PARENT_REL], [PARENT], accepted)
    assert (d.state, d.edge_type) == (ACCEPTED, "CHILD_OF")
    # The type taken off the list: the relationship waits in review again.
    assert _one([PARENT_REL], [], accepted).state == REVIEW


def test_a_rejected_relationship_yields_no_edges():
    rejected = {"employer": Decision("employer", REJECTED, reason="no")}
    d = _one([EMPLOYER], [EMPLOYS], rejected)
    assert (d.state, d.edge_type, stating_rows([d])) == (REJECTED, None, [])


def test_an_undone_automatic_application_never_types_by_rule_again():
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
        Derived(_rel("typeless", 2, "x", 1, "name"), "person", "company", (), REVIEW),
    ]
    listed = review(rows, Thresholds(0.9, 0.3))
    assert [r["relationship_id"] for r in listed["items"]] == ["high", "mid", "failed", "typeless"]
    assert listed["items"][2]["guess_error"] == "no key"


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
    rejected = Derived(PARENT_REL, "lei", "lei", ("PARENT_OF", "CHILD_OF"), REJECTED)
    listed = review([auto, rejected], Thresholds())
    assert [r["relationship_id"] for r in listed["applied"]] == ["employer"]
    assert [r["relationship_id"] for r in listed["rejected"]] == ["level2_parent"]
    assert listed["items"] == []


# -- the model's guess ---------------------------------------------------------------------------


def _ask(options=("EMPLOYED_BY", "ADVISED_BY")) -> GuessAsk:
    return GuessAsk(
        "employer (t2.employer -> t1.name)", "person", "company", options, (EMPLOYS, ADVISES)
    )


def test_the_prompt_names_the_relationship_its_entities_and_the_options():
    prompt = guess_prompt(_ask())
    assert "employer (t2.employer -> t1.name)" in prompt
    assert "EMPLOYED_BY, ADVISED_BY" in prompt
    assert "Name the type to add" in guess_prompt(_ask(()))


def test_where_no_type_fits_the_model_is_asked_for_a_cypher_name_and_its_inverse():
    # REQ-2371 (amended 2026-12-02): the model proposes the new type's name and inverse, upper
    # snake case verb phrases read from the first entity to the second.
    prompt = guess_prompt(_ask(()))
    assert "upper snake case" in prompt and '"inverse"' in prompt
    assert "PARENT_OF" in prompt and "CHILD_OF" in prompt


def test_a_proposed_new_type_carries_its_name_and_inverse():
    g = parse_guess('{"type": "EMPLOYED_BY", "inverse": "EMPLOYS", "confidence": 0.8}', _ask(()))
    assert (g.choice, g.inverse, g.confidence) == ("EMPLOYED_BY", "EMPLOYS", 0.8)
    # A choice among the options is a listed type: it names no inverse of its own.
    assert parse_guess('{"type": "EMPLOYED_BY", "confidence": 0.7}', _ask()).inverse is None
    assert parse_guess('{"type": null, "confidence": 0.2}', _ask(())).inverse is None
    for bad in (
        '{"type": "EMPLOYED_BY", "confidence": 0.8}',  # no inverse
        '{"type": "employed_by", "inverse": "EMPLOYS", "confidence": 0.8}',
        '{"type": "EMPLOYED_BY", "inverse": "employs", "confidence": 0.8}',
        '{"type": "EMPLOYED_BY", "inverse": "EMPLOYED_BY", "confidence": 0.8}',
    ):
        with pytest.raises(ValueError):
            parse_guess(bad, _ask(()))


def test_the_review_shows_a_proposed_types_inverse():
    d = Derived(
        PARENT_REL,
        "lei",
        "region",
        (),
        REVIEW,
        decision=Decision(
            "level2_parent", "proposed", guess="LOCATED_IN", guess_inverse="LOCATION_OF"
        ),
    )
    [item] = review([d], Thresholds())["items"]
    assert (item["guess"], item["guess_inverse"]) == ("LOCATED_IN", "LOCATION_OF")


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
