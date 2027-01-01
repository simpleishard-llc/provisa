# Copyright (c) 2026 Kenneth Stott
# Canary: 65a3004b-01f9-43e6-b412-38f539768d19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A walk written out hop by hop is written, checked and planned at a cost that grows with the
relationships its hops take, not with the ways through them (REQ-603, REQ-348): a table the hops
read, a node's object and a relation the guard traces are each there once."""

# Requirements: REQ-345, REQ-348, REQ-603

from __future__ import annotations

import collections

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import join_guard, name_binding, sql_validator, stage2
from provisa.compiler.sql_selection import MOST_TAKEN, MOST_WAYS, NODE_VALUE
from provisa.gql import written_walk
from provisa.gql.label_map import JunctionMapping, RelationshipMapping
from provisa.gql.path_functions import _reversed
from provisa.transpiler.transpile import transpile, transpile_to_duckdb, transpile_to_trino
from tests.unit.ephemeral_harness import Session
from tests.unit.test_session_label_hops import _MODEL, _OWNS, _REPORTS_TO, violations

pytestmark = pytest.mark.unit

_INT = (("integer", "integer"),)
_KEEPS = RelationshipMapping(
    "KEEPS",
    "Person",
    "Pet",
    "id",
    "id",
    "keeps",
    via=JunctionMapping(
        "memory",
        "s",
        "keeps",
        "Keeps",
        ("person",),
        ("pet",),
        _INT,
        _INT,
        attributes={"since": "since"},
    ),
)

_NAMED = "MATCH p = (z:Person)-[*1..{}]-(g:Pet) RETURN p"


@pytest.fixture
def s(monkeypatch) -> Session:
    return Session(monkeypatch, _MODEL, relationships=[_OWNS, _REPORTS_TO])


def _one_table() -> stage2.GovernanceContext:
    return stage2.GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns={1: frozenset({"id"})},
        table_map={"s.person": 1},
        all_columns={1: [("id", "integer")]},
        limit_ceiling=None,
        sample_size=None,
    )


def _calls(monkeypatch, owner, name: str) -> collections.Counter:
    """How many times ``owner``'s ``name`` is called, by its first argument that is no resolver."""
    calls: collections.Counter = collections.Counter()
    made = getattr(owner, name)

    def counted(*args, **kwargs):
        calls[id(args[0])] += 1
        return made(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return calls


def _ways_of(monkeypatch) -> list[int]:
    ways: list[int] = []
    counted = written_walk._ways
    monkeypatch.setattr(
        written_walk, "_ways", lambda *args: ways.append(counted(*args)) or ways[-1]
    )
    return ways


def test_the_guard_traces_a_relation_once_whatever_the_ways_to_it(s, monkeypatch):
    """Four hops more multiply the ways through the model; what the guard traces grows by the
    relations of those hops alone."""
    ways = _ways_of(monkeypatch)
    traced = []
    for most in (2, 4, 6):
        with monkeypatch.context() as patch:
            calls = _calls(patch, join_guard._Resolver, "_resolve")
            assert violations(s, _NAMED.format(most)) == []
            traced.append(sum(calls.values()))
    two, four, six = ways
    assert six > 4 * four > 16 * two / 4
    assert six - four > 2 * (four - two)
    assert traced[2] - traced[1] <= 1.5 * (traced[1] - traced[0])


def test_the_validator_reads_what_a_scope_holds_once_however_many_columns_it_reads(monkeypatch):
    gov = _one_table()
    read = []
    for columns in (1, 40):
        given = ", ".join(f"p.id AS c{i}" for i in range(columns))
        tree = sqlglot.parse_one(f"SELECT {given} FROM s.person AS p", read="postgres")
        with monkeypatch.context() as patch:
            calls = _calls(patch, name_binding, "ItemsShown")
            assert sql_validator._check_column_visibility(tree, gov) == []
            read.append(sum(calls.values()))
    assert read[0] == read[1] > 0


def test_a_tables_names_are_made_once_for_a_request():
    """A table with no computed column has its names held as one with some does."""
    gov = _one_table()
    assert stage2._names(gov, 1) is stage2._names(gov, 1)
    assert stage2._whole_names(gov, 1) is stage2._whole_names(gov, 1)
    before = stage2._names(gov, 1)
    gov.all_columns[1] = [("id", "integer"), ("name", "varchar")]
    assert stage2._names(gov, 1) is not before


def test_a_node_is_written_once_for_the_walks_that_stand_at_its_type(s):
    """Its object, in each relation of a hop, is written after the hops that reach it are put
    together; the relationship to it and the path name what is held."""
    tree = sqlglot.parse_one(s.sql(_NAMED.format(4)), read="postgres")
    hops = [
        c
        for c in tree.find_all(exp.CTE)
        if NODE_VALUE in c.this.named_selects and c.this.find(exp.Union) is not None
    ]
    assert hops
    for hop in hops:
        labels = [
            pair
            for pair in hop.find_all(exp.JSONKeyValue)
            if pair.this.name == "properties" and isinstance(pair.expression, exp.JSONObject)
            if pair.expression.expressions
        ]
        assert len(labels) == 1, hop.sql("postgres")


def test_a_table_the_hops_read_is_named_once(s):
    """Every hop reads it by one relation, but for a hop from a type to itself, whose two rows the
    guard tells apart; and an engine reads that relation where it is named."""
    tree = sqlglot.parse_one(s.sql(_NAMED.format(5)), read="postgres")
    pets = [t for t in tree.find_all(exp.Table) if t.name == "pet" and t.db]
    shared = [c for c in tree.find_all(exp.CTE) if c.args.get("materialized") is False]
    assert len(shared) == 2
    assert sum(any(t is held for held in c.find_all(exp.Table)) for c in shared for t in pets) == 1
    assert len(pets) <= 2  # and the statement's own read of the end


def test_a_hop_others_go_on_from_is_held(s):
    """An engine that reads each hop inside the next plans every hop as one nested query, at a cost
    out of proportion to the hops: DuckDB planned five of the demo's for five seconds."""
    tree = sqlglot.parse_one(s.sql(_NAMED.format(4)), read="postgres")
    walks = {c.alias: c for c in tree.find_all(exp.CTE) if c.alias.startswith("_traverse_")}
    hops = {n: c for n, c in walks.items() if c.args.get("materialized") is not False}
    *_, end = hops  # what the statement reads: the hops that may be the last, put together
    gone_on_from = {
        t.name for n, c in hops.items() if n != end for t in c.find_all(exp.Table) if t.name in hops
    }
    held = {n for n, c in hops.items() if c.args.get("materialized")}
    assert held == gone_on_from
    assert len(held) > 2


def test_what_a_query_gives_is_read_once_for_the_references_to_it(monkeypatch):
    gov = _one_table()
    read = []
    for columns in (1, 40):
        given = ", ".join(f"w.id AS c{i}" for i in range(columns))
        tree = sqlglot.parse_one(
            f"WITH w AS (SELECT p.id FROM s.person AS p) SELECT {given} FROM w, w AS v",
            read="postgres",
        )
        with monkeypatch.context() as patch:
            calls = _calls(patch, stage2, "_read_query_columns")
            stage2._bind_references(tree, gov)
            read.append(sum(calls.values()))
    assert read[0] == read[1] > 0


@pytest.mark.parametrize("dialect", ["trino", "clickhouse", "bigquery"])
def test_an_engine_with_no_such_words_is_not_sent_them(dialect):
    for words in ("NOT MATERIALIZED", "MATERIALIZED"):
        said = f"WITH a AS {words} (SELECT x FROM t) SELECT a.x, b.x FROM a JOIN a AS b ON true"
        assert "MATERIALIZED" not in transpile(said, dialect, generated=True)
        for kept in ("postgres", "duckdb"):
            assert f"AS {words} (" in transpile(said, kept, generated=True)
        assert "MATERIALIZED" not in transpile(
            said, "postgres", generated=True, engine_kind="greenplum"
        )


def test_a_node_a_walk_holds_is_the_json_it_is_in_its_relationship():
    """Trino and ClickHouse hold a JSON object as text: as a member of another it is told to be
    JSON, or it would be a string of it."""
    said = (
        'SELECT JSON_OBJECT(\'startNode\', CASE WHEN _at."__back" THEN _at."__node" ELSE '
        '_at."__node_from" END, \'endNode\', _at."__node", \'id\', _at."__rel_id") AS e '
        "FROM w AS _at"
    )
    trino = transpile_to_trino(said, generated=True)
    assert trino.count("FORMAT JSON") == 2
    assert '"__rel_id" FORMAT JSON' not in trino
    clickhouse = transpile(said, "clickhouse", generated=True)
    assert 'toJSONString(_at."__node' not in clickhouse
    assert 'toJSONString(_at."__rel_id")' in clickhouse


def test_a_junctions_properties_are_written_once_for_the_hops_over_it(monkeypatch):
    """Each hop over it reads the object the junction's one relation holds, not its columns."""
    model = {
        "Person": ({"id": "integer", "name": "text"}, "(1, 'Ann'), (2, 'Bo')"),
        "Pet": ({"id": "integer", "name": "text"}, "(1, 'Rex'), (2, 'Mia')"),
    }
    session = Session(monkeypatch, model, relationships=[_KEEPS])
    session.duck.execute("CREATE TABLE s.keeps (person integer, pet integer, since text)")
    session.duck.execute("INSERT INTO s.keeps VALUES (1, 1, 'May'), (2, 1, 'June')")
    said = "MATCH p = (z:Person)-[*1..3]-(g:Pet) RETURN p"
    tree = sqlglot.parse_one(session.sql(said), read="postgres")
    objects = [pair for pair in tree.find_all(exp.JSONKeyValue) if pair.this.name == "since"]
    assert len(objects) == 1


def test_a_walks_own_columns_are_named_once_in_an_object_on_duckdb():
    """What they hold is an object or a key's text, never a timestamp to write as PostgreSQL's."""
    said = (
        "SELECT JSON_OBJECT('start', _at.\"__rel_start\", 'startNode', _at.\"__node_from\", "
        "'at', _at.\"seen\") AS e FROM w AS _at"
    )
    written = transpile_to_duckdb(said, generated=True)
    assert written.count("__rel_start") == written.count("__node_from") == 1
    assert written.count("seen") > 1


def test_a_walk_of_many_ways_over_few_relationships_is_written_out(s, monkeypatch):
    """What it costs follows the relationships its hops take (REQ-603): one of more than 500 ways
    over half of those allowed is answered, and one past the most ways is not."""
    ways, taken = _ways_of(monkeypatch), []
    counted = written_walk._taken
    monkeypatch.setattr(
        written_walk, "_taken", lambda *args: taken.append(counted(*args)) or taken[-1]
    )
    assert "RECURSIVE" not in s.sql(_NAMED.format(8))
    assert 500 < ways[-1] <= MOST_WAYS and taken[-1] < MOST_TAKEN / 2
    assert violations(s, _NAMED.format(8)) == []
    assert "RECURSIVE" in s.sql(_NAMED.format(14))
    assert ways[-1] > MOST_WAYS


def test_a_walk_past_the_ways_written_out_is_refused_by_that_number(s):
    """It is one recursion, which names the node it stands at by no relationship's condition: what
    is said is the number of ways, and what to do."""
    refused = violations(s, "MATCH (z:Person)-[*1..500]-(g:Pet) RETURN z.name, g.name")[0]
    assert refused.code == "V002"
    assert f"at most {MOST_WAYS} ways" in refused.message
    assert f"at most {MOST_TAKEN} relationships" in refused.message
    assert "fewer relationships" in refused.message


@pytest.mark.parametrize(("kinds", "recurses"), [(6, False), (7, True)])
def test_a_walk_is_written_out_over_so_many_relationships(monkeypatch, kinds, recurses):
    """One type may lead to another by any number: each is a way of its own, and written out."""
    monkeypatch.setattr(written_walk, "MOST_TAKEN", 6)
    columns = {"id": "integer", **{f"r{i}": "integer" for i in range(kinds)}}
    model = {"Person": (columns, ""), "Pet": ({"id": "integer"}, "")}
    kept = [
        RelationshipMapping(f"R{i}", "Person", "Pet", f"r{i}", "id", f"f{i}") for i in range(kinds)
    ]
    session = Session(monkeypatch, model, relationships=kept)
    said = session.sql("MATCH p = (z:Person)-[*1..1]-(g:Pet) RETURN length(p)")
    assert ("WITH RECURSIVE" in said) is recurses


@pytest.mark.parametrize(("related", "recurses"), [([_OWNS, _REPORTS_TO], False), ([_KEEPS], True)])
def test_a_walk_with_no_bound_recurses_where_the_guard_admits_it(monkeypatch, related, recurses):
    """A junction relates two tables by their own keys, which is what the recursion compares: it
    goes on to the depth limit, where a walk written out goes as far as fits."""
    session = Session(monkeypatch, _MODEL, relationships=[*related, _REPORTS_TO][:2])
    said = "MATCH (z:Person)-[*]-(g:Pet) RETURN z.name, g.name"
    assert ("WITH RECURSIVE" in session.sql(said)) is recurses
    if not recurses:
        assert violations(session, said) == []


@pytest.mark.parametrize(
    ("related", "start", "hops"),
    [
        # A pet's owner, then the owner's boss, and on: the rows alone say how far.
        ([_OWNS, _REPORTS_TO], "Pet", None),
        # A person has one pet by the key: to it, and to the others who own it, and no further.
        ([_OWNS], "Person", 2),
        ([_OWNS], "Pet", 1),
        # A junction's row leads on from either end.
        ([_KEEPS], "Person", None),
    ],
)
def test_the_most_hops_a_walk_can_take_whatever_its_rows(monkeypatch, related, start, hops):
    session = Session(monkeypatch, _MODEL, relationships=related)
    either_way = [w for r in related for w in (r, _reversed(r))]
    assert written_walk.furthest(either_way, start, session.model) == hops


_ENDS = "MATCH p = (z:Person)-[r*1..3]-(g:Pet) "


@pytest.mark.parametrize(
    ("rest", "carried"),
    [
        ("RETURN z.name, g.name", False),
        ("RETURN z, g LIMIT 5", False),
        ("RETURN length(p)", False),
        ("WITH z, length(p) AS hops RETURN z.name, hops", False),
        ("RETURN p", True),
        ("RETURN r", True),
        ("RETURN *", True),
        ("RETURN nodes(p)", True),
        ("RETURN length(p), p", True),
        ("WHERE all(x IN r WHERE x IS NOT NULL) RETURN z.name", True),
        ("WITH p RETURN p", True),
        ("RETURN EXISTS { MATCH (o:Person) WHERE o.id = size(nodes(p)) RETURN o } AS e", True),
    ],
)
def test_a_walk_carries_its_nodes_and_relationships_where_the_statement_reads_them(
    s, rest, carried
):
    """Each is its JSON object, made again at every hop: a path that is named and not read, or
    read for its length alone, which the walk counts, is carried by no hop (REQ-603)."""
    tree = sqlglot.parse_one(s.sql(_ENDS + rest), read="postgres")
    walks = [c for c in tree.find_all(exp.CTE) if c.alias.startswith("_traverse_")]
    names = {n.lower() for c in walks for n in c.this.named_selects}
    assert ("__nodes" in names, "__rels" in names) == (carried, carried)
    assert "__hops" in names
