# Copyright (c) 2026 Kenneth Stott
# Canary: 3c6622c5-983c-4617-b06f-8016b89ca51c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher write of a relationship a foreign key gives (REQ-665, amended 2026-12-29): what could
update the model does, otherwise it goes into the session, and the answer says why."""

# Requirements: REQ-665, REQ-2176

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import Any

import pytest

from provisa.compiler.write_admission import (
    ViewTakesNoWrite,
    WriteNotAdmitted,
    WriteNotSupported,
)
from provisa.core.statement_warnings import collecting
from provisa.cypher import key_relationships as kr
from provisa.cypher.counters import counting
from provisa.cypher.parser import CypherParseError
from provisa.cypher.write_translator import CypherWriteParseError
from provisa.ephemeral import seam, store
from provisa.ephemeral.then import Answered
from provisa.gql.label_map import ColumnFacts, RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_MODEL = {
    "Person": ({"id": "integer", "name": "text"}, "(1, 'ann'), (2, 'bo')"),
    "Pet": (
        {"id": "integer", "name": "text", "owner_id": "integer"},
        "(1, 'rex', 1), (2, 'tom', NULL)",
    ),
    "Site": ({"region": "text", "code": "integer", "name": "text"}, "('eu', 1, 's1')"),
    "Visit": (
        {"id": "integer", "region": "text", "code": "integer"},
        "(1, NULL, NULL), (2, 'eu', NULL), (3, 'us', NULL)",
    ),
    "Collar": ({"id": "integer", "owner_id": "integer"}, "(1, 1)"),
    # No key relates it to any other.
    "Crate": ({"id": "integer", "name": "text"}, "(1, 'c1'), (2, 'c2')"),
}


def _key(rel_type: str, source: str, target: str, on: str, to: str, **given) -> Any:
    return RelationshipMapping(
        rel_type, source, target, on, to, rel_type.lower(), registered=True, **given
    )


class Run:
    """What one statement did: its answer, its counters and what it said."""

    def __init__(self, s: Session, statement: str, **params: Any) -> None:
        with collecting() as said, counting() as counted:
            self.made = asyncio.run(
                seam.write(statement, params, s.model, s.session, s.state, s.read, s.write)
            )
            if self.made is None:
                asyncio.run(s.write(statement, params))
        self.whole = self.made is None
        self.said = [(w.params["type"], w.params["reason"]) for w in said]
        self.counted = counted

    @property
    def rows(self) -> list[dict[str, Any]]:
        assert isinstance(self.made, Answered)
        return self.made.rows


@pytest.fixture
def s(monkeypatch) -> Session:
    s = Session(
        monkeypatch,
        _MODEL,
        relationships=[
            _key("OWNED_BY", "Pet", "Person", "owner_id", "id"),
            _key("OWNS", "Person", "Pet", "id", "owner_id", many=True),
            _key("AT", "Visit", "Site", "region,code", "region,code"),
            _key("WORN_BY", "Collar", "Person", "owner_id", "id"),
        ],
    )
    s.guarded = True
    site = s.model.nodes["Site"]
    site.pk_columns, site.id_column = ["region", "code"], "region"
    site.column_facts = ColumnFacts(frozenset({"region", "code"}), frozenset())
    return s


def _facts(s: Session, label: str, *, not_null=("id",), masked=()) -> None:
    s.model.nodes[label].column_facts = ColumnFacts(frozenset(not_null), frozenset(masked))


def _owner(s: Session, pet: int) -> Any:
    return s.duck.execute(f"SELECT owner_id FROM s.pet WHERE id = {pet}").fetchall()[0][0]


def _owners(s: Session, pet: int) -> list[str]:
    read = f"MATCH (:Pet {{id: {pet}}})-[:OWNED_BY]->(p:Person) RETURN p.name AS n"
    return sorted(r["n"] for r in s.run(read))


def _ends(pet: int, person: int) -> str:
    return f"MATCH (a:Pet {{id: {pet}}}), (b:Person {{id: {person}}}) "


_VERBS = pytest.mark.parametrize("verb", ["CREATE", "MERGE"])


# --- the key is set in the row that holds it -----------------------------------------------------


@_VERBS
@pytest.mark.parametrize(
    "made", ["(a)-[:OWNED_BY]->(b)", "(b)<-[:OWNED_BY]-(a)", "(b)-[:OWNS]->(a)"]
)
def test_an_empty_key_is_set_whichever_end_holds_it(s, verb, made):
    done = Run(s, f"{_ends(2, 2)}{verb} {made}")
    assert _owner(s, 2) == 2
    assert done.counted.relationships_created == 1
    assert done.said == []
    assert store.graph(s.session).empty
    [sent] = s.sent
    # One governed UPDATE, whose own condition is that the key is still empty.
    assert sent.startswith("UPDATE") and '"owner_id" IS NULL' in sent
    assert _owners(s, 2) == ["bo"]


@_VERBS
@pytest.mark.parametrize(("visit", "set_"), [(1, ["region", "code"]), (2, ["code"])])
def test_a_composite_key_is_set_in_each_empty_column(s, verb, visit, set_):
    done = Run(
        s,
        f"MATCH (v:Visit {{id: {visit}}}), (t:Site {{region: 'eu', code: 1}}) {verb} (v)-[:AT]->(t)",
    )
    assert s.duck.execute(f"SELECT region, code FROM s.visit WHERE id = {visit}").fetchall() == [
        ("eu", 1)
    ]
    assert done.counted.relationships_created == 1
    [sent] = s.sent
    written = sent.split(" WHERE ")[0]
    assert [c for c in ("region", "code") if f'"{c}"' in written] == set_


@pytest.mark.parametrize(
    "read",
    [
        "MATCH (v:Visit)-[:AT]->(t:Site) RETURN v.id AS v, t.name AS t",
        "MATCH (t:Site)<-[:AT]-(v:Visit) RETURN v.id AS v, t.name AS t",
        "MATCH (v:Visit)-[r]->(t:Site) RETURN v.id AS v, t.name AS t",
        "MATCH (v:Visit)-[:AT]->(t) RETURN v.id AS v, t.name AS t",
        "MATCH (v:Visit)-[:AT]->(t:Site) WITH v, t RETURN v.id AS v, t.name AS t",
        "MATCH p = shortestPath((v:Visit {id: 2})-[:AT]->(t:Site)) RETURN v.id AS v, t.name AS t",
    ],
)
def test_a_composite_keys_relationship_is_read_by_every_column_of_it(s, read):
    # Visit 3 is of a site 1 of another region: one column of the key is not the key.
    s.duck.execute("UPDATE s.visit SET code = 1 WHERE id IN (2, 3)")
    assert s.run(read) == [{"v": 2, "t": "s1"}]


def test_a_delete_empties_each_column_of_a_composite_key(s):
    s.duck.execute("UPDATE s.visit SET code = 1 WHERE id = 2")
    done = Run(s, "MATCH (:Visit)-[r:AT]->(:Site) DELETE r")
    assert s.duck.execute("SELECT region, code FROM s.visit WHERE id = 2").fetchall() == [
        (None, None)
    ]
    assert done.counted.relationships_deleted == 1


def test_a_composite_key_partly_another_rows_is_the_sessions(s):
    done = Run(s, "MATCH (v:Visit {id: 3}), (t:Site {region: 'eu', code: 1}) CREATE (v)-[:AT]->(t)")
    assert s.sent == []
    assert done.said == [("AT", kr.HELD)]


# --- it points there already, or elsewhere -------------------------------------------------------


@_VERBS
def test_a_row_that_points_there_already_is_left_and_nothing_is_sent(s, verb):
    done = Run(s, f"{_ends(1, 1)}{verb} (a)-[:OWNED_BY]->(b)")
    assert s.sent == []
    assert done.said == []
    assert done.counted.relationships_created == 0
    assert store.graph(s.session).empty


@_VERBS
def test_a_row_that_points_elsewhere_keeps_it_and_the_session_has_the_other(s, verb):
    done = Run(s, f"{_ends(1, 2)}{verb} (a)-[:OWNED_BY]->(b)")
    assert s.sent == []
    assert _owner(s, 1) == 1
    assert done.said == [("OWNED_BY", kr.HELD)]
    assert done.counted.relationships_created == 1
    assert _owners(s, 1) == ["ann", "bo"]


def test_a_merge_of_one_the_session_has_matches_it(s):
    Run(s, f"{_ends(1, 2)}MERGE (a)-[:OWNED_BY]->(b)")
    again = Run(s, f"{_ends(1, 2)}MERGE (a)-[:OWNED_BY]->(b)")
    assert again.counted.relationships_created == 0
    assert again.said == []
    assert _owners(s, 1) == ["ann", "bo"]


def test_the_sessions_is_read_beside_the_models_every_way(s):
    Run(s, f"{_ends(1, 2)}CREATE (a)-[:OWNED_BY {{since: 4}}]->(b)")
    read = "MATCH (a:Pet)-[r]->(b:Person) RETURN b.name AS b, type(r) AS t"
    assert sorted(tuple(r.values()) for r in s.run(read)) == [
        ("ann", "OWNED_BY"),
        ("bo", "OWNED_BY"),
    ]
    assert len(s.run("MATCH (b:Person)<-[:OWNED_BY]-(a:Pet) RETURN b.name AS b")) == 2
    assert s.run("MATCH (:Pet)-[r:OWNED_BY]->(:Person) RETURN count(r) AS n") == [{"n": 2}]
    since = "MATCH (:Pet)-[r:OWNED_BY {since: 4}]->(b:Person) RETURN b.name AS b"
    assert s.run(since) == [{"b": "bo"}]
    # The row still holds the key it held.
    assert s.run("MATCH (a:Pet {id: 1}) RETURN a.owner_id AS o") == [{"o": 1}]


def test_one_with_properties_is_the_sessions_and_reads_nothing_of_the_key(s):
    done = Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY {{since: 4}}]->(b)")
    assert s.sent == []
    assert _owner(s, 2) is None
    assert done.said == [("OWNED_BY", kr.HAS_PROPERTIES)]


@pytest.mark.parametrize(
    "write",
    [
        "MERGE (a)-[r:OWNED_BY]->(b) ON CREATE SET r.since = 4",
        "MERGE (a)-[r:OWNED_BY]->(b) SET r.since = 4",
        "CREATE (a)-[r:OWNED_BY]->(b) SET r.since = 4",
        "CREATE (a)-[r:OWNED_BY]->(b) SET r += {since: 4}",
        "CREATE (a)-[r:OWNED_BY]->(b) WITH r AS q SET q.since = 4",
        "CREATE (a)-[r:OWNED_BY]->(b) WITH * SET r.since = 4 RETURN r.since AS n",
    ],
)
def test_one_given_a_property_after_it_is_made_is_the_sessions_too(s, write):
    done = Run(s, f"{_ends(2, 2)}{write}")
    assert s.sent == []
    assert _owner(s, 2) is None
    assert done.said == [("OWNED_BY", kr.HAS_PROPERTIES)]
    assert s.run("MATCH (:Pet {id: 2})-[r:OWNED_BY]->() RETURN r.since AS n") == [{"n": 4}]


def test_a_column_set_after_it_is_made_is_read_with_it(s):
    done = Run(
        s,
        f"{_ends(2, 2)}CREATE (a)-[r:OWNED_BY]->(b) SET a.name = 'max' "
        "RETURN a.name AS a, type(r) AS t, b.name AS b",
    )
    assert done.rows == [{"a": "max", "t": "OWNED_BY", "b": "bo"}]
    assert _owner(s, 2) == 2


def test_a_property_of_another_variable_leaves_it_the_models(s):
    Run(s, f"{_ends(2, 2)}CREATE (a)-[r:OWNED_BY]->(b) SET a.name = 'max'")
    assert s.duck.execute("SELECT name, owner_id FROM s.pet WHERE id = 2").fetchall() == [
        ("max", 2)
    ]


@pytest.mark.parametrize("write", ["ON MATCH SET r.since = 4", "SET r.since = 4"])
def test_a_property_of_one_the_model_has_is_refused_before_a_write(s, write):
    # Pet 1 is of Person 1; the same statement makes Pet 2's.
    with pytest.raises(CypherParseError, match="r is a OWNED_BY relationship of the model"):
        Run(s, f"MATCH (a:Pet), (b:Person {{id: 1}}) MERGE (a)-[r:OWNED_BY]->(b) {write}")
    assert s.sent == []
    assert _owner(s, 2) is None
    assert store.graph(s.session).empty


def test_a_key_naming_no_one_row_is_the_sessions(s):
    s.model.nodes["Person"].pk_columns = ["name"]
    done = Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    assert s.sent == []
    assert done.said == [("OWNED_BY", kr.NO_ONE_ROW)]


# --- what the role and the source take, and what an answer may tell ------------------------------


def _refuse(exc: Exception):
    def admit(sql: str) -> None:
        raise exc

    return admit


@_VERBS
@pytest.mark.parametrize(
    ("exc", "why"),
    [
        (WriteNotAdmitted("role r may not update pet: owner_id = 7 is secret"), kr.NOT_THE_ROLES),
        (WriteNotSupported("pet", "update"), kr.NOT_THE_SOURCES),
        (ViewTakesNoWrite("UPDATE into 'pet' is not allowed: a view"), kr.NOT_THE_SOURCES),
    ],
)
def test_a_write_the_model_does_not_take_is_the_sessions(s, verb, exc, why):
    s.admit = _refuse(exc)
    done = Run(s, f"{_ends(2, 2)}{verb} (a)-[:OWNED_BY]->(b)")
    assert s.sent == []
    assert _owner(s, 2) is None
    assert done.said == [("OWNED_BY", why)]
    assert _owners(s, 2) == ["bo"]


def test_an_error_of_the_statement_itself_is_still_one(s):
    s.admit = _refuse(RuntimeError("the source failed"))
    with pytest.raises(RuntimeError, match="the source failed"):
        Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    assert store.graph(s.session).empty


def _hide_owner(s: Session) -> None:
    pet = s.model.nodes["Pet"]
    s.model.nodes["Pet"] = replace(
        pet,
        properties={k: v for k, v in pet.properties.items() if k != "owner_id"},
        physical_properties={k: v for k, v in pet.physical_properties.items() if k != "owner_id"},
        property_types=tuple(t for t in pet.property_types if t[0] != "owner_id"),
    )


@pytest.mark.parametrize("how", ["hidden", "masked key", "masked referenced"])
def test_a_key_the_role_does_not_read_tells_nothing_of_where_it_points(s, how):
    if how == "hidden":
        _hide_owner(s)
    elif how == "masked key":
        _facts(s, "Pet", masked=("owner_id",))
    else:
        _facts(s, "Person", masked=("id",))
    # Points there, elsewhere, and nowhere: one answer, one count, and nothing is sent.
    for pet, person in ((1, 1), (1, 2), (2, 2)):
        done = Run(s, f"{_ends(pet, person)}CREATE (a)-[:OWNED_BY]->(b)")
        assert done.said == [("OWNED_BY", kr.NOT_THE_ROLES)]
        assert done.counted.relationships_created == 1
    assert s.sent == []
    assert (_owner(s, 1), _owner(s, 2)) == (1, None)


def _shown(s: Session, pet: int) -> list[str]:
    read = f"MATCH (:Pet {{id: {pet}}})-[:OWNED_BY]->(b:Person) RETURN b.name AS n"
    return sorted(r["n"] for r in s.run(read))


def test_a_role_the_key_is_hidden_from_reads_the_same_relationships_once_it_keeps_one(s):
    _hide_owner(s)
    before = _shown(s, 1)
    Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    assert (before, _shown(s, 1), _shown(s, 2)) == (["ann"], ["ann"], ["bo"])
    # Its rows are each read once, with an owner or none, and none gives the key.
    pets = s.run("MATCH (a:Pet) RETURN a ORDER BY a.id")
    assert [p["a"]["properties"]["id"] for p in pets] == [1, 2]
    assert all("owner_id" not in p["a"]["properties"] for p in pets)
    # The key itself is read in the one condition that joins its registered relationship.
    sql = s.sql("MATCH (a:Pet)-[:OWNED_BY]->(b:Person) RETURN b.name AS n")
    assert len(re.findall(r'"_m"\."owner_id"', sql)) == 1, sql
    assert 'ON "_m"."owner_id" = "_k"."id"' in sql


@pytest.mark.parametrize("how", ["hidden", "masked key", "masked referenced"])
def test_a_merge_tells_no_more_of_where_it_points_than_a_match(s, how):
    # A role follows a registered relationship whose key it reads masked (REQ-603): a MERGE
    # matches what that role's MATCH shows, and says nothing else.
    if how == "hidden":
        _hide_owner(s)
    elif how == "masked key":
        _facts(s, "Pet", masked=("owner_id",))
    else:
        _facts(s, "Person", masked=("id",))
    for pet, person in ((1, 1), (1, 2), (2, 2)):
        shown = len(
            s.run(
                f"MATCH (:Pet {{id: {pet}}})-[r:OWNED_BY]->(:Person {{id: {person}}}) "
                "RETURN type(r) AS t"
            )
        )
        done = Run(s, f"{_ends(pet, person)}MERGE (a)-[:OWNED_BY]->(b)")
        assert done.counted.relationships_created == 1 - shown
        assert done.said == ([] if shown else [("OWNED_BY", kr.NOT_THE_ROLES)])
    assert s.sent == []


# --- two writers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("other", "said"), [(1, [("OWNED_BY", kr.HELD)]), (2, [])])
def test_a_key_another_writer_set_since_it_was_read_is_not_overwritten(s, other, said):
    s.admit = lambda sql: s.duck.execute(f"UPDATE s.pet SET owner_id = {other} WHERE id = 2")
    done = Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    assert _owner(s, 2) == other
    assert done.said == said
    assert done.counted.relationships_created == len(said)


# --- a row the CREATE makes ----------------------------------------------------------------------


def test_a_row_made_with_its_relationship_is_written_with_the_key(s):
    done = Run(s, "MATCH (b:Person {id: 2}) CREATE (a:Pet {id: 7, name: 'new'})-[:OWNED_BY]->(b)")
    [sent] = s.sent
    assert sent.startswith("INSERT") and '"owner_id"' in sent
    assert _owner(s, 7) == 2
    assert (done.counted.nodes_created, done.counted.relationships_created) == (1, 1)
    assert done.said == []


def test_both_rows_made_the_one_the_key_names_is_first(s):
    done = Run(s, "CREATE (a:Pet {id: 7, name: 'new'})-[:OWNED_BY]->(b:Person {id: 9, name: 'di'})")
    assert ["person" in q for q in s.sent] == [True, False]
    assert _owner(s, 7) == 9
    assert (done.counted.nodes_created, done.counted.relationships_created) == (2, 1)


def test_a_row_made_where_the_matched_one_holds_the_key(s):
    done = Run(
        s, "MATCH (a:Pet {id: 2}) CREATE (b:Person {id: 9, name: 'di'}), (a)-[:OWNED_BY]->(b)"
    )
    assert _owner(s, 2) == 9
    assert (done.counted.nodes_created, done.counted.relationships_created) == (1, 1)


def test_a_row_made_with_two_owners_holds_the_first(s):
    done = Run(
        s,
        "MATCH (b:Person {id: 1}), (c:Person {id: 2}) "
        "CREATE (a:Pet {id: 7}), (a)-[:OWNED_BY]->(b), (a)-[:OWNED_BY]->(c)",
    )
    assert _owner(s, 7) == 1
    assert done.said == [("OWNED_BY", kr.HELD)]
    assert _owners(s, 7) == ["ann", "bo"]


def test_two_rows_no_key_relates_to_the_one_made_are_not_read_together(s):
    with pytest.raises(PermissionError, match="Invalid JOIN"):
        Run(
            s,
            "MATCH (b:Person {id: 1}), (c:Person {id: 2}) "
            "CREATE (a:Pet {id: 7}), (a)-[:OWNED_BY]->(b), (a)-[:LIKES]->(c)",
        )
    assert s.sent == []


def test_a_row_made_whose_key_the_role_may_not_write_is_made_without_it(s):
    def admit(sql: str) -> None:
        if "owner_id" in sql:
            raise WriteNotAdmitted("no")

    s.admit = admit
    done = Run(s, "CREATE (a:Pet {id: 7, name: 'new'})-[:OWNED_BY]->(b:Person {id: 9})")
    assert _owner(s, 7) is None
    assert done.said == [("OWNED_BY", kr.NOT_THE_ROLES)]
    assert s.run("MATCH (:Pet {id: 7})-[:OWNED_BY]->(p:Person) RETURN p.id AS i") == [{"i": 9}]


def test_a_new_row_named_by_a_key_it_does_not_state_is_refused_before_a_write(s):
    with pytest.raises(CypherParseError, match="names a Person by its id"):
        Run(s, "CREATE (a:Pet {id: 7})-[:OWNED_BY]->(b:Person {name: 'di'})")
    assert s.sent == []


# --- read in the same statement ------------------------------------------------------------------


@_VERBS
@pytest.mark.parametrize(("pet", "person"), [(2, 2), (1, 1), (1, 2)])
def test_it_is_returned_by_its_own_statement(s, verb, pet, person):
    done = Run(
        s,
        f"{_ends(pet, person)}{verb} (a)-[r:OWNED_BY]->(b) "
        "RETURN a.id AS a, type(r) AS t, b.id AS b",
    )
    assert done.rows == [{"a": pet, "t": "OWNED_BY", "b": person}]


@_VERBS
@pytest.mark.parametrize("person", [1, 2])
@pytest.mark.parametrize("rest", ["RETURN a.name AS a, b.name AS b", "WITH b, a RETURN a, b"])
def test_both_ends_are_returned_where_it_has_no_name(s, verb, person, rest):
    done = Run(s, f"{_ends(1, person)}{verb} (a)-[:OWNED_BY]->(b) {rest}")
    names = [
        [v if isinstance(v, str) else v["properties"]["name"] for v in r.values()]
        for r in done.rows
    ]
    assert names == [["rex", ["ann", "bo"][person - 1]]]


def test_two_tables_no_foreign_key_relates_are_still_not_read_together(s):
    # REQ-603: whatever the type, matching both is a join nothing registered approves.
    for rel_type in ("LIKES", "AT"):
        with pytest.raises(PermissionError, match="Invalid JOIN: pet and site"):
            Run(s, f"MATCH (a:Pet {{id: 1}}), (t:Site) CREATE (a)-[:{rel_type}]->(t)")
    # Nor is a third table read beside the two a key relates.
    with pytest.raises(PermissionError, match="Invalid JOIN"):
        Run(s, f"{_ends(2, 2)}MATCH (t:Site) CREATE (a)-[:OWNED_BY]->(b)")
    assert s.sent == []
    assert store.graph(s.session).empty


def test_a_where_and_a_value_of_either_end_are_read_with_that_end(s):
    done = Run(
        s,
        "MATCH (a:Pet), (b:Person) WHERE a.name = $pet AND b.name = 'bo' "
        "CREATE (a)-[r:OWNED_BY {of: a.name, to: b.name, n: $n}]->(b) "
        "RETURN r.of AS o, r.to AS t, r.n AS n",
        pet="tom",
        n=4,
    )
    assert done.rows == [{"o": "tom", "t": "bo", "n": 4}]


@_VERBS
def test_the_models_and_the_sessions_of_one_statement_are_both_returned(s, verb):
    # Pet 1 has another owner, Pet 2 none: one is kept in the session, the other is the key.
    done = Run(
        s,
        f"MATCH (a:Pet), (b:Person {{id: 2}}) {verb} (a)-[r:OWNED_BY]->(b) "
        "RETURN a.id AS a, type(r) AS t, b.id AS b",
    )
    assert sorted(tuple(r.values()) for r in done.rows) == [(1, "OWNED_BY", 2), (2, "OWNED_BY", 2)]
    assert (_owner(s, 1), _owner(s, 2)) == (1, 2)
    assert done.said == [("OWNED_BY", kr.HELD)]


def test_a_models_beside_the_sessions_between_the_same_rows_is_found_once(s):
    Run(s, f"{_ends(1, 1)}CREATE (a)-[:OWNED_BY {{since: 4}}]->(b)")
    done = Run(s, f"{_ends(1, 1)}CREATE (a)-[r:OWNED_BY]->(b) RETURN r.since AS n")
    assert done.rows == [{"n": None}]


def test_merges_of_its_ends_and_it(s):
    for created in ((1, 1), (0, 0)):
        done = Run(
            s,
            "MERGE (b:Person {id: 9}) ON CREATE SET b.name = 'di' "
            "MERGE (a:Pet {id: 2}) MERGE (a)-[:OWNED_BY]->(b)",
        )
        assert (done.counted.nodes_created, done.counted.relationships_created) == created
        assert done.said == []
    assert _owner(s, 2) == 9


@pytest.mark.parametrize("path", ["(a)-[r:OWNED_BY]->(b)", "(b)-[r:OWNS]->(a)"])
def test_merges_of_two_rows_and_it_are_read_after(s, path):
    done = Run(
        s,
        f"MERGE (a:Pet {{id: 2}}) MERGE (b:Person {{id: 2}}) MERGE {path} RETURN a.id AS a, b.id AS b",
    )
    assert (_owner(s, 2), done.made.rows, done.said) == (2, [{"a": 2, "b": 2}], [])


@pytest.mark.parametrize(
    "made", ["-[r:OWNED_BY {since: $n}]->(b)", "-[r:OWNED_BY]->(b) ON CREATE SET r.since = $n"]
)
def test_one_with_a_property_after_merges_of_two_rows_is_the_sessions(s, made):
    done = Run(
        s,
        f"MERGE (a:Pet {{id: $a}}) MERGE (b:Person {{id: 2}}) MERGE (a){made} RETURN r.since AS n",
        a=2,
        n=4,
    )
    assert (_owner(s, 2), done.made.rows) == (None, [{"n": 4}])
    assert done.said == [("OWNED_BY", kr.HAS_PROPERTIES)]


def test_merges_of_two_rows_and_a_type_no_key_gives_are_judged_as_a_join(s):
    with pytest.raises(PermissionError, match="Invalid JOIN"):
        Run(s, "MERGE (a:Pet {id: 1}) MERGE (b:Person {id: 2}) MERGE (a)-[:LIKES]->(b)")


def test_a_merge_named_by_a_value_of_another_rows_is_judged_as_the_join_it_is(s):
    with pytest.raises(PermissionError, match="Invalid JOIN"):
        Run(s, "MATCH (b:Person {id: 1}) MERGE (a:Pet {id: b.id}) MERGE (a)-[:OWNED_BY]->(b)")
    assert s.sent == []


# --- DELETE --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["(a:Pet {id: 1})-[r:OWNED_BY]->(b:Person)", "(b:Person)-[r:OWNS]->(a:Pet {id: 1})"]
)
def test_a_delete_empties_the_key(s, path):
    done = Run(s, f"MATCH {path} DELETE r")
    assert _owner(s, 1) is None
    assert done.counted.relationships_deleted == 1
    [sent] = s.sent
    # Only where the row still points to the end the relationship was read to.
    assert '"owner_id" = 1' in sent.split(" WHERE ")[1]


def test_a_delete_of_a_key_that_may_not_be_empty_is_refused_by_name(s):
    _facts(s, "Pet", not_null=("id", "owner_id"))
    with pytest.raises(CypherWriteParseError, match="OWNED_BY relationship is the owner_id"):
        Run(s, "MATCH (:Pet)-[r:OWNED_BY]->(:Person) DELETE r")
    assert s.sent == []


def test_a_delete_of_a_key_the_role_reads_masked_is_refused(s):
    _facts(s, "Pet", masked=("owner_id",))
    with pytest.raises(CypherWriteParseError, match="is not deleted"):
        Run(s, "MATCH (:Pet)-[r:OWNED_BY]->(:Person) DELETE r")
    assert s.sent == []


def test_a_delete_of_the_sessions_and_the_models_together(s):
    Run(s, f"{_ends(1, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    done = Run(s, "MATCH (:Pet {id: 1})-[r:OWNED_BY]->(:Person) DELETE r")
    assert _owner(s, 1) is None
    assert _owners(s, 1) == []
    assert done.counted.relationships_deleted == 2


def test_a_delete_of_both_is_refused_before_either_is_written(s):
    Run(s, f"{_ends(1, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    _facts(s, "Pet", not_null=("id", "owner_id"))
    with pytest.raises(CypherParseError, match="may not be empty"):
        Run(s, "MATCH (:Pet {id: 1})-[r:OWNED_BY]->(:Person) DELETE r")
    assert _owners(s, 1) == ["ann", "bo"]


# --- what stays as it is -------------------------------------------------------------------------


def test_with_no_session_to_keep_it_in_it_is_refused_by_name(s):
    with pytest.raises(CypherWriteParseError, match="derived from a foreign key"):
        asyncio.run(s.write(f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)", {}))
    assert s.sent == []


def test_one_on_a_constant_is_refused_as_it_was(s):
    rel = s.model.relationships["owned_by"]
    s.model.relationships["owned_by"] = made = replace(rel, source_constant=1)
    s.model.aliases["OWNED_BY"] = [made]
    with pytest.raises((CypherParseError, CypherWriteParseError), match="derived from a foreign"):
        Run(s, f"{_ends(2, 2)}CREATE (a)-[:OWNED_BY]->(b)")
    assert s.sent == []


# --- judged whole before the first write -----------------------------------------------------------


def _source(s: Session) -> dict[str, list[Any]]:
    return {
        label: sorted(s.duck.execute(f"SELECT * FROM s.{label.lower()}").fetchall(), key=repr)
        for label in _MODEL
    }


def _refused_whole(s: Session, statement: str, match: str = "Invalid JOIN", **params: Any) -> None:
    """``statement`` is refused with no row written and nothing sent."""
    before = _source(s)
    refusals = (PermissionError, CypherParseError, CypherWriteParseError)
    with pytest.raises(refusals, match=match):
        Run(s, statement, **params)
    assert s.sent == []
    assert _source(s) == before


_BULK = "UNWIND [{p: 2, o: 2}, {p: 20, o: 1}] AS x "


@pytest.mark.parametrize(
    "statement",
    [
        # A later clause joins two tables no key relates.
        "MATCH (b:Crate {id: 1}) MERGE (a:Pet {id: 21}) MERGE (a)-[:LIKES]->(b)",
        "MERGE (a:Pet {id: 21}) MERGE (b:Crate {id: 9}) MERGE (a)-[:LIKES]->(b)",
        _BULK + "MERGE (a:Pet {id: x.p}) MERGE (b:Crate {id: x.o}) MERGE (a)-[:LIKES]->(b)",
        "MERGE (a:Pet {id: 21}) MERGE (b:Person {id: 2}) MERGE (c:Crate {id: 2}) "
        "MERGE (a)-[:OWNED_BY]->(c) MERGE (a)-[:OWNED_BY]->(b)",
        # So does what it returns.
        "MATCH (p:Pet {id: 2}) MERGE (c:Crate {id: 60}) RETURN p.name AS p, c.id AS c",
        "MATCH (a:Pet {id: 2}), (b:Collar {id: 1}) "
        "CREATE (a)-[:OWNED_BY]->(:Person {id: 50})<-[:WORN_BY]-(b) RETURN a.name AS a, b.id AS b",
        "MATCH (a:Collar {id: 1}), (b:Pet {id: 2}) "
        "CREATE (a)<-[:HAS]-(:Person {id: 51})<-[:OWNED_BY]-(b) RETURN a.id AS a, b.id AS b",
        # Beside something of the session's own, which no read before the write knows.
        "MATCH (p:Pet {id: 2}), (o:Person {id: 2}) CREATE (c:Crate {id: 90}), (n:Note {k: 1}), "
        "(p)-[:OWNED_BY]->(o) RETURN p.name AS p, c.id AS c, n.k AS n",
        # A DELETE of the relationship two rows were read by.
        "MATCH (p:Pet {id: 1})-[r:OWNED_BY]->(o:Person) MERGE (c:Crate {id: 61}) DELETE r "
        "RETURN p.name AS p, c.id AS c",
    ],
)
def test_a_join_a_later_clause_makes_is_refused_before_a_write(s, statement):
    _refused_whole(s, statement)


@pytest.mark.parametrize(
    "ends",
    [
        "MATCH (o:Person {id: 2}) CREATE (p:Pet {id: 24})-[:OWNED_BY]->(o)",
        "MATCH (p:Pet {id: 2}), (o:Person {id: 2}) CREATE (p)-[:OWNED_BY]->(o)",
    ],
)
def test_a_set_between_it_and_what_is_returned_writes_all_or_nothing(s, ends):
    _refused_whole(s, f"{ends} SET p.name = 'n' RETURN p.name AS p, o.name AS o")


@pytest.mark.parametrize("set_", ["a.id = 23", "a += {id: 23}", "a = {id: 23}"])
def test_a_merge_whose_set_changes_what_it_is_found_by_is_refused_before_a_write(s, set_):
    _refused_whole(
        s,
        f"MERGE (a:Pet {{id: 22}}) ON CREATE SET {set_} MERGE (b:Person {{id: 1}}) "
        "MERGE (a)-[:OWNED_BY]->(b)",
        "changed",
    )


@pytest.mark.parametrize(
    ("pet", "set_"), [(1, "ON CREATE SET a.id = 23"), (22, "ON MATCH SET a.id = 23")]
)
def test_a_set_no_row_of_a_merge_takes_refuses_nothing(s, pet, set_):
    done = Run(
        s,
        f"MERGE (a:Pet {{id: {pet}}}) {set_} MERGE (b:Person {{id: 1}}) MERGE (a)-[:OWNED_BY]->(b)",
    )
    assert (_owner(s, pet), done.said) == (1, [])


def test_a_merge_that_finds_no_row_and_states_no_key_is_refused_before_a_write(s):
    _refused_whole(
        s,
        "MERGE (a:Pet {id: 21}) MERGE (b:Person {name: 'zed'}) MERGE (a)-[:OWNED_BY]->(b)",
        "names its id",
    )
    done = Run(s, "MERGE (a:Pet {id: 21}) MERGE (b:Person {name: 'bo'}) MERGE (a)-[:OWNED_BY]->(b)")
    assert (_owner(s, 21), done.said) == (2, [])


def test_a_null_a_later_merge_is_given_is_refused_before_a_write(s):
    _refused_whole(
        s,
        "UNWIND [{p: 20, o: 1}, {p: 21, o: null}] AS x MERGE (a:Pet {id: x.p}) "
        "MERGE (b:Person {id: x.o}) MERGE (a)-[:OWNED_BY]->(b)",
        "null value",
    )


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE (:Person {id: 50})<-[:OWNED_BY]-(:Pet {id: 60})",
        "MERGE (b:Person {id: 50}) MERGE (a:Pet {id: 60}) MERGE (a)-[:OWNED_BY]->(b)",
    ],
)
def test_a_second_row_the_role_may_not_write_is_refused_before_the_first(s, statement):
    def admit(sql: str) -> None:
        if sql.startswith("INSERT") and '"pet"' in sql:
            raise WriteNotAdmitted("no write right")

    s.admit = admit
    _refused_whole(s, statement, "no write right")


def test_a_row_the_role_may_not_make_is_refused_as_that_though_it_states_no_key(s):
    def admit(sql: str) -> None:
        raise WriteNotAdmitted("no write right")

    s.admit = admit
    statement = "MATCH (o:Person {id: 2}) CREATE (:Pet {name: 'z'})-[:OWNED_BY]->(o)"
    _refused_whole(s, statement, "no write right")


def test_a_new_row_kept_in_the_session_states_its_key_before_a_write(s):
    def admit(sql: str) -> None:
        if "owner_id" in sql:
            raise WriteNotAdmitted("no")

    s.admit = admit
    _refused_whole(s, "MATCH (o:Person {id: 2}) CREATE (:Pet {name: 'z'})-[:OWNED_BY]->(o)", "id")
    _refused_whole(s, "CREATE (:Pet {name: 'z'})-[:OWNED_BY]->(:Person {id: 50})", "id")


@pytest.mark.parametrize(
    "merges",
    [
        "MERGE (a:Pet {id: x.p}) MERGE (b:Person {id: x.o})",
        "MERGE (b:Person {id: x.o}) MERGE (a:Pet {id: x.p})",
    ],
)
@pytest.mark.parametrize("rows", ["[{p: 2, o: 2}, {p: 20, o: 1}, {p: 21, o: 9}]", "$rows"])
def test_a_bulk_upsert_of_both_rows_and_it(s, merges, rows):
    given = [{"p": 2, "o": 2}, {"p": 20, "o": 1}, {"p": 21, "o": 9}]
    done = Run(
        s,
        f"UNWIND {rows} AS x {merges} MERGE (a)-[:OWNED_BY]->(b) RETURN a.id AS a, b.id AS b",
        rows=given,
    )
    assert [_owner(s, pet) for pet in (2, 20, 21)] == [2, 1, 9]
    assert sorted((r["a"], r["b"]) for r in done.rows) == [(2, 2), (20, 1), (21, 9)]
    assert (done.counted.nodes_created, done.counted.relationships_created) == (3, 3)
    assert done.said == []


@pytest.mark.parametrize(
    "carried",
    [
        "MATCH (p:Pet) WITH p.id AS x MERGE (a:Pet {id: 50}) MERGE (b:Person {id: x})",
        "MATCH (p:Pet) UNWIND [p.id] AS x MERGE (a:Pet {id: 50}) MERGE (b:Person {id: x})",
        "MATCH (p:Pet {id: 1}) UNWIND [50] AS x MERGE (a:Pet {id: x}) MERGE (b:Person {id: p.id})",
    ],
)
def test_a_merge_by_a_value_of_a_column_is_still_a_join(s, carried):
    """By where the value is of alone: the relationship is one a key gives, and the same MERGEs by
    a value of the client's are done."""
    _refused_whole(s, carried + " MERGE (a)-[:OWNED_BY]->(b)")


def test_a_clients_own_parameter_is_never_the_rows_a_write_gave(s):
    forged = (
        "UNWIND $__bound AS __b MATCH (p) WHERE provisa.nodeIdentity(p) = __b.p "
        "MATCH (c) WHERE provisa.nodeIdentity(c) = __b.c CREATE (p)-[:OWNED_BY]->(c)"
    )
    for rows in ([{"p": "x"}], [{"__live": True, "__at": 0, "p": "Pet|2", "p__of": "Pet"}]):
        _refused_whole(s, forged, __bound=rows)


def test_a_value_is_read_by_no_name_whose_capitals_a_source_may_fold(s):
    asked: list[str] = []
    read = s.read

    async def reading(query: str, params: dict[str, Any]) -> Any:
        asked.append(query)
        return await read(query, params)

    s.read = reading
    with pytest.raises(Exception):  # noqa: B017  # the harness's table has no such column
        Run(s, "MATCH (o:Person {id: 2}) CREATE (:Pet {id: 43, ownerId: 1})-[:OWNED_BY]->(o)")
    assert "43 AS _n0_0, 1 AS _n0_1" in asked[0]


def test_a_row_gone_since_it_was_read_has_no_key_set(s):
    """Two rows deleted outside Provisa between the statement's read and its write."""
    read = s.read

    async def reading(query: str, params: dict[str, Any]) -> Any:
        rows = await read(query, params)
        if query.startswith("MATCH (b:Person"):
            s.duck.execute("DELETE FROM s.person WHERE id = 1")
        return rows

    s.read = reading
    done = Run(s, "MATCH (a:Pet {id: 2}), (b:Person) CREATE (a)-[:OWNED_BY]->(b)")
    assert ("OWNED_BY", kr.NO_ONE_ROW) in done.said
    assert _owner(s, 2) == 2
